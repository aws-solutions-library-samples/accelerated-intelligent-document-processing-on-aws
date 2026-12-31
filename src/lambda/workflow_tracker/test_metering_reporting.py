# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A reprocessed run reports only its own usage (GitHub #1666).

The run start moves a resubmitted document's earlier usage into
``metering_baseline``. At completion the tracker must:

- hand SaveReportingData the run's own ``metering`` and no baseline, so skipped
  OCR, Classification, Extraction and Assessment are not counted again;
- write the tracking row with baseline + own (the DynamoDB writer adds them);
- record the run (Versions) with the run's own usage.

Unlike the other suites in this directory, this one runs the tracker against the
REAL ``idp_common`` ``Document`` and DynamoDB writer, because the assertions are
about what they serialize. The DynamoDB client, Lambda client and the
counter / metrics plumbing are replaced.
"""

import copy
import importlib.util
import io
import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

_INDEX_PATH = os.path.join(os.path.dirname(__file__), "index.py")
_MODULE_NAME = "workflow_tracker_metering_reporting_under_test"
EXEC_ARN = "arn:aws:states:us-east-1:123456789012:execution:sm:exec-2"

BASELINE = {
    "OCR/textract/analyze_document": {"pages": 3},
    "Classification/bedrock/model-a": {"inputTokens": 900, "outputTokens": 40},
    "Extraction/bedrock/model-a": {"inputTokens": 2000, "outputTokens": 300},
    "Assessment/bedrock/model-a": {"inputTokens": 1200, "outputTokens": 90},
}
OWN = {
    "Summarization/bedrock/model-b": {"inputTokens": 400, "outputTokens": 60},
    "OCR/lambda/duration": {"gb_seconds": 0.5},
    "Extraction/lambda/duration": {"gb_seconds": 0.25},
}
_SKIPPED_STAGE_KEYS = {
    "OCR/textract/analyze_document",
    "Classification/bedrock/model-a",
    "Extraction/bedrock/model-a",
    "Assessment/bedrock/model-a",
}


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

        ddb_client = MagicMock()

        def _update_item(**kwargs):
            # ALL_NEW, as the real table returns it: the stored Metering string.
            values = kwargs["expression_attribute_values"]
            item = {
                "PK": "doc#reprocess.pdf",
                "SK": "none",
                "ObjectKey": "reprocess.pdf",
                "ObjectStatus": values[":ObjectStatus"],
            }
            if ":Metering" in values:
                item["Metering"] = values[":Metering"]
            return {"Attributes": item}

        ddb_client.update_item.side_effect = _update_item
        module.document_service = DocumentDynamoDBService(dynamodb_client=ddb_client)
        module.cloudwatch = MagicMock()
        module.lambda_client = MagicMock()
        # The synchronous reporting call has its own client (#2979). The real
        # factory is kept for the tests that check what it builds.
        module._real_reporting_lambda_client = module._reporting_lambda_client
        reporting_timeouts = []

        def _reporting_client(timeout):
            reporting_timeouts.append(timeout)
            return module.lambda_client

        module._reporting_lambda_client = _reporting_client
        module.lambda_client.invoke.return_value = {
            "Payload": io.BytesIO(json.dumps({"statusCode": 200}).encode())
        }
        monkeypatch.setattr(module, "REPORTING_BUCKET", "test-reporting")
        monkeypatch.setattr(module, "SAVE_REPORTING_FUNCTION_NAME", "save-reporting")
        record_run = MagicMock(return_value=None)
        for name, value in {
            "record_document_run": record_run,
            "decrement_counter": MagicMock(return_value=0),
            "put_latency_metrics": MagicMock(),
            "notify_circuit_breaker_success": MagicMock(),
        }.items():
            monkeypatch.setattr(module, name, value)
        yield {
            "module": module,
            "ddb": ddb_client,
            "record_run": record_run,
            "reporting_timeouts": reporting_timeouts,
        }
        sys.modules.pop(_MODULE_NAME, None)


def _reprocessed_output():
    from idp_common.models import Document, Status

    doc = Document(
        id="reprocess.pdf",
        input_key="reprocess.pdf",
        output_bucket="test-output",
        status=Status.SUMMARIZING,
        metering=copy.deepcopy(OWN),
    )
    doc.metering_baseline = copy.deepcopy(BASELINE)
    return {"document": doc.to_dict()}


def _event(output):
    return {
        "detail": {
            "executionArn": EXEC_ARN,
            "status": "SUCCEEDED",
            "input": json.dumps({"document": {"document_id": "reprocess.pdf"}}),
            "output": json.dumps(output),
        }
    }


def _reporting_document(tracker):
    payload = json.loads(
        tracker["module"].lambda_client.invoke.call_args.kwargs["Payload"]
    )
    return payload["document"], payload["data_to_save"]


@pytest.mark.unit
class TestReprocessedRunReporting:
    def test_reporting_gets_only_the_runs_own_usage(self, tracker):
        tracker["module"].handler(_event(_reprocessed_output()), None)

        document, data_to_save = _reporting_document(tracker)
        assert "metering" in data_to_save
        assert document["metering"] == OWN
        assert not (_SKIPPED_STAGE_KEYS & set(document["metering"]))

    def test_reporting_payload_has_no_baseline(self, tracker):
        tracker["module"].handler(_event(_reprocessed_output()), None)

        document, _ = _reporting_document(tracker)
        assert "metering_baseline" not in document

    def test_tracking_row_stores_baseline_plus_own(self, tracker):
        tracker["module"].handler(_event(_reprocessed_output()), None)

        values = tracker["ddb"].update_item.call_args.kwargs[
            "expression_attribute_values"
        ]
        assert json.loads(values[":Metering"]) == {**BASELINE, **OWN}

    def test_run_record_gets_the_runs_own_usage(self, tracker):
        tracker["module"].handler(_event(_reprocessed_output()), None)

        (recorded,) = tracker["record_run"].call_args.args
        assert recorded.metering == OWN
        assert recorded.metering_baseline == BASELINE


class _Context:
    def __init__(self, remaining_ms):
        self.remaining_ms = remaining_ms

    def get_remaining_time_in_millis(self):
        return self.remaining_ms


@pytest.mark.unit
class TestReportingCallTimeouts:
    """The synchronous reporting call cannot outlast the 30 s function (#2979)."""

    def test_the_read_timeout_is_bounded_by_the_remaining_time(self, tracker):
        module = tracker["module"]
        tracker["module"].handler(_event(_reprocessed_output()), _Context(24_000))

        # 24 s left, less the reserve for the status event, run record, metrics
        # and decrement.
        expected = (24_000 - module.REPORTING_RESERVE_MS) // 1000
        assert tracker["reporting_timeouts"] == [expected]
        assert 0 < expected < module.REPORTING_MAX_READ_SECONDS
        assert module.lambda_client.invoke.call_count == 1

    def test_ample_time_is_capped(self, tracker):
        module = tracker["module"]
        tracker["module"].handler(_event(_reprocessed_output()), _Context(900_000))
        assert tracker["reporting_timeouts"] == [module.REPORTING_MAX_READ_SECONDS]

    def test_too_little_time_hands_the_save_over_and_still_finishes(
        self, tracker, monkeypatch
    ):
        """With no time to wait for the answer the save is invoked asynchronously,
        so the run's usage is still reported, and no marker is written because no
        answer comes back."""
        module = tracker["module"]
        marker = MagicMock()
        monkeypatch.setattr(module, "_record_metering_reported", marker)
        left = module.REPORTING_RESERVE_MS + 1000
        result = tracker["module"].handler(
            _event(_reprocessed_output()), _Context(left)
        )

        assert module.lambda_client.invoke.call_count == 1
        call = module.lambda_client.invoke.call_args.kwargs
        assert call["InvocationType"] == "Event"
        assert json.loads(call["Payload"])["document"]["metering"] == OWN
        assert tracker["reporting_timeouts"] == [module.REPORTING_MIN_READ_SECONDS]
        marker.assert_not_called()
        assert result["statusCode"] == 200
        module.decrement_counter.assert_called_once()

    def test_the_reporting_client_has_the_timeout_and_no_retries(self, tracker):
        module = tracker["module"]
        # boto3 is patched for the fixture's lifetime, so read what was asked for.
        client = module._real_reporting_lambda_client(7)
        args, kwargs = module.boto3.client.call_args
        assert args == ("lambda",)
        config = kwargs["config"]
        assert config.read_timeout == 7
        assert config.connect_timeout == 2
        assert config.retries == {"total_max_attempts": 1, "mode": "standard"}
        # What botocore makes of it: one attempt in all, no retry. Built with
        # botocore directly, since the fixture patches boto3.client.
        import botocore.session
        from botocore.config import Config

        built = botocore.session.get_session().create_client(
            "lambda",
            region_name="us-east-1",
            config=Config(retries=config.retries),
            aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
            aws_secret_access_key="1234abcd" * 5,
        )
        assert built.meta.config.retries["total_max_attempts"] == 1
        assert module._real_reporting_lambda_client(7) is client

    def test_every_module_client_times_out_inside_the_function(self, tracker):
        module = tracker["module"]
        # The import-time calls: every client and the resource carry a config
        # whose timeouts sit well inside the function's 30 s.
        calls = [
            *module.boto3.client.call_args_list,
            *module.boto3.resource.call_args_list,
        ]
        built = {c.args[0] for c in calls}
        assert {"dynamodb", "cloudwatch", "s3", "lambda", "sns", "events"} <= built
        for call in calls:
            config = call.kwargs.get("config")
            assert config is not None, f"{call.args[0]} has no explicit timeouts"
            assert config.read_timeout <= 5, call.args[0]
            assert config.connect_timeout <= 3, call.args[0]


@pytest.mark.unit
class TestReportingReadTimeout:
    def test_a_read_timeout_is_a_warning_and_writes_no_marker(
        self, tracker, monkeypatch, caplog
    ):
        """The invoked function usually finishes after the read gives up, so it is
        not logged as a failed save, and the usage marker is left unwritten."""
        from botocore.exceptions import ReadTimeoutError

        module = tracker["module"]
        module.lambda_client.invoke.side_effect = ReadTimeoutError(
            endpoint_url="https://lambda.example"
        )
        marker = MagicMock()
        monkeypatch.setattr(module, "_record_metering_reported", marker)
        with caplog.at_level("WARNING"):
            result = module.handler(_event(_reprocessed_output()), _Context(24_000))
        assert result["statusCode"] == 200
        marker.assert_not_called()
        messages = [r.getMessage() for r in caplog.records]
        assert any("may still complete the save" in m for m in messages)
        assert not any("Error invoking SaveReportingData" in m for m in messages)


@pytest.mark.unit
class TestReportingHandOverTooLarge:
    def test_a_request_too_large_to_invoke_asynchronously_is_sent_synchronously(
        self, tracker, monkeypatch
    ):
        """The asynchronous payload limit is far below the synchronous one, so a
        large document's report is sent synchronously without waiting."""
        from botocore.exceptions import ClientError, ReadTimeoutError

        module = tracker["module"]
        calls = []

        def _invoke(**kw):
            calls.append(kw["InvocationType"])
            if kw["InvocationType"] == "Event":
                raise ClientError(
                    {"Error": {"Code": "RequestEntityTooLargeException"}}, "Invoke"
                )
            raise ReadTimeoutError(endpoint_url="https://lambda.example")

        module.lambda_client.invoke.side_effect = _invoke
        marker = MagicMock()
        monkeypatch.setattr(module, "_record_metering_reported", marker)
        left = module.REPORTING_RESERVE_MS + 1000
        result = module.handler(_event(_reprocessed_output()), _Context(left))
        assert calls == ["Event", "RequestResponse"]
        marker.assert_not_called()
        assert result["statusCode"] == 200
        module.decrement_counter.assert_called_once()


@pytest.mark.unit
class TestReportingRequestNotBuilt:
    def test_a_request_that_cannot_be_built_is_logged_as_not_sent(
        self, tracker, monkeypatch, caplog
    ):
        """The log must not then say there was no reporting data to save."""
        module = tracker["module"]
        real_dumps = module.json.dumps

        def _dumps(obj, *a, **k):
            if isinstance(obj, dict) and "data_to_save" in obj:
                raise TypeError("not serializable")
            return real_dumps(obj, *a, **k)

        monkeypatch.setattr(module.json, "dumps", _dumps)
        with caplog.at_level("INFO"):
            module.handler(_event(_reprocessed_output()), _Context(24_000))
        messages = [r.getMessage() for r in caplog.records]
        assert any("its request could not be built" in m for m in messages)
        assert not any("No reporting data available" in m for m in messages)
        assert module.lambda_client.invoke.call_count == 0


@pytest.mark.unit
def test_the_status_event_client_makes_one_attempt(tracker):
    """Its own bounded loop retries it; the SDK must not add a second attempt."""
    module = tracker["module"]
    (call,) = [c for c in module.boto3.client.call_args_list if c.args[0] == "events"]
    assert call.kwargs["config"].retries == {
        "total_max_attempts": 1,
        "mode": "standard",
    }


def _reporting_answer(tracker, payload):
    tracker["module"].lambda_client.invoke.return_value = {
        "Payload": io.BytesIO(json.dumps(payload).encode())
    }


@pytest.mark.unit
class TestReportingDataNotSaved:
    """SaveReportingData retries its own S3 writes; the tracker calls it once and
    records the usage marker only when the usage was saved."""

    def test_unsaved_usage_is_an_error_and_writes_no_marker(
        self, tracker, monkeypatch, caplog
    ):
        module = tracker["module"]
        _reporting_answer(
            tracker,
            {
                "statusCode": 200,
                "body": "Saved data to reporting bucket, except: metering",
                "notSaved": ["metering"],
            },
        )
        marker = MagicMock()
        monkeypatch.setattr(module, "_record_metering_reported", marker)
        with caplog.at_level("ERROR"):
            result = module.handler(_event(_reprocessed_output()), _Context(24_000))
        assert result["statusCode"] == 200
        marker.assert_not_called()
        assert module.lambda_client.invoke.call_count == 1
        errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
        assert any("did not save metering" in m for m in errors), errors

    def test_usage_saved_beside_an_unsaved_data_set_writes_the_marker(
        self, tracker, monkeypatch, caplog
    ):
        module = tracker["module"]
        _reporting_answer(
            tracker,
            {
                "statusCode": 200,
                "body": "Saved data to reporting bucket, except: sections",
                "notSaved": ["sections"],
            },
        )
        marker = MagicMock()
        monkeypatch.setattr(module, "_record_metering_reported", marker)
        with caplog.at_level("ERROR"):
            module.handler(_event(_reprocessed_output()), _Context(24_000))
        marker.assert_called_once()
        errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
        assert any("did not save sections" in m for m in errors), errors

    def test_a_non_200_is_an_error_and_is_not_retried(
        self, tracker, monkeypatch, caplog
    ):
        module = tracker["module"]
        _reporting_answer(tracker, {"statusCode": 500, "body": "SlowDown"})
        marker = MagicMock()
        monkeypatch.setattr(module, "_record_metering_reported", marker)
        with caplog.at_level("ERROR"):
            module.handler(_event(_reprocessed_output()), _Context(24_000))
        marker.assert_not_called()
        assert module.lambda_client.invoke.call_count == 1
        errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
        assert any("returned non-200 status" in m for m in errors), errors
