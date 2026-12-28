# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""#2437: the "IDP Document Status Change" event follows the final status write.

A consumer of the Step Functions status-change event races the tracker's write of
the tracking record. This event is published only after that write succeeds, with
the contract's fields; a publish that fails is retried alone, a bounded number of
times within the invocation, and then logged and counted, and the tracker carries
on.
"""

import importlib.util
import json
import os
import sys
from unittest.mock import MagicMock, call, patch

import pytest

_INDEX_PATH = os.path.join(os.path.dirname(__file__), "index.py")
_MODULE_NAME = "workflow_tracker_status_event_under_test"

pytestmark = pytest.mark.unit


class _Status:
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    ABORTED = "ABORTED"
    REDACTED_SUPERSEDED = "REDACTED_SUPERSEDED"


@pytest.fixture
def m(monkeypatch):
    env_vars = {
        "CONCURRENCY_TABLE": "test-concurrency",
        "METRIC_NAMESPACE": "TEST_NS",
        "TRACKING_TABLE": "test-tracking",
        "INPUT_BUCKET": "test-input",
        "OUTPUT_BUCKET": "test-output",
        "STACK_NAME": "IDP-test",
    }
    fake_models = MagicMock()
    fake_models.Status = _Status
    fake_models.document_wrapper_status = MagicMock(return_value=None)
    fake_models.terminal_document_status = MagicMock(
        side_effect=lambda workflow, wrapper: {
            "SUCCEEDED": _Status.COMPLETED,
            "ABORTED": _Status.ABORTED,
        }.get(workflow, _Status.FAILED)
    )
    fake_docs_service = MagicMock()
    fake_docs_service.create_document_service = MagicMock(return_value=MagicMock())
    patches = {
        "idp_common": MagicMock(),
        "idp_common.models": fake_models,
        "idp_common.docs_service": fake_docs_service,
        "idp_common.document_versions": MagicMock(),
        "idp_common.delete_documents": MagicMock(),
    }
    for name, mod in patches.items():
        monkeypatch.setitem(sys.modules, name, mod)
    with (
        patch.dict(os.environ, env_vars, clear=False),
        patch("boto3.resource") as mock_resource,
        patch("boto3.client") as mock_client,
    ):
        mock_resource.return_value.Table.return_value = MagicMock()
        mock_client.return_value = MagicMock()
        spec = importlib.util.spec_from_file_location(_MODULE_NAME, _INDEX_PATH)
        module = importlib.util.module_from_spec(spec)
        sys.modules[_MODULE_NAME] = module
        spec.loader.exec_module(module)
        module.cloudwatch = MagicMock()
        module.events = MagicMock()
        module.events.put_events.return_value = {"FailedEntryCount": 0}
        module.Document.return_value.status = _Status.FAILED
        monkeypatch.setattr(module.status_event, "BACKOFF_SECONDS", (0.0, 0.0))
        yield module
        sys.modules.pop(_MODULE_NAME, None)


def _detail(m):
    entries = m.events.put_events.call_args.kwargs["Entries"]
    assert len(entries) == 1
    entry = entries[0]
    assert entry["Source"] == "idp.workflow-tracker"
    assert entry["DetailType"] == "IDP Document Status Change"
    assert entry["EventBusName"] == "default"
    return entry, json.loads(entry["Detail"])


def test_the_event_is_published_after_the_tracking_write(m):
    order = MagicMock()
    order.attach_mock(m.document_service.update_document, "write")
    order.attach_mock(m.events.put_events, "publish")

    m.update_document_completion(
        "a/doc.pdf",
        "FAILED",
        None,
        execution_arn="arn:exec:1",
        execution_error="States.TaskFailed",
        execution_cause="boom",
    )

    assert [c[0] for c in order.mock_calls] == ["write", "publish"]
    entry, detail = _detail(m)
    assert entry["Resources"] == ["arn:exec:1"]
    assert detail == {
        "schema_version": "1",
        "document_id": "a/doc.pdf",
        "status": "FAILED",
        "execution_arn": "arn:exec:1",
        "workflow_status": "FAILED",
        "error": "States.TaskFailed",
        "cause": "boom",
        "stack_name": "IDP-test",
    }


def test_no_event_when_the_tracking_write_fails(m):
    m.document_service.update_document.side_effect = RuntimeError("throttled")
    m.is_item_size_error = MagicMock(return_value=False)
    with pytest.raises(RuntimeError):
        m.update_document_completion("a/doc.pdf", "FAILED", None)
    m.events.put_events.assert_not_called()


def test_a_failed_publish_is_retried_then_counted_and_the_tracker_carries_on(m):
    m.events.put_events.side_effect = RuntimeError("endpoint unreachable")

    result = m.update_document_completion("a/doc.pdf", "FAILED", None)

    assert result is m.document_service.update_document.return_value
    assert m.events.put_events.call_count == m.status_event.MAX_ATTEMPTS
    metric_calls = m.cloudwatch.put_metric_data.call_args_list
    names = [c.kwargs["MetricData"][0]["MetricName"] for c in metric_calls]
    assert names == ["DocumentStatusEventPublishFailed"]


def test_a_refused_entry_is_retried_like_a_failed_call(m):
    m.events.put_events.side_effect = [
        {"FailedEntryCount": 1, "Entries": [{"ErrorCode": "InternalFailure"}]},
        {"FailedEntryCount": 0, "Entries": [{"EventId": "e-1"}]},
    ]
    m.update_document_completion("a/doc.pdf", "FAILED", None)
    assert m.events.put_events.call_count == 2
    m.cloudwatch.put_metric_data.assert_not_called()


def test_no_attempt_starts_without_the_reserve_left(m):
    m.update_document_completion("a/doc.pdf", "FAILED", None, remaining_ms=lambda: 1000)
    m.events.put_events.assert_not_called()
    m.cloudwatch.put_metric_data.assert_called_once()


def test_the_handler_passes_the_executions_error_and_cause(m):
    m.update_document_completion = MagicMock(return_value=MagicMock(status="FAILED"))
    m.decrement_counter = MagicMock(return_value=0)
    m.record_run_finished = MagicMock()
    m._REVIEW_STORE_CACHE.clear()
    m.review_store = MagicMock(return_value=None)
    context = MagicMock()
    event = {
        "detail": {
            "executionArn": "arn:exec:2",
            "status": "FAILED",
            "input": json.dumps({"document": {"document_id": "b.pdf"}}),
            "error": "BlueprintProjectNotLinkedError",
            "cause": "no project",
        }
    }
    m.handler(event, context)
    kwargs = m.update_document_completion.call_args.kwargs
    assert kwargs["execution_error"] == "BlueprintProjectNotLinkedError"
    assert kwargs["execution_cause"] == "no project"
    assert kwargs["remaining_ms"] is context.get_remaining_time_in_millis
    assert m.decrement_counter.call_args == call("arn:exec:2")


def test_a_long_cause_is_cut_to_the_limit(m):
    detail = m.status_event.build_detail(
        document_id="d",
        status="FAILED",
        execution_arn=None,
        workflow_status="FAILED",
        error=None,
        cause="x" * 100_000,
        stack_name=None,
    )
    assert len(detail["cause"]) == m.status_event.MAX_CAUSE_CHARS


def test_a_timed_out_execution_is_announced_after_its_timeout_is_recorded(m):
    order = MagicMock()
    table = m.dynamodb.Table.return_value
    order.attach_mock(table.update_item, "timeout")
    order.attach_mock(m.events.put_events, "publish")
    m.update_document_completion("a/doc.pdf", "TIMED_OUT", None)
    assert [c[0] for c in order.mock_calls] == ["timeout", "publish"]


def test_a_superseded_original_publishes_nothing(m, monkeypatch):
    monkeypatch.setattr(m, "_delete_superseded_original", MagicMock())
    m.Document.load_document.return_value.status = _Status.REDACTED_SUPERSEDED
    m.update_document_completion(
        "a/doc.pdf", "SUCCEEDED", {"document": {"status": "REDACTED_SUPERSEDED"}}
    )
    m._delete_superseded_original.assert_called_once_with("a/doc.pdf")
    m.events.put_events.assert_not_called()


def test_the_event_follows_the_reporting_save(m, monkeypatch):
    """The reporting invoke can be long; the event is published after it, so the
    tracker's own work never waits on EventBridge, and the reporting rows exist
    when the event is seen."""
    monkeypatch.setattr(m, "REPORTING_BUCKET", "reporting")
    monkeypatch.setattr(m, "SAVE_REPORTING_FUNCTION_NAME", "save-reporting")
    monkeypatch.setattr(m, "_metering_already_reported", lambda arn: False)
    monkeypatch.setattr(m, "_record_metering_reported", lambda arn: None)
    m.Document.return_value.metering = {"x": {"inputTokens": 1}}
    m.Document.return_value.to_dict.return_value = {}
    m.lambda_client = MagicMock()
    # The synchronous reporting call has its own client (#2979).
    m._reporting_lambda_client = lambda _timeout: m.lambda_client
    m.lambda_client.invoke.return_value = {
        "Payload": MagicMock(read=lambda: b'{"statusCode": 200}')
    }
    order = MagicMock()
    order.attach_mock(m.lambda_client.invoke, "report")
    order.attach_mock(m.events.put_events, "publish")
    m.update_document_completion("a/doc.pdf", "FAILED", None, execution_arn="arn:x")
    assert [c[0] for c in order.mock_calls] == ["report", "publish"]
