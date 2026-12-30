# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The routing rerun hand-off through the tracker, against a real tracking table.

``test_routing_rerun.py`` replaces the DynamoDB client and the sender. Here the
tracker runs the real ``idp_common`` document service, history store, job service
and ``RoutingRerunSender`` against moto, so the conditions DynamoDB evaluates
decide what is written: an abort that lands after the run ended, an event of the
old run delivered again, a request the tracker cannot read, a refused hand-off of
a /Jobs API file, and a run that failed after its routing step.
"""

import importlib.util
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws

_INDEX_PATH = os.path.join(os.path.dirname(__file__), "index.py")
_MODULE_NAME = "workflow_tracker_routing_handoff_under_test"
TRACKING = "wt-handoff-tracking"
KEY = "scan.pdf"
JOB_KEY = "jobs/job-1/scan.pdf"
RUN_1 = "arn:aws:states:us-east-1:111122223333:execution:sm:run-1"
STOP_MS = 1_765_000_000_000
QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/111122223333/documents"

_ENV = {
    "AWS_REGION": "us-east-1",
    "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_ACCESS_KEY_ID": "testing",
    "AWS_SECRET_ACCESS_KEY": "testing",  # nosec B105 - moto dummy credential
    "CONCURRENCY_TABLE": "wt-handoff-concurrency",
    "METRIC_NAMESPACE": "TEST_NS",
    "TRACKING_TABLE": TRACKING,
    "DOCUMENT_HISTORY_TABLE": TRACKING,
    "INPUT_BUCKET": "wt-handoff-input",
    "OUTPUT_BUCKET": "wt-handoff-output",
    "JOB_TRACKER_FUNCTION_NAME": "job-tracker",
    "DOCUMENT_VERSIONING_ENABLED": "false",
}


class _Queue:
    def __init__(self):
        self.sent = []

    def send_message(self, **message):
        self.sent.append(message)
        return {"MessageId": f"msg-{len(self.sent)}"}


class _Manager:
    """The profiles a run can run again under: ``careful``, published at r7."""

    def __init__(self, *, hooks=False):
        self._hooks = hooks
        self.table = MagicMock()
        self.table.get_item.return_value = {"Item": {"Configuration": "x"}}

    def get_merged_configuration(self, version, revision=None):
        return SimpleNamespace(
            use_aws_blueprints=False,
            preprocessing=SimpleNamespace(enabled=True, arn="arn:hook")
            if self._hooks and version == "careful"
            else None,
            rule_validation=SimpleNamespace(enabled=False),
            policy_classes=[],
        )

    def get_bda_project_arn(self, version):
        return None

    def resolve_published_revision(self, profile):
        return 7


@pytest.fixture
def env(monkeypatch):
    with patch.dict(os.environ, _ENV):
        monkeypatch.delenv("HITL_TABLE_NAME", raising=False)
        monkeypatch.delenv("WORKING_BUCKET", raising=False)
        with mock_aws():
            table = boto3.resource("dynamodb").create_table(
                TableName=TRACKING,
                KeySchema=[
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            for bucket in (_ENV["INPUT_BUCKET"], _ENV["OUTPUT_BUCKET"]):
                boto3.client("s3").create_bucket(Bucket=bucket)
            spec = importlib.util.spec_from_file_location(_MODULE_NAME, _INDEX_PATH)
            module = importlib.util.module_from_spec(spec)
            sys.modules[_MODULE_NAME] = module
            spec.loader.exec_module(module)
            metrics = []
            # The status events published, as (document_id, status).
            announced = []
            monkeypatch.setattr(
                module.status_event,
                "publish",
                lambda _client, detail, **_: announced.append(
                    (detail["document_id"], detail["status"])
                ),
            )
            monkeypatch.setattr(module, "decrement_counter", MagicMock(return_value=0))
            monkeypatch.setattr(module, "put_latency_metrics", MagicMock())
            monkeypatch.setattr(module, "notify_circuit_breaker_success", MagicMock())
            monkeypatch.setattr(module, "_emit_event_metric", metrics.append)
            monkeypatch.setattr(module, "lambda_client", MagicMock())
            harness = SimpleNamespace(
                module=module,
                table=table,
                queue=_Queue(),
                manager=_Manager(),
                metrics=metrics,
                announced=announced,
            )

            harness.real_rerun_sender = module.rerun_sender

            def sender():
                from idp_common.run_plan.routing_rerun import RoutingRerunSender

                return RoutingRerunSender(
                    document_service=module.document_service,
                    sqs_client=harness.queue,
                    queue_url=QUEUE_URL,
                    s3=module.s3,
                    input_bucket=_ENV["INPUT_BUCKET"],
                    output_bucket=_ENV["OUTPUT_BUCKET"],
                    working_bucket=None,
                    config_manager=harness.manager,
                    history_store=module.history_store(),
                )

            monkeypatch.setattr(module, "rerun_sender", sender)
            yield harness
            sys.modules.pop(_MODULE_NAME, None)


def _document(key=KEY, status="EXTRACTING", sections=True):
    from idp_common.models import Document, Page, Section, Status

    document = Document(
        id=key,
        input_key=key,
        input_bucket=_ENV["INPUT_BUCKET"],
        output_bucket=_ENV["OUTPUT_BUCKET"],
        status=Status(status),
        config_version="tenant-a",
        config_revision=3,
        queued_time="2026-12-21T00:00:00+00:00",
        workflow_execution_arn=RUN_1,
    )
    document.pages["1"] = Page(
        page_id="1",
        image_uri=f"s3://{_ENV['OUTPUT_BUCKET']}/{key}/pages/1/image.jpg",
        parsed_text_uri=f"s3://{_ENV['OUTPUT_BUCKET']}/{key}/pages/1/result.json",
        classification="Invoice",
    )
    if sections:
        document.sections.append(
            Section(
                section_id="1",
                classification="Invoice",
                page_ids=["1"],
                extraction_result_uri=(
                    f"s3://{_ENV['OUTPUT_BUCKET']}/{key}/sections/1/result.json"
                ),
            )
        )
    document.num_pages = 1
    return document


def _stored(env, key=KEY, sections=True):
    """Run 1's row as its routing step left it, with the routing record."""
    from idp_common.run_plan.routing_rerun import rerun_token, store_record

    service = env.module.document_service
    service.create_document(_document(key, sections=sections))
    service.update_document(_document(key, sections=sections))
    store_record(service, key, rerun_token(RUN_1), {"rule_id": "rescan", "inputs": {}})


def _event(key=KEY, status="SUCCEEDED", rerun=None, input_extra=None, sections=True):
    from idp_common.run_plan.routing_rerun import request_for

    output = {
        "document": {**_document(key, status="QUEUED", sections=sections).to_dict()}
    }
    output["rerun"] = (
        rerun
        if rerun is not None
        else request_for("extraction", "careful", RUN_1).model_dump(mode="json")
    )
    return {
        "detail": {
            "executionArn": RUN_1,
            "status": status,
            "stopDate": STOP_MS,
            "input": json.dumps(
                {"document": {"document_id": key}, **(input_extra or {})}
            ),
            "output": json.dumps(output),
        }
    }


def _row(env, key=KEY):
    return env.table.get_item(Key={"PK": f"doc#{key}", "SK": "none"})["Item"]


def _history(env, key=KEY):
    items = env.table.query(
        KeyConditionExpression=Key("PK").eq(f"doc#{key}")
        & Key("SK").begins_with("hist#")
    )["Items"]
    return {item["Event"]: item for item in items}


def _put_result(value):
    boto3.client("s3").put_object(
        Bucket=_ENV["OUTPUT_BUCKET"],
        Key=f"{KEY}/sections/1/result.json",
        Body=json.dumps({"inference_result": {"Total": value}}),
    )


def _result_exists():
    found = boto3.client("s3").list_objects_v2(
        Bucket=_ENV["OUTPUT_BUCKET"], Prefix=f"{KEY}/sections/1/result.json"
    )
    return found["KeyCount"] == 1


@pytest.mark.unit
class TestAReprocessBeforeTheEventArrives:
    """The run ended for a run_from outcome and its event is late (a retry, or a
    dead-letter queue redrive). The user aborts the document and reprocesses it."""

    @pytest.mark.parametrize(
        "start", ["classification", "extraction", "assessment", "evaluation"]
    )
    def test_the_users_run_stands(self, env, start):
        from idp_common.run_plan.reprocess import ReprocessService

        tracker = env.module
        _stored(env)
        _put_result("1200")
        boto3.client("s3").put_object(Bucket=_ENV["INPUT_BUCKET"], Key=KEY, Body=b"x")
        tracker.document_service.mark_aborted(KEY, malware_scan_version_id=None)
        service = ReprocessService(
            document_service=tracker.document_service,
            sqs_client=env.queue,
            queue_url=QUEUE_URL,
            s3=boto3.client("s3"),
            input_bucket=_ENV["INPUT_BUCKET"],
            output_bucket=_ENV["OUTPUT_BUCKET"],
            config_manager_factory=lambda: env.manager,
            history_store=tracker.history_store(),
        )

        (outcome,) = service.reprocess([KEY], start=start)

        assert outcome.status == "QUEUED"
        assert "RoutingRerun" not in _row(env)
        before = _row(env)
        kept = _result_exists()
        assert kept is (start in ("assessment", "evaluation"))

        tracker.handler(_event(), None)

        # The late event writes nothing, deletes nothing and queues nothing.
        assert _row(env) == before
        assert before["ConfigVersion"] == "tenant-a"
        assert _result_exists() is kept
        assert len(env.queue.sent) == 1
        history = _history(env)
        assert history["rerun_by_routing_not_run"]["Details"]["reason"] == "aborted"
        assert "rerun_by_routing" not in history


@pytest.mark.unit
class TestAnAbortAfterTheRunEnded:
    def test_it_stands_and_the_run_that_follows_is_not_queued(self, env):
        """R-F1: the abort lands after the run ended, before the tracker wrote."""
        _stored(env)
        env.module.document_service.mark_aborted(KEY, malware_scan_version_id=None)

        env.module.handler(_event(), None)

        row = _row(env)
        assert row["ObjectStatus"] == "ABORTED"
        assert row["ConfigVersion"] == "tenant-a"
        assert "RoutingRerun" not in row
        assert env.queue.sent == []
        history = _history(env)
        assert history["rerun_by_routing_not_run"]["Details"]["reason"] == "aborted"
        assert "rerun_by_routing" not in history
        assert history["run_finished"]["Details"]["document_status"] == "ABORTED"
        # The run ended SUCCEEDED, so this is the one event that says it.
        assert env.announced == [(KEY, "ABORTED")]

    def test_a_job_file_ends_aborted(self, env):
        _stored(env, JOB_KEY)
        env.table.put_item(
            Item={"PK": "job#job-1", "SK": "metadata", "Files": {"scan.pdf": "QUEUED"}}
        )
        env.module.document_service.mark_aborted(JOB_KEY, malware_scan_version_id=None)

        env.module.handler(_event(JOB_KEY), None)

        job = env.table.get_item(Key={"PK": "job#job-1", "SK": "metadata"})["Item"]
        assert job["Files"] == {"scan.pdf": "ABORTED"}
        # The job's last file: the results zip is handed to the job tracker.
        invoke = env.module.lambda_client.invoke.call_args.kwargs
        assert invoke["FunctionName"] == "job-tracker"
        assert json.loads(invoke["Payload"]) == {"idpJobCompletion": {"jobId": "job-1"}}


@pytest.mark.unit
class TestARedeliveredEvent:
    def test_after_the_hand_off_it_writes_and_sends_nothing(self, env):
        """C2: the row still names run 1 until run 2 starts."""
        _stored(env)
        env.module.handler(_event(), None)
        after_first = _row(env)
        assert after_first["ConfigVersion"] == "careful"
        assert after_first["WorkflowExecutionArn"] == RUN_1

        env.module.handler(_event(), None)

        assert len(env.queue.sent) == 1
        assert _row(env) == after_first
        assert env.announced == []


@pytest.mark.unit
class TestARunThatFollowsThatIsNotQueued:
    def test_an_unreadable_request_fails_the_document(self, env):
        """C8: a request this code cannot read (a field it does not know) fails
        the document instead of leaving it queued for a run nobody queues."""
        from idp_common.run_plan.routing_rerun import request_for

        _stored(env)
        block = {
            **request_for("extraction", "careful", RUN_1).model_dump(mode="json"),
            "a_later_field": 1,
        }

        env.module.handler(_event(rerun=block), None)

        row = _row(env)
        assert row["ObjectStatus"] == "FAILED"
        assert [issue["code"] for issue in row["ProcessingIssues"]] == [
            "routing_rerun_unreadable"
        ]
        assert "RoutingRerun" not in row
        assert env.queue.sent == []
        assert _history(env)["rerun_by_routing_not_run"]["Details"]["reason"] == (
            "unreadable"
        )
        assert "RoutingRerunUnreadable" in env.metrics
        assert env.announced == [(KEY, "FAILED")]

    def test_a_refused_job_file_ends_failed(self, env):
        """C5: the job tracker waits for a run that is not coming."""
        env.manager = _Manager(hooks=True)
        _stored(env, JOB_KEY)
        env.table.put_item(
            Item={
                "PK": "job#job-1",
                "SK": "metadata",
                "Files": {"scan.pdf": "QUEUED", "other.pdf": "EXTRACTING"},
            }
        )

        env.module.handler(_event(JOB_KEY), None)

        row = _row(env, JOB_KEY)
        assert row["ObjectStatus"] == "FAILED"
        assert [issue["code"] for issue in row["ProcessingIssues"]] == [
            "routing_rerun_refused"
        ]
        assert "RoutingRerun" not in row
        job = env.table.get_item(Key={"PK": "job#job-1", "SK": "metadata"})["Item"]
        assert job["Files"] == {"scan.pdf": "FAILED", "other.pdf": "EXTRACTING"}
        # Not the job's last file: nothing is handed over yet.
        env.module.lambda_client.invoke.assert_not_called()
        details = _history(env, JOB_KEY)["rerun_by_routing_not_run"]["Details"]
        assert details["reason"] == "REVISION_HAS_PREPROCESSING_HOOK"

    @pytest.mark.parametrize("landed", [False, True])
    @pytest.mark.parametrize("sections", [True, False])
    def test_a_failed_write_of_the_refusal_is_finished_by_the_next_delivery(
        self, env, monkeypatch, sections, landed
    ):
        """The write that fails the document raises, before or after it reached
        the table: the event delivered again still ends it FAILED with its
        reason, and one delivered after that is stale."""
        env.manager = _Manager(hooks=True)
        _stored(env, sections=sections)
        service = env.module.document_service
        write = service.update_document
        failures = []

        def update_document(document, **options):
            if document.status.value == "FAILED" and not failures:
                failures.append(document.id)
                if landed:
                    write(document, **options)
                raise RuntimeError("the table is throttled")
            return write(document, **options)

        monkeypatch.setattr(service, "update_document", update_document)

        with pytest.raises(RuntimeError, match="throttled"):
            env.module.handler(_event(sections=sections), None)

        assert failures == [KEY]
        assert "RoutingRerun" in _row(env)
        assert env.announced == []

        env.module.handler(_event(sections=sections), None)

        row = _row(env)
        assert row["ObjectStatus"] == "FAILED"
        assert [issue["code"] for issue in row["ProcessingIssues"]] == [
            "routing_rerun_refused"
        ]
        assert "RoutingRerun" not in row
        assert env.queue.sent == []
        assert env.announced == [(KEY, "FAILED")]
        details = _history(env)["rerun_by_routing_not_run"]["Details"]
        # A document with no sections is refused for that first.
        assert details["reason"] == (
            "REVISION_HAS_PREPROCESSING_HOOK" if sections else "OUTPUT_MISSING"
        )
        assert details["routed_by"] == {"rule_id": "rescan", "inputs": {}}

        # The hand-off could succeed now, and the event is stale all the same.
        env.manager = _Manager()
        env.module.handler(_event(sections=sections), None)

        assert _row(env) == row
        assert env.queue.sent == []
        assert env.announced == [(KEY, "FAILED")]

    def test_an_abort_between_the_two_deliveries_stands(self, env, monkeypatch):
        env.manager = _Manager(hooks=True)
        _stored(env)
        service = env.module.document_service
        write = service.update_document

        def update_document(document, **options):
            if document.status.value == "FAILED":
                raise RuntimeError("the table is throttled")
            return write(document, **options)

        monkeypatch.setattr(service, "update_document", update_document)
        with pytest.raises(RuntimeError, match="throttled"):
            env.module.handler(_event(), None)
        service.mark_aborted(KEY, malware_scan_version_id=None)

        env.module.handler(_event(), None)

        assert _row(env)["ObjectStatus"] == "ABORTED"
        assert "RoutingRerun" not in _row(env)
        assert env.queue.sent == []
        assert env.announced == [(KEY, "ABORTED")]

    def test_another_runs_row_is_left_alone_after_a_failed_write(
        self, env, monkeypatch
    ):
        """The document was reprocessed before the event came again."""
        env.manager = _Manager(hooks=True)
        _stored(env)
        service = env.module.document_service
        write = service.update_document

        def update_document(document, **options):
            if document.status.value == "FAILED":
                raise RuntimeError("the table is throttled")
            return write(document, **options)

        monkeypatch.setattr(service, "update_document", update_document)
        with pytest.raises(RuntimeError, match="throttled"):
            env.module.handler(_event(), None)
        later = _document(status="EXTRACTING")
        later.workflow_execution_arn = RUN_1 + "-next"
        service.update_document(later)
        before = _row(env)

        env.module.handler(_event(), None)

        assert _row(env) == before
        assert env.queue.sent == []
        assert env.announced == []

    def test_a_refusal_before_classification_keeps_its_reason(self, env):
        """RT-B-F1: a document a post_ocr table rerouted has no sections yet, and
        the refusal's issue still reaches the row, so its status has a reason."""
        env.manager = _Manager(hooks=True)
        _stored(env, sections=False)

        env.module.handler(_event(sections=False), None)

        row = _row(env)
        assert row["ObjectStatus"] == "FAILED"
        assert [issue["code"] for issue in row["ProcessingIssues"]] == [
            "routing_rerun_refused"
        ]
        assert row["ProcessingIssueCount"] == 1
        assert row["HasProcessingIssues"] == "true"

    @pytest.mark.parametrize("status", ["FAILED", "ABORTED", "TIMED_OUT"])
    def test_a_run_that_ended_after_its_routing_step_drops_the_record(
        self, env, status
    ):
        _stored(env)

        env.module.handler(_event(status=status), None)

        assert "RoutingRerun" not in _row(env)
        assert env.queue.sent == []
        details = _history(env)["rerun_by_routing_not_run"]["Details"]
        assert details["reason"] == status.lower()
        assert details["routed_by"] == {"rule_id": "rescan", "inputs": {}}

    def test_a_run_with_no_routing_record_records_nothing_more(self, env):
        env.module.document_service.create_document(_document())

        env.module.handler(_event(status="FAILED"), None)

        assert "rerun_by_routing_not_run" not in _history(env)


@pytest.mark.unit
class TestTheRunRecords:
    def test_the_replaced_run_is_marked_and_the_run_that_follows_is_labelled(
        self, env, monkeypatch
    ):
        recorded = []
        monkeypatch.setattr(
            env.module,
            "record_document_run",
            lambda document, **kwargs: recorded.append(kwargs),
        )
        _stored(env)

        env.module.handler(_event(), None)

        assert recorded[-1]["run_kind"] is None
        assert recorded[-1]["run_outcome"] == "rerun_by_routing"
        finished = _history(env)["run_finished"]["Details"]
        assert finished["outcome"] == "rerun_by_routing"
        assert "run_kind" not in finished

        follow_on = _event()
        follow_on["detail"]["executionArn"] = RUN_1 + "-next"
        output = json.loads(follow_on["detail"]["output"])
        output.pop("rerun")
        output["document"]["status"] = "COMPLETED"
        follow_on["detail"]["output"] = json.dumps(output)
        follow_on["detail"]["input"] = json.dumps(
            {
                "document": {"document_id": KEY},
                "runPlan": {"kind": "routing_rerun", "start": "extraction"},
            }
        )
        env.module.handler(follow_on, None)

        assert recorded[-1]["run_kind"] == "routing_rerun"
        assert recorded[-1]["run_outcome"] is None


@pytest.mark.unit
class TestTheRunRecordLabels:
    def test_a_review_label_comes_first(self, env):
        hold = SimpleNamespace(kind="hold")
        plan = {"runPlan": {"kind": "routing_rerun"}}

        labels = env.module.run_record_labels

        assert labels(hold, plan, False) == ("review_phase1", None)
        assert labels(SimpleNamespace(kind="finalize"), {}, False) == (
            "review_final",
            None,
        )
        assert labels(None, plan, False) == ("routing_rerun", None)
        assert labels(None, {"runPlan": {"kind": "reprocess"}}, True) == (
            None,
            "rerun_by_routing",
        )


class TestTheHistoryIsUnavailable:
    def test_the_run_is_still_queued_and_a_later_event_tries_the_history_again(
        self, env, monkeypatch
    ):
        """The history is best effort: a store that cannot be built must not keep
        the run a routing rule asked for from being queued."""
        from idp_common.config import configuration_manager

        monkeypatch.setenv("QUEUE_URL", QUEUE_URL)
        monkeypatch.setattr(
            configuration_manager, "ConfigurationManager", lambda: env.manager
        )
        real_client = env.module.boto3.client
        monkeypatch.setattr(
            env.module.boto3,
            "client",
            lambda name, **kw: env.queue if name == "sqs" else real_client(name, **kw),
        )
        monkeypatch.setattr(env.module, "rerun_sender", env.real_rerun_sender)
        env.module._RERUN_SENDER_CACHE.clear()
        env.module._HISTORY_STORE_CACHE.clear()
        build = env.module.history_store

        def unavailable():
            raise RuntimeError("the store cannot be built")

        monkeypatch.setattr(env.module, "history_store", unavailable)
        _stored(env)

        env.module.handler(_event(), None)

        assert len(env.queue.sent) == 1
        assert _row(env)["ObjectStatus"] == "QUEUED"

        monkeypatch.setattr(env.module, "history_store", build)
        assert env.module.rerun_sender()._history is not None
        assert env.module.rerun_sender() is env.module.rerun_sender()
