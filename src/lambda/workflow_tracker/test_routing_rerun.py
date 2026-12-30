# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The run a routing rule's run_from outcome asks for is queued by the tracker.

The routing step ends the run with the document QUEUED and a ``rerun`` block in
the execution output. The tracker writes the old run's row first, and only then
queues the run that follows (``idp_common.run_plan.routing_rerun``), so its own
write cannot overwrite the queued document. A redelivered event whose run has
started writes nothing.

The tracker runs against the REAL ``idp_common`` ``Document`` and DynamoDB writer;
the DynamoDB client, Lambda client, the sender and the counter plumbing are
replaced.
"""

import importlib.util
import io
import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

_INDEX_PATH = os.path.join(os.path.dirname(__file__), "index.py")
_MODULE_NAME = "workflow_tracker_routing_rerun_under_test"
KEY = "scan.pdf"
EXEC_ARN = "arn:aws:states:us-east-1:123456789012:execution:sm:run-1"
STOP_MS = 1_765_000_000_000
#: The rerun block RoutingStep puts in the output: no value the rule read.
REQUEST = {
    "start_at": "extraction",
    "profile": "careful",
    "run_kind": "routing_rerun",
    "token": "rsb-" + "c" * 32,
    "record": "RoutingRerun",
}


class _Sender:
    def __init__(self, events, error=None):
        self.calls = []
        self._events = events
        self._error = error

    def send(self, object_key, request, **kwargs):
        self._events.append("send")
        self.calls.append((object_key, request, kwargs))
        if self._error is not None:
            raise self._error
        return "msg-1"


@pytest.fixture
def tracker(monkeypatch):
    env_vars = {
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_REGION": "us-east-1",
        "CONCURRENCY_TABLE": "test-concurrency",
        "METRIC_NAMESPACE": "TEST_NS",
        "TRACKING_TABLE": "test-tracking",
        "INPUT_BUCKET": "test-input",
        "OUTPUT_BUCKET": "test-output",
    }
    for name in ("HITL_TABLE_NAME", "WORKING_BUCKET"):
        monkeypatch.delenv(name, raising=False)
    xray_core = MagicMock()
    xray_core.patch_all = lambda: None
    monkeypatch.setitem(sys.modules, "aws_xray_sdk", MagicMock())
    monkeypatch.setitem(sys.modules, "aws_xray_sdk.core", xray_core)
    with (
        patch.dict(os.environ, env_vars, clear=False),
        patch("boto3.resource") as mock_resource,
        patch("boto3.client") as mock_client,
    ):
        mock_resource.return_value.Table.return_value = MagicMock()
        mock_client.return_value = MagicMock()
        spec = importlib.util.spec_from_file_location(_MODULE_NAME, _INDEX_PATH)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[_MODULE_NAME] = module
        spec.loader.exec_module(module)

        from idp_common.dynamodb.service import DocumentDynamoDBService
        from idp_common.run_plan.routing_rerun import rerun_token

        events = []
        ddb_client = MagicMock()
        # The row as run 1's routing step left it: the request's routing record.
        row = {
            "PK": f"doc#{KEY}",
            "SK": "none",
            "ObjectKey": KEY,
            "RoutingRerun": {"token": rerun_token(EXEC_ARN), "routed_by": {}},
        }

        def _update_item(**kwargs):
            events.append("update_row")
            values = kwargs["expression_attribute_values"]
            return {"Attributes": {**row, "ObjectStatus": values[":ObjectStatus"]}}

        ddb_client.update_item.side_effect = _update_item
        ddb_client.get_item.side_effect = lambda *args, **kwargs: dict(row)
        module.document_service = DocumentDynamoDBService(dynamodb_client=ddb_client)
        module.cloudwatch = MagicMock()
        module.lambda_client = MagicMock()
        # The synchronous reporting call has its own client (#2979).
        module._reporting_lambda_client = lambda _timeout: module.lambda_client
        module.lambda_client.invoke.return_value = {
            "Payload": io.BytesIO(json.dumps({"statusCode": 200}).encode())
        }
        monkeypatch.setattr(module, "REPORTING_BUCKET", "test-reporting")
        monkeypatch.setattr(module, "SAVE_REPORTING_FUNCTION_NAME", "save-reporting")
        # The status events published, as (status, workflow_status).
        announced = []
        monkeypatch.setattr(
            module.status_event,
            "publish",
            lambda _client, detail, **_: announced.append(
                (detail["status"], detail["workflow_status"])
            ),
        )
        sender = _Sender(events)
        mocks = {
            "record_document_run": MagicMock(return_value=None),
            "decrement_counter": MagicMock(
                side_effect=lambda arn=None: events.append("decrement") or 0
            ),
            "put_latency_metrics": MagicMock(),
            "notify_circuit_breaker_success": MagicMock(),
            "record_run_finished": MagicMock(
                side_effect=lambda *a, **k: events.append("run_finished")
            ),
            "_recorded_run_id": MagicMock(return_value="run-9"),
            "_emit_event_metric": MagicMock(),
            "rerun_sender": lambda: sender,
        }
        for name, value in mocks.items():
            monkeypatch.setattr(module, name, value)
        yield {
            "module": module,
            "ddb": ddb_client,
            "row": row,
            "events": events,
            "announced": announced,
            "sender": sender,
            **mocks,
        }
        sys.modules.pop(_MODULE_NAME, None)


def _output(rerun=REQUEST, status="QUEUED"):
    from idp_common.models import Document, Section, Status

    doc = Document(
        id=KEY,
        input_key=KEY,
        output_bucket="test-output",
        status=Status(status),
        config_version="lending",
        metering={"OCR/textract/analyze_document": {"pages": 2}},
        sections=[
            Section(
                section_id="1",
                classification="Invoice",
                page_ids=["1"],
                extraction_result_uri=f"s3://test-output/{KEY}/sections/1/result.json",
            )
        ],
    )
    output = {"document": doc.to_dict()}
    if rerun is not None:
        output["rerun"] = rerun
    return output


def _event(output, status="SUCCEEDED"):
    return {
        "detail": {
            "executionArn": EXEC_ARN,
            "status": status,
            "stopDate": STOP_MS,
            "input": json.dumps({"document": {"document_id": KEY}}),
            "output": json.dumps(output),
        }
    }


def _written_status(tracker):
    values = (
        tracker["ddb"]
        .update_item.call_args_list[0]
        .kwargs["expression_attribute_values"]
    )
    return values[":ObjectStatus"]


@pytest.mark.unit
class TestTheRunThatFollows:
    def test_it_is_queued_after_every_write_of_the_old_run(self, tracker):
        tracker["module"].handler(_event(_output()), None)

        assert tracker["events"] == ["update_row", "run_finished", "send", "decrement"]
        ((object_key, request, kwargs),) = tracker["sender"].calls
        assert object_key == KEY
        assert (request.start_at, request.profile) == ("extraction", "careful")
        assert request.token == REQUEST["token"]
        assert kwargs == {
            "execution_arn": EXEC_ARN,
            "run_id": "run-9",
            "at_ms": STOP_MS,
        }

    def test_the_old_run_ends_queued_with_its_usage_and_no_result(self, tracker):
        tracker["module"].handler(_event(_output()), None)

        assert _written_status(tracker) == "QUEUED"
        # QUEUED is not a final status: the run that follows announces its own.
        assert tracker["announced"] == []
        # Written only while the row is not ABORTED and names no other run.
        write = tracker["ddb"].update_item.call_args_list[0].kwargs
        assert write["expression_attribute_values"][":UnlessObjectStatus"] == (
            "ABORTED"
        )
        assert write["expression_attribute_values"][":SameExecution"] == EXEC_ARN
        payload = json.loads(
            tracker["module"].lambda_client.invoke.call_args.kwargs["Payload"]
        )
        # Its usage is reported; its sections are not a result.
        assert payload["data_to_save"] == ["metering"]
        tracker["record_document_run"].assert_called_once()
        tracker["put_latency_metrics"].assert_not_called()

    def test_a_run_with_no_request_queues_nothing(self, tracker):
        tracker["module"].handler(_event(_output(rerun=None, status="COMPLETED")), None)

        assert tracker["sender"].calls == []
        payload = json.loads(
            tracker["module"].lambda_client.invoke.call_args.kwargs["Payload"]
        )
        assert "sections" in payload["data_to_save"]
        tracker["put_latency_metrics"].assert_called_once()
        assert tracker["announced"] == [("COMPLETED", "SUCCEEDED")]

    def test_a_row_with_no_room_is_written_its_status_alone_under_the_same_conditions(
        self, tracker
    ):
        """The last-resort write of #2499 must not overwrite an abort, nor the row
        of a run that has started since."""
        from idp_common.dynamodb.client import DynamoDBError

        write = tracker["ddb"].update_item.side_effect

        def refuse_the_document(**kwargs):
            if ":Metering" in kwargs["expression_attribute_values"]:
                raise DynamoDBError(
                    "Item size to update has exceeded the maximum allowed size",
                    "ValidationException",
                )
            return write(**kwargs)

        tracker["ddb"].update_item.side_effect = refuse_the_document

        tracker["module"].handler(_event(_output()), None)

        (alone,) = [
            c.kwargs
            for c in tracker["ddb"].update_item.call_args_list
            if ":Metering" not in c.kwargs["expression_attribute_values"]
        ]
        values = alone["expression_attribute_values"]
        assert values[":ObjectStatus"] == "QUEUED"
        assert values[":UnlessObjectStatus"] == "ABORTED"
        assert values[":WorkflowExecutionArn"] == EXEC_ARN
        assert alone["condition_expression"] == (
            "(attribute_not_exists(#ObjectStatus) "
            "OR #ObjectStatus <> :UnlessObjectStatus) AND "
            "(attribute_not_exists(#WorkflowExecutionArn) "
            "OR #WorkflowExecutionArn = :WorkflowExecutionArn)"
        )
        assert len(tracker["sender"].calls) == 1

    @pytest.mark.parametrize("status", ["FAILED", "ABORTED", "TIMED_OUT"])
    def test_a_run_that_did_not_succeed_queues_nothing(self, tracker, status):
        tracker["module"].handler(_event(_output(), status=status), None)

        assert tracker["sender"].calls == []


@pytest.mark.unit
class TestARedeliveredEvent:
    def test_once_the_next_run_has_started_nothing_is_written(self, tracker):
        tracker["row"]["WorkflowExecutionArn"] = "arn:execution:the-next-run"

        result = tracker["module"].handler(_event(_output()), None)

        assert tracker["events"] == ["decrement"]
        assert tracker["sender"].calls == []
        tracker["ddb"].update_item.assert_not_called()
        assert result["statusCode"] == 200

    def test_while_the_request_is_on_the_row_it_is_written_and_sent_again(
        self, tracker
    ):
        """The send names its execution after this one, so no second run starts."""
        tracker["row"]["WorkflowExecutionArn"] = EXEC_ARN

        tracker["module"].handler(_event(_output()), None)

        assert tracker["events"] == ["update_row", "run_finished", "send", "decrement"]

    def test_once_the_request_was_handled_nothing_is_written(self, tracker):
        """C2: the row names this run until the run that follows starts, so the
        removed routing record is what says the request was handled."""
        tracker["row"]["WorkflowExecutionArn"] = EXEC_ARN
        tracker["row"].pop("RoutingRerun")

        tracker["module"].handler(_event(_output()), None)

        assert tracker["events"] == ["decrement"]
        assert tracker["sender"].calls == []
        tracker["ddb"].update_item.assert_not_called()


@pytest.mark.unit
class TestWhenTheRunCannotBeQueued:
    def test_a_refusal_fails_the_document_with_the_reason(self, tracker, monkeypatch):
        from idp_common.models import Document
        from idp_common.run_plan.routing_rerun import RerunRefused

        # The row as the old run wrote it, with its sections.
        row = Document.from_dict(_output()["document"])
        monkeypatch.setattr(
            tracker["module"].document_service,
            "get_document",
            lambda key, **kwargs: row,
        )
        tracker["sender"]._error = RerunRefused(
            "REVISION_CHANGES_MODE",
            "The profile 'careful' processes in Blueprint mode.",
        )

        tracker["module"].handler(_event(_output()), None)

        failing = [
            call.kwargs
            for call in tracker["ddb"].update_item.call_args_list
            if call.kwargs["expression_attribute_values"].get(":ObjectStatus")
            == "FAILED"
        ]
        (last,) = failing
        values = last["expression_attribute_values"]
        # An abort that landed first is kept.
        assert values[":UnlessObjectStatus"] == "ABORTED"
        assert any(
            "The profile 'careful' processes in Blueprint mode." in str(value)
            for value in values.values()
        )
        tracker["_emit_event_metric"].assert_called_once_with("RoutingRerunRefused")
        # The document's final status, once it is written.
        assert tracker["announced"] == [("FAILED", "SUCCEEDED")]
        assert tracker["events"][-1] == "decrement"

    def test_a_refusal_of_overrides_names_their_keys_only(self, tracker, monkeypatch):
        from idp_common.models import Document
        from idp_common.run_plan.routing_rerun import RerunRefused

        row = Document.from_dict(_output()["document"])
        monkeypatch.setattr(
            tracker["module"].document_service,
            "get_document",
            lambda key, **kwargs: row,
        )
        tracker["sender"]._error = RerunRefused(
            "OVERRIDES_REFUSED", "The override 'extraction.model' takes a model id."
        )
        request = {
            **REQUEST,
            "profile": "",
            "overrides": {"extraction.model": "us.example.model-v1:0"},
        }

        tracker["module"].handler(_event(_output(rerun=request)), None)

        writes = [
            call.kwargs["expression_attribute_values"]
            for call in tracker["ddb"].update_item.call_args_list
        ]
        (values,) = [w for w in writes if w.get(":ObjectStatus") == "FAILED"]
        issues = json.dumps([str(value) for value in values.values()])
        assert "again from extraction with overrides of extraction.model" in issues
        assert "us.example.model-v1:0" not in issues

    def test_a_send_that_fails_is_raised_after_the_slot_is_released(self, tracker):
        tracker["sender"]._error = RuntimeError("ServiceUnavailable")

        with pytest.raises(RuntimeError):
            tracker["module"].handler(_event(_output()), None)

        assert tracker["events"].count("decrement") == 1
