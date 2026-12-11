# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the queue_sender Lambda function."""

import dataclasses
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

# The real Status enum, before idp_common is stubbed below. Mocking it would make
# every status assertion here compare one MagicMock attribute against another,
# which passes whatever the handler stores — and what the handler stores IS the
# behaviour under test for the malware gate.
sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "../../../lib/idp_common_pkg")
)
from idp_common import document_attributes as real_document_attributes  # noqa: E402
from idp_common import testrun_status as real_testrun_status  # noqa: E402
from idp_common.config import prefix_mappings as real_prefix_mappings  # noqa: E402
from idp_common.config import tenants as real_tenants  # noqa: E402
from idp_common.job_completion import parse_job_document_id  # noqa: E402
from idp_common.models import (  # noqa: E402
    ProcessingIssue,
    Status,
    serialize_issue_list,
)

# The run plan and the one sender of the document queue, kept REAL (imported here,
# so they stay in ``sys.modules`` when the parent package is stubbed below). The
# message this Lambda queues is built by ``send_run``; a stub would let every
# assertion on that message pass whatever the handler sends.
from idp_common.run_plan import models as real_run_plan_models  # noqa: E402
from idp_common.run_plan import sender as real_run_plan_sender  # noqa: E402

# idp_common and aws_xray_sdk are heavy/AWS-dependent; mock them before import.
sys.modules["idp_common"] = MagicMock()
mock_models_module = MagicMock()
mock_models_module.Status = Status
# Real, for the same reason as Status: the ingest-time processing issue (#597) is
# behaviour under test, and a MagicMock issue serializes to whatever is asked of it.
mock_models_module.ProcessingIssue = ProcessingIssue
mock_models_module.serialize_issue_list = serialize_issue_list
sys.modules["idp_common.models"] = mock_models_module
sys.modules["idp_common.docs_service"] = MagicMock()
sys.modules["idp_common.document_versions"] = MagicMock()
sys.modules["idp_common.job_service"] = MagicMock()
# The document history is stubbed: the tests below swap in a store that keys on
# what the real one keys on, and the store itself is covered in
# lib/idp_common_pkg/tests/unit/document_history/.
sys.modules["idp_common.document_history"] = MagicMock()

# `parse_job_document_id` is pure, so the real one is used: a stub would make the
# "is this a /Jobs document" question answer whatever the test says, and getting
# that wrong is how a refused job file hangs its whole batch.
# `finalize_job_file` IS stubbed, so these tests can assert the handler calls it
# with the right arguments; its own behaviour is covered by
# lib/idp_common_pkg/tests/unit/test_job_completion.py.
mock_job_completion = MagicMock()
mock_job_completion.parse_job_document_id = parse_job_document_id
sys.modules["idp_common.job_completion"] = mock_job_completion
sys.modules["idp_common.config"] = MagicMock()
sys.modules["idp_common.config.configuration_manager"] = MagicMock()
# The precedence RULES are exhaustively tested against the real implementation in
# lib/idp_common_pkg/tests/unit/config/test_prefix_mappings.py, over a pure function
# that needs no AWS. What is tested HERE is the wiring: what this Lambda asks for,
# what it does with the answer, and what it emits — which is the half that suite
# cannot see.
mock_prefix_mappings = MagicMock()
# Real: which submission-source values are this deployment's own producers (#597).
mock_prefix_mappings.is_internal_producer = real_prefix_mappings.is_internal_producer
mock_prefix_mappings.SOURCE_REJECTED = real_prefix_mappings.SOURCE_REJECTED
sys.modules["idp_common.config.prefix_mappings"] = mock_prefix_mappings
# The attribute-mapping RULES are tested in
# lib/idp_common_pkg/tests/unit/config/test_attribute_mappings.py. HERE: whether this
# Lambda reads them, and what it hands the resolver.
mock_attribute_mappings = MagicMock()
mock_attribute_mappings.AttributeMappingStore.return_value.list.return_value = []
sys.modules["idp_common.config.attribute_mappings"] = mock_attribute_mappings
# The tenant RULE (`ingest_rejection_reason`) and the mode switch
# (`is_strict_isolation`, read from TENANT_ISOLATION_MODE) are the real ones; only
# the store is stubbed. The rule's own matrix is in
# lib/idp_common_pkg/tests/unit/config/test_tenants.py. What is tested here is that
# this Lambda consults it in strict mode, never reads anything in Off mode, and
# fails closed when it cannot.
mock_tenants_module = MagicMock()
mock_tenants_module.is_strict_isolation = real_tenants.is_strict_isolation
mock_tenants_module.ingest_rejection_reason = real_tenants.ingest_rejection_reason
sys.modules["idp_common.config.tenants"] = mock_tenants_module

# The run statuses that end a Test Studio run, kept REAL: which run records still
# vouch for a document is the property the replay tests below pin, and a stubbed set
# would let them pass against any value.
sys.modules["idp_common.testrun_status"] = real_testrun_status
# Kept REAL: which keys are sidecars, and the code the verdict path carries over,
# are the behaviour the attribute tests below pin (#1851).
sys.modules["idp_common.document_attributes"] = real_document_attributes
# The attribute index's lookup items are tested against moto in
# lib/idp_common_pkg/tests/unit/test_attribute_lookup.py. HERE: which indexed keys
# this Lambda reads and hands to create_document. Nothing is indexed by default.
mock_attribute_lookup = MagicMock()
mock_attribute_lookup.IndexedKeysStore.return_value.get.return_value = []
sys.modules["idp_common.attribute_lookup"] = mock_attribute_lookup

mock_xray_core = MagicMock()
# capture() is used as a decorator; make it a pass-through.
mock_xray_core.xray_recorder.capture.return_value = lambda fn: fn
sys.modules["aws_xray_sdk"] = MagicMock()
sys.modules["aws_xray_sdk.core"] = mock_xray_core


@pytest.fixture(autouse=True)
def mock_env():
    env_vars = {
        "QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/123456789012/test-queue",
        "DATA_RETENTION_IN_DAYS": "30",
        "OUTPUT_BUCKET": "test-output-bucket",
        "CONFIG_TABLE": "test-config-table",
        "LOG_LEVEL": "INFO",
        # index.py builds boto3 clients (sqs/s3/cloudwatch) which need a region.
        # Without this the tests inherit one from the developer's environment and
        # pass locally, then fail in CI with NoRegionError — which is exactly what
        # happened. A unit test must not depend on ambient AWS configuration.
        "AWS_DEFAULT_REGION": "us-east-1",
    }
    with patch.dict(os.environ, env_vars):
        yield


@dataclasses.dataclass(frozen=True)
class FakeAssignment:
    """Stands in for idp_common's frozen ConfigAssignment.

    Written out rather than taken from a MagicMock because every flag on it is a
    branch in the handler, and a MagicMock attribute is *truthy* — which silently
    sends every document down the `rejected` path. A frozen dataclass, like the
    real one, because the strict-mode tenant check derives a refusal from it with
    ``dataclasses.replace``.
    """

    profile: object = "active"
    revision: object = None
    source: str = "active-profile"
    mapping_prefix: object = None
    conflict: bool = False
    rejected: bool = False
    unresolvable: bool = False
    reason: str = "because"
    scope_denied: bool = False
    mapping_attribute: object = None


@pytest.fixture(autouse=True)
def benign_config_resolution(mock_env):
    """Default every test to "no mapping matched", i.e. today's behaviour.

    Tests about ingest mechanics must not have to know about prefix mappings, and a
    test that does care overrides this with its own patch.

    Depends on ``mock_env`` explicitly: importing ``index`` reads QUEUE_URL at module
    scope, so this fixture cannot run before the environment is in place.
    """
    import index

    with patch.object(
        index, "resolve_config_assignment", return_value=FakeAssignment()
    ):
        yield


def make_event(key: str) -> dict:
    return {
        "detail": {
            "bucket": {"name": "test-input-bucket"},
            "object": {"key": key},
        },
        "time": "2026-07-23T00:00:00Z",
    }


@pytest.mark.unit
class TestFolderPseudoObject:
    """The handler must ignore S3 console folder pseudo-objects."""

    def test_skips_trailing_slash_key(self):
        """A '/'-terminated key is skipped without enqueuing or tracking."""
        import index

        with (
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "delete_current_output_objects") as mock_purge,
            patch.object(index.Document, "from_s3_event") as mock_from_event,
        ):
            response = index.handler(make_event("testfolder/"), None)

        assert response["statusCode"] == 200
        assert response["skipped"] == "folder_pseudo_object"
        # No document created, no SQS message sent, event never parsed.
        # Critically: the purge must not fire for a folder event, or a
        # user creating a folder that shares a name with a real document
        # would nuke that document's output.
        mock_sqs.send_message.assert_not_called()
        mock_doc_service.create_document.assert_not_called()
        mock_from_event.assert_not_called()
        mock_purge.assert_not_called()

    def test_processes_regular_key(self):
        """A normal document key is processed (not skipped)."""
        import index

        mock_document = MagicMock()
        mock_document.config_version = "v1"
        mock_document.id = "doc.pdf"
        mock_document.input_key = "doc.pdf"
        mock_document.to_json.return_value = "{}"

        with (
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "delete_current_output_objects", return_value=0),
            patch.object(index.Document, "from_s3_event", return_value=mock_document),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            response = index.handler(make_event("doc.pdf"), None)

        assert response["statusCode"] == 200
        assert "skipped" not in response
        mock_doc_service.create_document.assert_called_once()
        mock_sqs.send_message.assert_called_once()

    def test_the_message_carries_a_run_plan_for_a_new_upload(self):
        """Every message on the document queue carries a plan; a new upload's
        says the run starts at the beginning. The body is the document's JSON,
        and the other two attributes are what they were before run plans."""
        import index

        mock_document = MagicMock()
        mock_document.config_version = "v1"
        mock_document.id = "doc.pdf"
        mock_document.input_key = "doc.pdf"
        mock_document.to_json.return_value = '{"id": "doc.pdf"}'

        with (
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service"),
            patch.object(index, "delete_current_output_objects", return_value=0),
            patch.object(index.Document, "from_s3_event", return_value=mock_document),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_sqs.send_message.return_value = {"MessageId": "mid"}
            index.handler(make_event("doc.pdf"), None)

        assert index.send_run is real_run_plan_sender.send_run
        sent = mock_sqs.send_message.call_args.kwargs
        assert sent["QueueUrl"] == index.queue_url
        assert sent["MessageBody"] == '{"id": "doc.pdf"}'
        attributes = {
            name: value["StringValue"]
            for name, value in sent["MessageAttributes"].items()
        }
        assert set(attributes) == {"EventType", "ObjectKey", "RunPlan"}
        assert attributes["EventType"] == "DocumentQueued"
        assert attributes["ObjectKey"] == "doc.pdf"
        plan = real_run_plan_models.decode(attributes["RunPlan"])
        assert plan == real_run_plan_models.RunPlan(
            kind=real_run_plan_models.RunKind.NEW_UPLOAD, start="beginning"
        )
        mock_document.serialize_document.assert_not_called()


@pytest.mark.unit
class TestReuploadCleanup:
    """Issue #719: a re-upload sharing a filename must purge the previous
    document's output artefacts before the pipeline runs, or the OCR
    function's retry-safe recovery would reinstate stale results."""

    def _run_handler(self, key: str):
        import index

        mock_document = MagicMock()
        mock_document.config_version = "v1"
        mock_document.id = key
        mock_document.input_key = key
        mock_document.to_json.return_value = "{}"

        with (
            patch.object(index, "sqs"),
            patch.object(index, "document_service"),
            patch.object(index, "s3") as mock_s3,
            patch.object(index, "delete_current_output_objects") as mock_purge,
            patch.object(index.Document, "from_s3_event", return_value=mock_document),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_purge.return_value = 5
            index.handler(make_event(key), None)
            return mock_purge, mock_s3

    def test_purges_stale_output_for_object_key(self):
        """The purge is invoked with the S3 output bucket and object key, SCOPED
        to ``pages/`` (what OCR's retry-safe recovery reads) and ``summary/``
        (the previous document's summary and the chat text cache), and given
        the input bucket so a document nested beneath the key keeps its
        outputs. ``TestReuploadPurgeAgainstS3`` runs the same call for real."""
        mock_purge, mock_s3 = self._run_handler("test1.pdf")
        mock_purge.assert_called_once_with(
            mock_s3,
            "test-output-bucket",
            "test1.pdf",
            subprefixes=("pages/", "summary/"),
            input_bucket="test-input-bucket",
        )

    def test_purge_failure_does_not_block_processing(self):
        """S3 delete failures are swallowed — the doc still gets queued."""
        import index

        mock_document = MagicMock()
        mock_document.config_version = "v1"
        mock_document.id = "doc.pdf"
        mock_document.input_key = "doc.pdf"
        mock_document.to_json.return_value = "{}"

        with (
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(index, "cloudwatch"),
            patch.object(
                index,
                "delete_current_output_objects",
                side_effect=RuntimeError("S3 outage"),
            ),
            patch.object(index.Document, "from_s3_event", return_value=mock_document),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            response = index.handler(make_event("doc.pdf"), None)

        assert response["statusCode"] == 200
        mock_doc_service.create_document.assert_called_once()
        mock_sqs.send_message.assert_called_once()

    def test_purge_failure_emits_alarmable_metric(self):
        """On a purge failure the code MUST emit ``StaleOutputPurgeFailed``
        so an operator can alarm on it — logging alone is not enough
        (log-scraping isn't provisioned by this MR, and the alternative
        would be silent stale extraction, exactly the symptom #719
        exists to prevent)."""
        import index

        mock_document = MagicMock()
        mock_document.config_version = "v1"
        mock_document.id = "doc.pdf"
        mock_document.input_key = "doc.pdf"
        mock_document.to_json.return_value = "{}"

        with (
            patch.object(index, "sqs"),
            patch.object(index, "document_service"),
            patch.object(index, "s3"),
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(
                index,
                "delete_current_output_objects",
                side_effect=RuntimeError("simulated partial-purge S3 error"),
            ),
            patch.object(index.Document, "from_s3_event", return_value=mock_document),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            index.handler(make_event("doc.pdf"), None)

        mock_cw.put_metric_data.assert_called_once()
        call = mock_cw.put_metric_data.call_args
        # Lock the exact Namespace so a future refactor that accidentally
        # passes a typo (``idp`` lowercase, ``IDP-Test``, hardcoded stack
        # name, ...) fails this test rather than silently drifting.
        # Test env's mock_env fixture doesn't set METRIC_NAMESPACE, so
        # the code's fallback ``"IDP"`` is what we expect here.
        assert call.kwargs["Namespace"] == "IDP"
        metrics = call.kwargs["MetricData"]
        assert metrics[0]["MetricName"] == "StaleOutputPurgeFailed"
        assert metrics[0]["Value"] == 1
        assert metrics[0]["Unit"] == "Count"

    def test_metric_namespace_is_read_from_module_attribute(self):
        """Regression guard against an env-var rename slipping through:
        the module-level ``METRIC_NAMESPACE`` binds at import time (before
        the autouse mock_env fixture runs), so the standard
        ``test_purge_failure_emits_alarmable_metric`` only ever exercises
        the ``os.environ.get(..., 'IDP')`` fallback branch. If someone
        renames the env var (e.g. ``METRIC_NAMESPACE`` → ``METRICS_NAMESPACE``)
        the code silently keeps hitting the fallback and prod emits
        under the wrong namespace — the alarm never fires.

        This test patches the module attribute directly to a
        stack-name-shaped value and asserts the emit uses it, so the
        template's ``METRIC_NAMESPACE: !Ref StackName`` wiring is
        actually exercised by the assertion path."""
        import index

        mock_document = MagicMock()
        mock_document.config_version = "v1"
        mock_document.id = "doc.pdf"
        mock_document.input_key = "doc.pdf"
        mock_document.to_json.return_value = "{}"

        with (
            patch.object(index, "sqs"),
            patch.object(index, "document_service"),
            patch.object(index, "s3"),
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "METRIC_NAMESPACE", "idp-dev-qs"),
            patch.object(
                index,
                "delete_current_output_objects",
                side_effect=RuntimeError("purge failed"),
            ),
            patch.object(index.Document, "from_s3_event", return_value=mock_document),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            index.handler(make_event("doc.pdf"), None)

        assert mock_cw.put_metric_data.call_args.kwargs["Namespace"] == "idp-dev-qs"

    def test_metric_emit_failure_is_swallowed(self):
        """Telemetry must not affect document ingest — if PutMetricData
        itself fails (throttled, network blip), the doc still gets
        queued. Belt-and-braces on the metric emit's try/except."""
        import index

        mock_document = MagicMock()
        mock_document.config_version = "v1"
        mock_document.id = "doc.pdf"
        mock_document.input_key = "doc.pdf"
        mock_document.to_json.return_value = "{}"

        with (
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(
                index,
                "delete_current_output_objects",
                side_effect=RuntimeError("purge failed"),
            ),
            patch.object(index.Document, "from_s3_event", return_value=mock_document),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            # Metric emit ALSO fails — doc should still queue.
            mock_cw.put_metric_data.side_effect = RuntimeError("CW throttle")
            response = index.handler(make_event("doc.pdf"), None)

        assert response["statusCode"] == 200
        mock_doc_service.create_document.assert_called_once()
        mock_sqs.send_message.assert_called_once()

    def test_purge_runs_before_create_document(self):
        """Ordering matters: OCR must see the purged prefix, so the purge
        must happen before the tracking record is put and the message enqueued."""
        import index

        mock_document = MagicMock()
        mock_document.config_version = "v1"
        mock_document.id = "doc.pdf"
        mock_document.input_key = "doc.pdf"
        mock_document.to_json.return_value = "{}"

        call_order = []

        def record_purge(*args, **kwargs):
            call_order.append("purge")
            return 3

        def record_create(*args, **kwargs):
            call_order.append("create_document")
            return "doc.pdf"

        def record_send(*args, **kwargs):
            call_order.append("send_message")
            return {"MessageId": "mid"}

        with (
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index, "delete_current_output_objects", side_effect=record_purge
            ),
            patch.object(index.Document, "from_s3_event", return_value=mock_document),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.create_document.side_effect = record_create
            mock_sqs.send_message.side_effect = record_send
            index.handler(make_event("doc.pdf"), None)

        assert call_order == ["purge", "create_document", "send_message"]


# --- Malware-scanning ingest gate --------------------------------------------
#
# Every test below drives `index.handler` rather than the helpers, because the
# property that matters is end-to-end: for a given event and configuration, does
# a document reach SQS or not. A test that called `decide_admission` alone would
# pass while the handler ignored its answer.


def make_scan_result_event(
    key: str = "doc.pdf",
    bucket: str = "test-input-bucket",
    scan_status: str = "COMPLETED",
    result_status: str = "NO_THREATS_FOUND",
    threats=None,
    status_reasons=None,
) -> dict:
    """A GuardDuty 'Object Scan Result' event, shaped as the service sends it."""
    return {
        "detail-type": "GuardDuty Malware Protection Object Scan Result",
        "source": "aws.guardduty",
        "time": "2026-10-11T00:00:00Z",
        "detail": {
            "schemaVersion": "1.0",
            "scanStatus": scan_status,
            "resourceType": "S3_OBJECT",
            "s3ObjectDetails": {
                "bucketName": bucket,
                "objectKey": key,
                "eTag": "etag",
                "versionId": "vid",
                "s3Throttled": False,
            },
            "scanResultDetails": {
                "scanResultStatus": result_status,
                "threats": threats,
                "statusReasons": status_reasons,
            },
        },
    }


class ConditionalCheckFailed(Exception):
    """Stands in for idp_common's DynamoDBError on a lost compare-and-set.

    The handler branches on the ``error_code`` attribute rather than the
    exception class, so this reproduces the shape it actually reads.
    """

    def __init__(self):
        super().__init__("The conditional request failed")
        self.error_code = "ConditionalCheckFailedException"


def _mock_document(key="doc.pdf"):
    doc = MagicMock()
    doc.config_version = "v1"
    doc.config_revision = None
    doc.id = key
    doc.input_key = key
    doc.to_json.return_value = "{}"
    doc.malware_scan_status = None
    doc.malware_scan_result = None
    doc.malware_scan_threat = None
    doc.malware_scan_reasons = []
    doc.malware_scan_time = None
    doc.malware_scan_version_id = None
    return doc


def _row_double(status=Status.MALWARE_SCANNING, version_id="v:vid"):
    """A document as the TRACKING TABLE really returns it.

    ⚠️ Deliberately missing `input_bucket`, `output_bucket`, `config_version` and
    `forced_document_class`, because `_document_to_create_item` does not persist
    them — it writes the key, the status, the timestamps, the submission source
    and the test-set id, and nothing else.

    Returning a fully populated `_mock_document()` here instead would let every
    assertion pass while a row-built verdict path handed the pipeline
    `input_bucket=None` — OCR reading `s3://None/<key>` and failing the document.
    A double richer than the thing it doubles is the blind spot, so this one is
    kept as poor as the real thing.
    """
    doc = MagicMock()
    doc.id = "doc.pdf"
    doc.input_key = "doc.pdf"
    doc.input_bucket = None
    doc.output_bucket = None
    doc.config_version = None
    doc.config_revision = None
    doc.forced_document_class = None
    doc.status = status
    doc.malware_scan_version_id = version_id
    doc.initial_event_time = "2026-10-11T09:00:00Z"
    doc.queued_time = "2026-10-11T09:00:01Z"
    doc.trace_id = "1-upload-trace"
    doc.submission_source = None
    doc.test_set_id = None
    return doc


@pytest.mark.unit
class TestGateIsOffByDefault:
    """With MalwareScanning DISABLED nothing about ingest changes.

    This is the property the whole feature's safety rests on: every existing
    deployment keeps today's behaviour byte for byte, so the gate cannot break an
    ingest path by being merged.
    """

    def test_upload_is_queued_immediately(self):
        import index

        doc = _mock_document()
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", False),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(index, "delete_current_output_objects", return_value=0),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            response = index.handler(make_event("doc.pdf"), None)

        assert doc.status == Status.QUEUED
        assert "held_for_malware_scan" not in response
        mock_doc_service.create_document.assert_called_once()
        mock_sqs.send_message.assert_called_once()

    def test_a_verdict_arriving_anyway_is_refused_not_acted_on(self):
        """A stale rule, or a stack switched to DISABLED mid-flight.

        Admitting on the strength of it would be acting on a gate this stack no
        longer claims to run, and the document row would move without anyone
        having asked for scanning.
        """
        import index

        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", False),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
        ):
            response = index.handler(make_scan_result_event(), None)

        assert response["skipped"] == "scanning_disabled"
        mock_sqs.send_message.assert_not_called()
        mock_doc_service.update_document_status.assert_not_called()


@pytest.mark.unit
class TestGateHoldsTheUpload:
    """With scanning enabled an upload is recorded but NOT enqueued."""

    def _run(self, key="doc.pdf"):
        import index

        doc = _mock_document(key)
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "MALWARE_SCANNING_MODE", "CREATE_PLAN"),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(index, "delete_current_output_objects", return_value=0),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            response = index.handler(make_event(key), None)
        return response, doc, mock_sqs, mock_doc_service

    def test_document_is_created_in_malware_scanning(self):
        response, doc, _, mock_doc_service = self._run()
        assert doc.status == Status.MALWARE_SCANNING
        assert response["held_for_malware_scan"] is True
        mock_doc_service.create_document.assert_called_once()

    def test_nothing_is_enqueued(self):
        """The whole point: no SQS message means no Step Functions execution, so
        an infected file's bytes never reach OCR, image rendering or Bedrock."""
        _, _, mock_sqs, _ = self._run()
        mock_sqs.send_message.assert_not_called()

    def test_the_stale_output_purge_still_runs_on_upload(self):
        """#719 is about the key's previous occupant, which this upload has
        already replaced — so it must happen now, not when the verdict lands."""
        import index

        doc = _mock_document()
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "sqs"),
            patch.object(index, "document_service"),
            patch.object(index, "s3") as mock_s3,
            patch.object(index, "delete_current_output_objects") as mock_purge,
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_purge.return_value = 2
            index.handler(make_event("doc.pdf"), None)

        mock_purge.assert_called_once_with(
            mock_s3,
            "test-output-bucket",
            "doc.pdf",
            subprefixes=("pages/", "summary/"),
            input_bucket="test-input-bucket",
        )


@pytest.mark.unit
class TestValidationObjectIsNotADocument:
    """GuardDuty PUTs a probe object into the protected bucket to prove it can
    write. It arrives as an ordinary Object Created event, and without a skip it
    becomes a phantom document in the UI — one per stack, and another every time
    the plan revalidates."""

    def test_upload_of_the_probe_object_is_skipped(self):
        import index

        with (
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "delete_current_output_objects") as mock_purge,
            patch.object(index.Document, "from_s3_event") as mock_from_event,
        ):
            response = index.handler(
                make_event("malware-protection-resource-validation-object"), None
            )

        assert response["skipped"] == "malware_validation_object"
        mock_sqs.send_message.assert_not_called()
        mock_doc_service.create_document.assert_not_called()
        mock_from_event.assert_not_called()
        mock_purge.assert_not_called()

    def test_a_prefixed_probe_object_is_also_skipped(self):
        """A plan scoped to object prefixes writes the probe under each prefix,
        so matching only the bucket-root form would reintroduce the phantom."""
        import index

        with (
            patch.object(index, "sqs"),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index.Document, "from_s3_event"),
        ):
            response = index.handler(
                make_event("incoming/malware-protection-resource-validation-object"),
                None,
            )

        assert response["skipped"] == "malware_validation_object"
        mock_doc_service.create_document.assert_not_called()

    def test_the_skip_does_not_depend_on_scanning_being_enabled(self):
        """In GATE_ONLY the plan is managed outside this stack and can be
        attached at any time, so the probe can arrive while this stack's own
        parameter still reads DISABLED."""
        import index

        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", False),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index.Document, "from_s3_event"),
        ):
            response = index.handler(
                make_event("malware-protection-resource-validation-object"), None
            )

        assert response["skipped"] == "malware_validation_object"
        mock_doc_service.create_document.assert_not_called()

    def test_a_verdict_for_the_probe_object_is_ignored(self):
        import index

        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "document_service") as mock_doc_service,
        ):
            response = index.handler(
                make_scan_result_event(
                    key="malware-protection-resource-validation-object"
                ),
                None,
            )

        assert response["skipped"] == "malware_validation_object"
        mock_doc_service.update_document_status.assert_not_called()


@pytest.mark.unit
class TestWorkflowIntakeIsNotADocument:
    """An upload under the workflow intake root starts a workflow case (the workflows
    stack's trigger function), and the case's run_profile step submits a copy under
    workflows/. Processing the upload here too would process the document twice."""

    INTAKE = "workflow-intake/"

    def _upload(self, key, prefix):
        import index

        doc = _mock_document(key)
        with (
            patch.object(index, "WORKFLOW_INTAKE_PREFIX", prefix),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "delete_current_output_objects", return_value=0),
            patch.object(index.Document, "from_s3_event", return_value=doc) as build,
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            response = index.handler(make_event(key), None)
        return response, mock_sqs, mock_doc_service, build

    def test_an_upload_under_the_root_is_skipped(self):
        response, mock_sqs, mock_doc_service, build = self._upload(
            "workflow-intake/pet-claims/claim.pdf", self.INTAKE
        )
        assert response["skipped"] == "workflow_intake"
        build.assert_not_called()
        mock_doc_service.create_document.assert_not_called()
        mock_sqs.send_message.assert_not_called()

    @pytest.mark.parametrize(
        "key",
        [
            # The case's own submission, and every ordinary upload: processed, so a
            # wait_document step still correlates documents outside the root.
            "workflows/c-1/read/claim.pdf",
            "inbox/vet-notes.pdf",
            # Compared as the literal key, as the trigger's EventBridge rule is.
            "workflow-intake-other/claim.pdf",
            "/workflow-intake/claim.pdf",
        ],
    )
    def test_an_upload_outside_the_root_is_processed(self, key):
        response, mock_sqs, mock_doc_service, _ = self._upload(key, self.INTAKE)
        assert "skipped" not in response
        mock_doc_service.create_document.assert_called_once()
        mock_sqs.send_message.assert_called_once()

    def test_with_workflows_off_the_root_is_an_ordinary_prefix(self):
        response, mock_sqs, _, _ = self._upload(
            "workflow-intake/pet-claims/claim.pdf", ""
        )
        assert "skipped" not in response
        mock_sqs.send_message.assert_called_once()

    def test_a_verdict_for_an_intake_object_is_ignored_not_raised(self):
        """The plan scans the whole bucket; with no row for the upload, handling its
        verdict as a document's would raise on every retry. The case's copy under
        workflows/ is scanned and gated on its own."""
        import index

        with (
            patch.object(index, "WORKFLOW_INTAKE_PREFIX", self.INTAKE),
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "document_service") as mock_doc_service,
        ):
            response = index.handler(
                make_scan_result_event(key="workflow-intake/pet-claims/claim.pdf"),
                None,
            )
        assert response["skipped"] == "workflow_intake"
        mock_doc_service.get_document.assert_not_called()
        mock_doc_service.update_document_status.assert_not_called()


@pytest.mark.unit
class TestWorkflowRecordsAreNotDocuments:
    """An object under the workflow records root is a JSON record that a workflow
    lookup step reads. Processing it as a document would give it a tracking row and a
    pipeline run it has no use for."""

    RECORDS = "workflow-records/"

    def _upload(self, key, prefix):
        import index

        doc = _mock_document(key)
        with (
            patch.object(index, "WORKFLOW_RECORDS_PREFIX", prefix),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "delete_current_output_objects", return_value=0),
            patch.object(index.Document, "from_s3_event", return_value=doc) as build,
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            response = index.handler(make_event(key), None)
        return response, mock_sqs, mock_doc_service, build

    def test_an_upload_under_the_root_is_skipped(self):
        response, mock_sqs, mock_doc_service, build = self._upload(
            "workflow-records/tms/loads/48213.json", self.RECORDS
        )
        assert response["skipped"] == "workflow_record"
        build.assert_not_called()
        mock_doc_service.create_document.assert_not_called()
        mock_sqs.send_message.assert_not_called()

    @pytest.mark.parametrize(
        "key",
        [
            "inbox/rate-confirmation.pdf",
            # Compared as the literal key.
            "workflow-records-other/48213.json",
            "/workflow-records/tms/loads/48213.json",
        ],
    )
    def test_an_upload_outside_the_root_is_processed(self, key):
        response, mock_sqs, mock_doc_service, _ = self._upload(key, self.RECORDS)
        assert "skipped" not in response
        mock_doc_service.create_document.assert_called_once()
        mock_sqs.send_message.assert_called_once()

    def test_with_workflows_off_the_root_is_an_ordinary_prefix(self):
        response, mock_sqs, _, _ = self._upload(
            "workflow-records/tms/loads/48213.json", ""
        )
        assert "skipped" not in response
        mock_sqs.send_message.assert_called_once()

    def test_a_verdict_for_a_record_is_ignored_not_raised(self):
        """The plan scans the whole bucket; with no row for the upload, handling its
        verdict as a document's would raise on every retry."""
        import index

        with (
            patch.object(index, "WORKFLOW_RECORDS_PREFIX", self.RECORDS),
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "document_service") as mock_doc_service,
        ):
            response = index.handler(
                make_scan_result_event(key="workflow-records/tms/loads/48213.json"),
                None,
            )
        assert response["skipped"] == "workflow_record"
        mock_doc_service.get_document.assert_not_called()
        mock_doc_service.update_document_status.assert_not_called()


@pytest.mark.unit
class TestAdmissionPolicy:
    """`decide_admission` is the policy, and it DEFAULT-DENIES.

    Driven directly because it is pure; the handler's use of its answer is
    covered by TestVerdictHandling below.
    """

    def test_a_completed_clean_scan_admits(self):
        import index

        assert index.decide_admission("COMPLETED", "NO_THREATS_FOUND", False) == (
            Status.QUEUED,
            "clean",
        )

    def test_threats_found_quarantines_regardless_of_the_unscannable_policy(self):
        """`allow_unscannable` must not be readable as 'allow anything'."""
        import index

        for allow in (False, True):
            assert index.decide_admission("COMPLETED", "THREATS_FOUND", allow) == (
                Status.QUARANTINED,
                "threats_found",
            )

    @pytest.mark.parametrize(
        "scan_status,result_status",
        [
            ("SKIPPED", "UNSUPPORTED"),
            ("SKIPPED", "ACCESS_DENIED"),
            ("FAILED", "FAILED"),
            # Unrecognised values, which is what a future GuardDuty API addition
            # or a malformed event looks like from here.
            ("COMPLETED", ""),
            ("", ""),
            ("COMPLETED", "SOME_FUTURE_STATUS"),
            # The documented pair disagreeing: a payload this code does not
            # understand, so it must not be read as clean.
            ("SKIPPED", "NO_THREATS_FOUND"),
        ],
    )
    def test_everything_else_is_blocked_when_failing_closed(
        self, scan_status, result_status
    ):
        import index

        status, reason = index.decide_admission(scan_status, result_status, False)
        assert status == Status.MALWARE_SCAN_FAILED
        assert reason == "unscannable_blocked"

    @pytest.mark.parametrize(
        "scan_status,result_status",
        [("SKIPPED", "UNSUPPORTED"), ("FAILED", "FAILED"), ("COMPLETED", "")],
    )
    def test_the_same_cases_are_admitted_when_failing_open(
        self, scan_status, result_status
    ):
        import index

        status, reason = index.decide_admission(scan_status, result_status, True)
        assert status == Status.QUEUED
        assert reason == "unscannable_allowed"


@pytest.mark.unit
class TestTheUnscannableCeiling:
    """The config policy is Admin-editable from the web UI; the stack parameter
    is not. So `on_unscannable: allow` must be unable to admit anything on its
    own, or the posture is one UI edit deep."""

    def _allow(self, ceiling, config_value):
        import index

        fake_config = {"malware_scanning": {"on_unscannable": config_value}}
        with (
            patch.object(index, "ALLOW_UNSCANNABLE_CEILING", ceiling),
            patch.dict(
                sys.modules,
                {"idp_common.config": MagicMock(get_config=lambda **kw: fake_config)},
            ),
        ):
            return index.malware_policy_for()["allow_unscannable"]

    def test_config_allow_with_the_ceiling_down_is_refused(self):
        assert self._allow(ceiling=False, config_value="allow") is False

    def test_config_allow_with_the_ceiling_up_is_honoured(self):
        assert self._allow(ceiling=True, config_value="allow") is True

    def test_config_block_with_the_ceiling_up_still_blocks(self):
        assert self._allow(ceiling=True, config_value="block") is False

    def test_an_absent_config_section_blocks(self):
        import index

        with (
            patch.object(index, "ALLOW_UNSCANNABLE_CEILING", True),
            patch.dict(
                sys.modules,
                {"idp_common.config": MagicMock(get_config=lambda **kw: {})},
            ),
        ):
            assert index.malware_policy_for()["allow_unscannable"] is False

    def test_an_unreadable_config_blocks(self):
        """An unreadable policy is not a permissive one."""
        import index

        def boom(**kwargs):
            raise RuntimeError("DynamoDB unavailable")

        with (
            patch.object(index, "ALLOW_UNSCANNABLE_CEILING", True),
            patch.dict(sys.modules, {"idp_common.config": MagicMock(get_config=boom)}),
        ):
            assert index.malware_policy_for()["allow_unscannable"] is False


@pytest.mark.unit
class TestVerdictHandling:
    """What the handler does with each verdict, end to end."""

    def _run(self, event, allow_unscannable=False, key="doc.pdf"):
        import index

        doc = _mock_document(key)
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "sns") as mock_sns,
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "ALERTS_TOPIC_ARN", "arn:aws:sns:us-east-1:1:alerts"),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={
                    "allow_unscannable": allow_unscannable,
                    "alert_on_block": True,
                },
            ),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index, "resolve_configuration", return_value=None),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.return_value = _row_double()
            response = index.handler(event, None)
        return response, doc, mock_sqs, mock_sns, mock_cw, mock_doc_service

    def test_a_clean_verdict_enqueues_the_document(self):
        response, doc, mock_sqs, _, mock_cw, mock_doc_service = self._run(
            make_scan_result_event()
        )

        assert response["queued"] is True
        assert response["malware_verdict"] == "clean"
        assert doc.status == Status.QUEUED
        mock_sqs.send_message.assert_called_once()
        mock_doc_service.update_document_status.assert_called_once()
        assert "MalwareScanClean" in str(mock_cw.put_metric_data.call_args_list)

    def test_the_transition_is_a_compare_and_set(self):
        """GuardDuty delivers at least once, so an unconditional write would let
        a duplicate verdict enqueue the same document twice."""
        _, _, _, _, _, mock_doc_service = self._run(make_scan_result_event())

        kwargs = mock_doc_service.update_document_status.call_args.kwargs
        assert kwargs["condition_expression"] == (
            "attribute_exists(PK) AND #ObjectStatus = :scanning "
            "AND #MalwareScanVersionId = :verdict_version"
        )
        assert kwargs["extra_attributes"][":scanning"] == "MALWARE_SCANNING"

    def test_the_condition_also_pins_the_object_version(self):
        """The status clause alone would let a clean verdict for one upload admit
        a different one — see TestSameKeyReuploadRace below."""
        _, _, _, _, _, mock_doc_service = self._run(make_scan_result_event())

        kwargs = mock_doc_service.update_document_status.call_args.kwargs
        assert (
            "#MalwareScanVersionId = :verdict_version" in kwargs["condition_expression"]
        )
        # "vid" is what make_scan_result_event puts in s3ObjectDetails.versionId.
        assert kwargs["extra_attributes"][":verdict_version"] == "v:vid"
        # SET as well as compared, because an expression attribute NAME has to be
        # registered by the SET clause; referencing it only in the condition makes
        # DynamoDB reject the request as malformed.
        assert kwargs["extra_attributes"]["MalwareScanVersionId"] == "v:vid"

    def test_the_verdict_and_the_status_land_in_one_write(self):
        """Two writes would leave a window where the UI shows QUARANTINED with no
        threat name to display."""
        _, _, _, _, _, mock_doc_service = self._run(
            make_scan_result_event(
                result_status="THREATS_FOUND",
                threats=[{"name": "EICAR-Test-File (not a virus)"}],
            )
        )

        assert mock_doc_service.update_document_status.call_count == 1
        extra = mock_doc_service.update_document_status.call_args.kwargs[
            "extra_attributes"
        ]
        assert extra["MalwareScanResult"] == "THREATS_FOUND"
        assert extra["MalwareScanThreat"] == "EICAR-Test-File (not a virus)"
        assert extra["MalwareScanStatus"] == "COMPLETED"
        assert extra["MalwareScanTime"] == "2026-10-11T00:00:00Z"

    def test_the_clean_verdict_is_recorded_too(self):
        """ "The scan ran and found nothing" is the observation an auditor needs,
        and without it an absent verdict is ambiguous between clean and never
        scanned."""
        _, doc, _, _, _, mock_doc_service = self._run(make_scan_result_event())

        extra = mock_doc_service.update_document_status.call_args.kwargs[
            "extra_attributes"
        ]
        assert extra["MalwareScanResult"] == "NO_THREATS_FOUND"
        assert doc.malware_scan_result == "NO_THREATS_FOUND"

    def test_threats_found_quarantines_and_does_not_enqueue(self):
        response, doc, mock_sqs, mock_sns, mock_cw, _ = self._run(
            make_scan_result_event(
                result_status="THREATS_FOUND",
                threats=[{"name": "EICAR-Test-File (not a virus)"}],
            )
        )

        assert response["queued"] is False
        assert doc.status == Status.QUARANTINED
        mock_sqs.send_message.assert_not_called()
        mock_sns.publish.assert_called_once()
        assert "MalwareScanThreatsFound" in str(mock_cw.put_metric_data.call_args_list)

    def test_the_alert_names_the_threat_and_the_object(self):
        """An operator reading the alert must not have to go and find out what
        was detected or where it is."""
        _, _, _, mock_sns, _, _ = self._run(
            make_scan_result_event(
                result_status="THREATS_FOUND",
                threats=[{"name": "EICAR-Test-File (not a virus)"}],
            )
        )

        message = mock_sns.publish.call_args.kwargs["Message"]
        assert "EICAR-Test-File (not a virus)" in message
        assert "s3://test-input-bucket/doc.pdf" in message
        assert "QUARANTINED" in message

    def test_an_unscannable_document_is_blocked_by_default(self):
        response, doc, mock_sqs, mock_sns, mock_cw, _ = self._run(
            make_scan_result_event(
                scan_status="SKIPPED",
                result_status="UNSUPPORTED",
                status_reasons=["PASSWORD_PROTECTED"],
            )
        )

        assert doc.status == Status.MALWARE_SCAN_FAILED
        assert response["malware_verdict"] == "unscannable_blocked"
        mock_sqs.send_message.assert_not_called()
        mock_sns.publish.assert_called_once()
        assert "PASSWORD_PROTECTED" in mock_sns.publish.call_args.kwargs["Message"]
        assert "MalwareScanUnscannableBlocked" in str(
            mock_cw.put_metric_data.call_args_list
        )

    def test_an_unscannable_document_is_admitted_when_allowed_and_still_alerts(self):
        """Admitted under an explicit policy, and still worth saying out loud: an
        unscanned document went into the pipeline."""
        response, doc, mock_sqs, mock_sns, mock_cw, _ = self._run(
            make_scan_result_event(
                scan_status="SKIPPED",
                result_status="UNSUPPORTED",
                status_reasons=["PASSWORD_PROTECTED"],
            ),
            allow_unscannable=True,
        )

        assert doc.status == Status.QUEUED
        assert response["malware_verdict"] == "unscannable_allowed"
        mock_sqs.send_message.assert_called_once()
        mock_sns.publish.assert_called_once()
        assert "ADMITTED" in mock_sns.publish.call_args.kwargs["Message"]
        assert "MalwareScanUnscannableAllowed" in str(
            mock_cw.put_metric_data.call_args_list
        )

    def test_a_verdict_for_another_bucket_is_ignored(self):
        response, _, mock_sqs, _, _, mock_doc_service = self._run(
            make_scan_result_event(bucket="someone-elses-bucket")
        )

        assert response["skipped"] == "other_bucket"
        mock_sqs.send_message.assert_not_called()
        mock_doc_service.update_document_status.assert_not_called()

    def test_a_verdict_with_no_object_details_is_ignored(self):
        import index

        event = make_scan_result_event()
        event["detail"]["s3ObjectDetails"] = {}
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "document_service") as mock_doc_service,
        ):
            response = index.handler(event, None)

        assert response["skipped"] == "malformed_scan_result"
        mock_doc_service.update_document_status.assert_not_called()


@pytest.mark.unit
class TestVerdictDeliveredMoreThanOnce:
    """GuardDuty's at-least-once delivery, and the upload/verdict race."""

    def _run_with_condition_failure(self, existing_status, key="doc.pdf"):
        """The row exists and is no longer MALWARE_SCANNING: a duplicate verdict."""
        import index

        doc = _mock_document(key)
        doc.status = existing_status

        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "sns") as mock_sns,
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index, "resolve_configuration", return_value=None),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.update_document_status.side_effect = (
                ConditionalCheckFailed()
            )
            mock_doc_service.get_document.return_value = doc
            response = index.handler(make_scan_result_event(key=key), None)
        return response, mock_sqs, mock_sns, mock_cw

    def _expect_raise(self, key="doc.pdf"):
        """Same setup, but the row is ABSENT so the handler must raise.

        A separate helper rather than a try/except in the one above: a helper
        that returns either a response or an exception makes every caller
        re-discover which it got, and a caller that forgot to check would assert
        nothing.
        """
        import index

        doc = _mock_document(key)
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "sns"),
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index, "resolve_configuration", return_value=None),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.update_document_status.side_effect = (
                ConditionalCheckFailed()
            )
            mock_doc_service.get_document.return_value = None
            with pytest.raises(index.ScanVerdictBeforeIngestError) as caught:
                index.handler(make_scan_result_event(key=key), None)
        return caught.value, mock_sqs, mock_cw

    def test_a_duplicate_verdict_does_not_enqueue_twice(self):
        """The document is already QUEUED, so this delivery must do nothing."""
        response, mock_sqs, mock_sns, mock_cw = self._run_with_condition_failure(
            Status.QUEUED
        )

        assert response["duplicate"] is True
        mock_sqs.send_message.assert_not_called()
        mock_sns.publish.assert_not_called()
        assert "MalwareScanVerdictDuplicate" in str(
            mock_cw.put_metric_data.call_args_list
        )

    def test_a_verdict_for_an_already_quarantined_document_does_nothing(self):
        response, mock_sqs, mock_sns, _ = self._run_with_condition_failure(
            Status.QUARANTINED
        )

        assert response["duplicate"] is True
        mock_sqs.send_message.assert_not_called()
        # No second alert: one detection, one notification.
        mock_sns.publish.assert_not_called()

    def test_a_verdict_arriving_before_the_upload_event_raises_for_retry(self):
        """Creating the row here instead would race the upload path into
        overwriting a terminal status with MALWARE_SCANNING, hanging the document
        for good. Raising hands it to Lambda's asynchronous retry."""
        error, mock_sqs, mock_cw = self._expect_raise()

        assert "before its document row existed" in str(error)
        mock_sqs.send_message.assert_not_called()
        assert "MalwareScanVerdictBeforeIngest" in str(
            mock_cw.put_metric_data.call_args_list
        )

    def test_a_non_condition_error_is_not_swallowed(self):
        """Only a lost compare-and-set is interpreted. A throttle or an IAM
        failure must surface, or a document silently never gets a verdict."""
        import index

        doc = _mock_document()
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs"),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index, "resolve_configuration", return_value=None),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.update_document_status.side_effect = RuntimeError(
                "ProvisionedThroughputExceededException"
            )
            with pytest.raises(RuntimeError, match="ProvisionedThroughput"):
                index.handler(make_scan_result_event(), None)


@pytest.mark.unit
class TestSqsFailureAfterAdmission:
    """The one window where a document could stall with no workflow and no
    message: the status is already QUEUED but the send failed, so a retry takes
    the duplicate path and never enqueues it."""

    def test_the_status_is_reverted_so_the_retry_can_enqueue(self):
        import index

        doc = _mock_document()
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index, "resolve_configuration", return_value=None),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_sqs.send_message.side_effect = RuntimeError("SQS unavailable")
            with pytest.raises(RuntimeError, match="SQS unavailable"):
                index.handler(make_scan_result_event(), None)

            calls = mock_doc_service.update_document_status.call_args_list

        # Two writes: the admission, then the revert.
        assert len(calls) == 2
        assert calls[0].args[1] == Status.QUEUED
        assert calls[1].args[1] == Status.MALWARE_SCANNING
        # ⚠️ The revert is CONDITIONAL on the row still being this invocation's
        # admission (status QUEUED, scan time this verdict's). If the SQS send
        # actually reached the service and only the response was lost, a retry
        # re-admits and sends a second message — an unconditional revert would
        # then re-open the gate with a message already in flight, so the
        # admission would be delivered twice. The condition's refusal is the
        # signal to leave the row alone and let the retry's own compare-and-set
        # decide.
        revert_condition = calls[1].kwargs["condition_expression"]
        assert "#ObjectStatus = :queued" in revert_condition
        assert "#MalwareScanTime = :verdict_time" in revert_condition
        assert calls[1].kwargs["extra_attributes"][":queued"] == "QUEUED"


@pytest.mark.unit
class TestRefusedJobsApiDocument:
    """A /Jobs API batch must not hang because one of its files was refused.

    job_tracker is driven by Step Functions execution events, and a refused
    document never starts an execution — so without this the Files map keeps the
    file non-terminal, no results.zip is written, and GET /jobs/<id> answers
    IN_PROGRESS indefinitely.
    """

    def _run(
        self,
        key,
        result_status="THREATS_FOUND",
        job_complete=True,
        job_tracker_name="idp-JobTracker",
    ):
        import index

        doc = _mock_document(key)
        mock_job_completion.finalize_job_file.reset_mock()
        mock_job_completion.finalize_job_file.return_value = {
            "found": True,
            "files": {},
            "job_complete": job_complete,
            "results_ready": False,
            "results_deferred": job_complete,
        }
        self.lambda_client = MagicMock()
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs"),
            patch.object(index, "sns"),
            patch.object(index, "cloudwatch"),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(index, "job_service", MagicMock()),
            patch.object(index, "lambda_client", self.lambda_client),
            patch.dict(
                index.os.environ,
                {"JOB_TRACKER_FUNCTION_NAME": job_tracker_name},
                clear=False,
            ),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index, "resolve_configuration", return_value=None),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.return_value = doc
            index.handler(
                make_scan_result_event(
                    key=key,
                    result_status=result_status,
                    threats=[{"name": "EICAR-Test-File (not a virus)"}],
                ),
                None,
            )
        return mock_job_completion.finalize_job_file

    def test_a_quarantined_job_file_is_marked_terminal(self):
        finalize = self._run("jobs/job-123/scan.pdf")

        finalize.assert_called_once()
        kwargs = finalize.call_args.kwargs
        assert kwargs["job_id"] == "job-123"
        assert kwargs["filename"] == "scan.pdf"

    def test_the_files_map_gets_FAILED_not_the_malware_status(self):
        """Three separate copies of the terminal-status set read that map
        (job_tracker, api_handler.compute_job_status, the job list resolver), so
        a value none of them knows would hang the job in a new way. The precise
        reason stays on the document row."""
        finalize = self._run("jobs/job-123/scan.pdf")

        assert finalize.call_args.kwargs["status"] == Status.FAILED

    def test_an_unscannable_job_file_is_also_finalized(self):
        finalize = self._run("jobs/job-123/locked.pdf", result_status="UNSUPPORTED")

        finalize.assert_called_once()
        assert finalize.call_args.kwargs["status"] == Status.FAILED

    def test_an_ordinary_upload_does_not_touch_the_job_table(self):
        finalize = self._run("not-a-job/doc.pdf")

        finalize.assert_not_called()

    def test_a_clean_job_file_is_left_to_job_tracker(self):
        """It runs a workflow, so the execution-status-change event is what
        finalizes it. Doing it here as well would mark it FAILED before it ran."""
        finalize = self._run("jobs/job-123/clean.pdf", result_status="NO_THREATS_FOUND")

        finalize.assert_not_called()

    def test_the_gate_does_not_build_the_results_zip_itself(self):
        """The IAM and the sizing both say it cannot.

        `QueueSender` is 128 MB with a 30 s timeout and holds no get/put on the
        output bucket — only ListBucket and DeleteObject for the #719 purge —
        while `create_results_zip` reads every output object and writes the zip.
        Calling it here returned AccessDenied, which the caller swallows, so the
        job never got `ResultsReady` and `GET /jobs/<id>` answered IN_PROGRESS
        for ever: the exact hang this path exists to prevent.
        """
        finalize = self._run("jobs/job-123/scan.pdf")

        assert finalize.call_args.kwargs["build_results"] is False

    def test_a_refusal_that_completes_the_batch_delegates_the_zip(self):
        """The ordering that hangs, and the only one that needs this.

        `job_tracker` fires on Step Functions state changes, so when the refused
        file is the LAST to go terminal there is no further event and nothing
        would ever build the zip. The gate therefore hands the job to the one
        function that is resourced and granted for it.
        """
        self._run("jobs/job-123/scan.pdf", job_complete=True)

        self.lambda_client.invoke.assert_called_once()
        kwargs = self.lambda_client.invoke.call_args.kwargs
        assert kwargs["FunctionName"] == "idp-JobTracker"
        # Asynchronous: the gate must not wait on a 900 s zip inside its own 30 s
        # timeout, and it has nothing to do with the answer.
        assert kwargs["InvocationType"] == "Event"
        assert json.loads(kwargs["Payload"]) == {
            "idpJobCompletion": {"jobId": "job-123"}
        }

    def test_a_refusal_that_leaves_the_batch_running_delegates_nothing(self):
        """Other files are still in flight, so one of their execution-status
        events will complete the job by the normal route. Delegating here would
        zip a partial result and mark it ready."""
        self._run("jobs/job-123/scan.pdf", job_complete=False)

        self.lambda_client.invoke.assert_not_called()

    def test_a_missing_job_tracker_name_is_reported_not_crashed(self):
        """Expected only on a misconfiguration: the variable is conditional on
        the same `DeployApiGateway` as `JobTracker`, and without the Jobs API a
        `jobs/` document cannot exist. The document's own status is already
        written, so the refusal still held — what is lost is the job's zip, and
        it is metered rather than raised."""
        self._run("jobs/job-123/scan.pdf", job_tracker_name="")

        self.lambda_client.invoke.assert_not_called()

    def test_a_failed_delegation_does_not_break_the_refusal(self):
        """The refusal is the security-relevant half and is already persisted.
        Raising here would re-run the verdict handler, which would take the
        duplicate path and not retry this, so it would cost an invocation and
        change nothing."""
        import index

        self.lambda_client = MagicMock()
        self.lambda_client.invoke.side_effect = RuntimeError("TooManyRequests")
        with (
            patch.object(index, "lambda_client", self.lambda_client),
            patch.object(index, "cloudwatch"),
            patch.dict(
                index.os.environ,
                {"JOB_TRACKER_FUNCTION_NAME": "idp-JobTracker"},
                clear=False,
            ),
        ):
            # Returns None rather than raising; that is the whole assertion.
            assert index._delegate_job_results("job-123") is None


@pytest.mark.unit
class TestEventDispatch:
    """Two event types reach this function, and a third must not be guessed at."""

    def test_an_event_with_no_detail_type_is_treated_as_an_upload(self):
        """The only event this function had for its whole life, and some callers
        build the event by hand."""
        import index

        doc = _mock_document()
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", False),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service"),
            patch.object(index, "s3"),
            patch.object(index, "delete_current_output_objects", return_value=0),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            index.handler(make_event("doc.pdf"), None)

        mock_sqs.send_message.assert_called_once()

    def test_an_unexpected_detail_type_is_reported_and_ignored(self):
        """Raising would retry forever against an event we will never
        understand."""
        import index

        with (
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
        ):
            response = index.handler(
                {"detail-type": "Object Deleted", "detail": {}}, None
            )

        assert response["skipped"] == "unexpected_detail_type"
        mock_sqs.send_message.assert_not_called()
        mock_doc_service.create_document.assert_not_called()


@pytest.mark.unit
class TestAlertOnBlockIsHonoured:
    """`malware_scanning.alert_on_block` is a declared config setting, so it has
    to be consulted. A setting the Visual Editor offers and the code ignores is
    worse than no setting: it reads as control nobody has."""

    def _run(self, alert_on_block, result_status="THREATS_FOUND"):
        import index

        doc = _mock_document()
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs"),
            patch.object(index, "sns") as mock_sns,
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "ALERTS_TOPIC_ARN", "arn:aws:sns:us-east-1:1:alerts"),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={
                    "allow_unscannable": result_status == "UNSUPPORTED",
                    "alert_on_block": alert_on_block,
                },
            ),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.return_value = doc
            index.handler(
                make_scan_result_event(
                    result_status=result_status,
                    threats=[{"name": "EICAR-Test-File (not a virus)"}],
                ),
                None,
            )
        return mock_sns, mock_cw

    def test_a_detection_alerts_when_enabled(self):
        mock_sns, _ = self._run(alert_on_block=True)
        mock_sns.publish.assert_called_once()

    def test_a_detection_does_not_alert_when_disabled(self):
        mock_sns, _ = self._run(alert_on_block=False)
        mock_sns.publish.assert_not_called()

    def test_the_metric_is_emitted_either_way(self):
        """Turning alerts off must not turn off the record. The metric is what
        the CloudWatch alarm and the dashboard widget read, and the document's own
        status is unaffected — silencing a notification is not the same as
        deciding nothing happened."""
        _, mock_cw = self._run(alert_on_block=False)
        assert "MalwareScanThreatsFound" in str(mock_cw.put_metric_data.call_args_list)

    def test_an_admitted_unscannable_document_respects_it_too(self):
        mock_sns, _ = self._run(alert_on_block=False, result_status="UNSUPPORTED")
        mock_sns.publish.assert_not_called()


@pytest.mark.unit
class TestThePolicyDefaults:
    """What the gate does when the configuration says nothing, or cannot be read."""

    def test_alerting_defaults_on(self):
        """The safe failure for a notification is an extra message, not a
        missing one — the opposite direction from the admission question."""
        import index

        with patch.dict(
            sys.modules,
            {"idp_common.config": MagicMock(get_config=lambda **kw: {})},
        ):
            assert index.malware_policy_for()["alert_on_block"] is True

    def test_an_unreadable_config_still_alerts(self):
        import index

        def boom(**kwargs):
            raise RuntimeError("DynamoDB unavailable")

        with patch.dict(sys.modules, {"idp_common.config": MagicMock(get_config=boom)}):
            policy = index.malware_policy_for()

        assert policy["alert_on_block"] is True
        assert policy["allow_unscannable"] is False

    def test_only_an_explicit_false_turns_alerting_off(self):
        """The schema default is true, so an absent key must not read as off."""
        import index

        for value, expected in (
            (False, False),
            (True, True),
            # Anything that is not the boolean False leaves alerting on, so a
            # string "false" written by hand does not silently disable it.
            ("false", True),
            (None, True),
        ):
            with patch.dict(
                sys.modules,
                {
                    "idp_common.config": MagicMock(
                        get_config=lambda **kw: {
                            "malware_scanning": {"alert_on_block": value}
                        }
                    )
                },
            ):
                assert index.malware_policy_for()["alert_on_block"] is expected


@pytest.mark.unit
class TestSameKeyReuploadRace:
    """A clean verdict for one upload must not admit a different one.

    The hazard, in order: `report.pdf` v1 is uploaded and the row goes
    MALWARE_SCANNING; `report.pdf` v2 (infected) is uploaded before v1's scan
    finishes, resetting the row to MALWARE_SCANNING; v1's CLEAN verdict arrives.
    On a status-only condition that verdict satisfies the gate, the pipeline reads
    the bucket's *current* version — v2, unscanned — and v2's own THREATS_FOUND
    verdict arrives later to find the row already admitted and is discarded as a
    duplicate.

    Same-key re-upload is not hypothetical here: it is the scenario issue #719
    exists for, so the code already assumes people do it. The window is however
    long the scan takes.

    ⚠️ **What these tests do and do not prove.** The cases below simulate
    DynamoDB's refusal (`ConditionalCheckFailed`) rather than causing it, so they
    pin what the handler *does* with a refused write — discard the verdict, meter
    it as superseded, admit nothing. They do **not** prove that DynamoDB would
    refuse it; removing the version clause from the condition leaves them green.
    What pins the clause itself is
    `TestVerdictHandling::test_the_condition_also_pins_the_object_version`, and
    what proves the two work together against the real service is the integration
    test `test_a_reupload_mid_scan_is_not_admitted_by_the_earlier_verdict`.
    All three are needed; none is redundant.
    """

    def test_the_upload_records_which_version_it_is_waiting_on(self):
        import index

        doc = _mock_document()
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "sqs"),
            patch.object(index, "document_service"),
            patch.object(index, "s3"),
            patch.object(index, "delete_current_output_objects", return_value=0),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            event = make_event("report.pdf")
            event["detail"]["object"]["version-id"] = "v1"
            index.handler(event, None)

        assert doc.malware_scan_version_id == "v:v1"

    def test_nothing_is_recorded_when_scanning_is_disabled(self):
        """No gate, no discriminator — the field stays off the item so a DISABLED
        deployment writes what it always wrote."""
        import index

        doc = _mock_document()
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", False),
            patch.object(index, "sqs"),
            patch.object(index, "document_service"),
            patch.object(index, "s3"),
            patch.object(index, "delete_current_output_objects", return_value=0),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            event = make_event("report.pdf")
            event["detail"]["object"]["version-id"] = "v1"
            index.handler(event, None)

        assert doc.malware_scan_version_id is None

    def _verdict_against_stored_version(self, verdict_version, stored_version):
        """A verdict for `verdict_version` against a row waiting on `stored_version`."""
        import index

        def fresh():
            d = _mock_document()
            d.status = Status.MALWARE_SCANNING
            d.malware_scan_version_id = stored_version
            return d

        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "sns") as mock_sns,
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3") as mock_s3,
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index, "job_service", MagicMock()),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            # The bucket holds the version the row is waiting on, which is what
            # makes the verdict superseded rather than early. The opposite case
            # is TestReusedKeyVerdictOrdering.
            mock_s3.head_object.return_value = {
                "VersionId": stored_version.split(":", 1)[1]
            }
            # A new object per call: the handler mutates the document it loaded,
            # and DynamoDB would not hand back that mutation on a re-read.
            mock_doc_service.get_document.side_effect = lambda *_a, **_k: fresh()
            # DynamoDB refuses the write: this is what the real condition does
            # when the stored version is not the verdict's.
            mock_doc_service.update_document_status.side_effect = (
                ConditionalCheckFailed()
            )
            event = make_scan_result_event(key="report.pdf")
            event["detail"]["s3ObjectDetails"]["versionId"] = verdict_version
            response = index.handler(event, None)
        return response, mock_sqs, mock_sns, mock_cw

    def test_a_superseded_clean_verdict_does_not_admit_the_newer_upload(self):
        """The defect this class exists for. v1 came back clean; the bucket now
        holds v2, which nothing has scanned."""
        response, mock_sqs, _, mock_cw = self._verdict_against_stored_version(
            verdict_version="v1", stored_version="v:v2"
        )

        assert response["superseded"] is True
        mock_sqs.send_message.assert_not_called()
        assert "MalwareScanVerdictSuperseded" in str(
            mock_cw.put_metric_data.call_args_list
        )

    def test_a_superseded_verdict_is_not_reported_as_a_duplicate(self):
        """They are different events and call for different responses: a
        duplicate has already been acted on, a superseded one never will be. One
        metric for both would make the race invisible."""
        _, _, _, mock_cw = self._verdict_against_stored_version(
            verdict_version="v1", stored_version="v:v2"
        )

        assert "MalwareScanVerdictDuplicate" not in str(
            mock_cw.put_metric_data.call_args_list
        )

    def test_a_superseded_refusal_does_not_quarantine_the_newer_upload_either(self):
        """The mirror case, and the reason this is not just a safety property: a
        THREATS_FOUND verdict for a version since replaced by a clean file must
        not quarantine the clean one."""
        import index

        def fresh():
            d = _mock_document()
            d.status = Status.MALWARE_SCANNING
            d.malware_scan_version_id = "v:v2"
            return d

        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs"),
            patch.object(index, "sns") as mock_sns,
            patch.object(index, "cloudwatch"),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3") as mock_s3,
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index, "job_service", MagicMock()),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            # The bucket holds v2, the clean replacement.
            mock_s3.head_object.return_value = {"VersionId": "v2"}
            mock_doc_service.get_document.side_effect = lambda *_a, **_k: fresh()
            mock_doc_service.update_document_status.side_effect = (
                ConditionalCheckFailed()
            )
            event = make_scan_result_event(
                key="report.pdf",
                result_status="THREATS_FOUND",
                threats=[{"name": "EICAR-Test-File (not a virus)"}],
            )
            event["detail"]["s3ObjectDetails"]["versionId"] = "v1"
            response = index.handler(event, None)

        assert response["superseded"] is True
        # No alert either: nothing has been decided about this document yet.
        mock_sns.publish.assert_not_called()

    def test_a_matching_verdict_is_still_applied(self):
        """The guard must not refuse the ordinary case. Here the row is waiting on
        exactly the version the verdict describes, so the real DynamoDB condition
        would hold — modelled by the write succeeding."""
        import index

        doc = _mock_document()
        doc.status = Status.MALWARE_SCANNING
        doc.malware_scan_version_id = "v:v1"

        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "sns"),
            patch.object(index, "cloudwatch"),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.return_value = doc
            event = make_scan_result_event(key="report.pdf")
            event["detail"]["s3ObjectDetails"]["versionId"] = "v1"
            response = index.handler(event, None)

        assert response["queued"] is True
        mock_sqs.send_message.assert_called_once()

    def test_a_duplicate_is_still_reported_as_a_duplicate(self):
        """The row has LEFT MALWARE_SCANNING, so the version clause is not what
        failed — this must not be misread as a supersession."""
        import index

        def fresh():
            d = _mock_document()
            d.status = Status.QUEUED
            d.malware_scan_version_id = "v:v1"
            return d

        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs"),
            patch.object(index, "sns"),
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.side_effect = lambda *_a, **_k: fresh()
            mock_doc_service.update_document_status.side_effect = (
                ConditionalCheckFailed()
            )
            event = make_scan_result_event(key="report.pdf")
            event["detail"]["s3ObjectDetails"]["versionId"] = "v1"
            response = index.handler(event, None)

        assert response["duplicate"] is True
        assert "MalwareScanVerdictDuplicate" in str(
            mock_cw.put_metric_data.call_args_list
        )

    def test_a_refusing_verdict_on_a_row_that_left_the_gate_is_applied_not_dropped(
        self,
    ):
        """The defect this closes, and it was reachable by two UI clicks.

        Reprocess during the scan window built a fresh QUEUED document and started
        the workflow, so the file was already in OCR and Bedrock. The verdict then
        found the row no longer MALWARE_SCANNING, its compare-and-set failed, and
        the classifier had only three cases — before-ingest, superseded,
        duplicate — so a THREATS_FOUND landed in the duplicate branch: logged at
        INFO, counted as at-least-once redelivery, and discarded. The document
        never became QUARANTINED and `alert_on_block` never fired.

        Reprocess now refuses that status, but this branch is the backstop: the
        refusal must not be the only thing between a detection and a silent drop.
        """
        import index

        def fresh():
            d = _mock_document()
            d.status = Status.OCR  # mid-pipeline: it left the gate unscanned
            d.malware_scan_version_id = "v:v1"
            return d

        applied = []
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs"),
            patch.object(index, "sns"),
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.side_effect = lambda *_a, **_k: fresh()

            calls = {"n": 0}

            def update(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise ConditionalCheckFailed()
                applied.append((args, kwargs))

            mock_doc_service.update_document_status.side_effect = update
            event = make_scan_result_event(
                key="report.pdf",
                result_status="THREATS_FOUND",
                threats=[{"name": "EICAR-Test-File (not a virus)"}],
            )
            event["detail"]["s3ObjectDetails"]["versionId"] = "v1"
            response = index.handler(event, None)

        assert response.get("applied_late") is True, response
        assert not response.get("duplicate")
        # The refusal reached the row.
        assert applied, "the refusal was not written"
        assert applied[0][0][1] == Status.QUARANTINED
        # Its own metric, NOT the duplicate one: counting them together is what
        # made the original defect invisible.
        emitted = str(mock_cw.put_metric_data.call_args_list)
        assert "MalwareScanVerdictUnappliedRefusal" in emitted
        assert "MalwareScanVerdictDuplicate" not in emitted

    def test_the_verdict_attributes_go_with_the_late_refusal(self):
        """A QUARANTINED row with no threat name is not actionable, and this path
        writes unconditionally so it cannot reuse the main path's attributes."""
        import index

        def fresh():
            d = _mock_document()
            d.status = Status.OCR
            d.malware_scan_version_id = "v:v1"
            return d

        applied = []
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs"),
            patch.object(index, "sns"),
            patch.object(index, "cloudwatch"),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.side_effect = lambda *_a, **_k: fresh()
            calls = {"n": 0}

            def update(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise ConditionalCheckFailed()
                applied.append(kwargs)

            mock_doc_service.update_document_status.side_effect = update
            event = make_scan_result_event(
                key="report.pdf",
                result_status="THREATS_FOUND",
                threats=[{"name": "EICAR-Test-File (not a virus)"}],
            )
            event["detail"]["s3ObjectDetails"]["versionId"] = "v1"
            index.handler(event, None)

        attrs = applied[0]["extra_attributes"]
        assert attrs["MalwareScanResult"] == "THREATS_FOUND"
        assert attrs["MalwareScanThreat"] == "EICAR-Test-File (not a virus)"
        # No condition values on an unconditional write.
        assert not [k for k in attrs if k.startswith(":")]

    def test_an_already_refused_row_is_still_a_duplicate(self):
        """The redelivery case the new branch must not swallow: the row already
        carries this refusal, so re-applying it and re-alerting would turn every
        at-least-once redelivery into a second alert."""
        import index

        def fresh():
            d = _mock_document()
            d.status = Status.QUARANTINED
            d.malware_scan_version_id = "v:v1"
            return d

        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs"),
            patch.object(index, "sns"),
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.side_effect = lambda *_a, **_k: fresh()
            mock_doc_service.update_document_status.side_effect = (
                ConditionalCheckFailed()
            )
            event = make_scan_result_event(
                key="report.pdf",
                result_status="THREATS_FOUND",
                threats=[{"name": "EICAR-Test-File (not a virus)"}],
            )
            event["detail"]["s3ObjectDetails"]["versionId"] = "v1"
            response = index.handler(event, None)

        assert response["duplicate"] is True
        emitted = str(mock_cw.put_metric_data.call_args_list)
        assert "MalwareScanVerdictDuplicate" in emitted
        assert "MalwareScanVerdictUnappliedRefusal" not in emitted


@pytest.mark.unit
class TestTheVersionDiscriminator:
    """`object_version_of` has to read two different event vocabularies and give
    the same answer for the same object, or every document stalls."""

    def test_it_reads_the_s3_event_spelling(self):
        import index

        assert index.object_version_of({"key": "a.pdf", "version-id": "v1"}) == "v:v1"

    def test_it_reads_the_guardduty_spelling(self):
        import index

        assert (
            index.object_version_of({"objectKey": "a.pdf", "versionId": "v1"}) == "v:v1"
        )

    def test_the_two_spellings_agree_for_one_object(self):
        """This is the property the whole guard rests on: the upload and the
        verdict must derive the same string, or a matching verdict looks
        superseded and the document waits forever."""
        import index

        s3_side = {"key": "a.pdf", "version-id": "abc123", "etag": "e1"}
        gd_side = {"objectKey": "a.pdf", "versionId": "abc123", "eTag": "e1"}
        assert index.object_version_of(s3_side) == index.object_version_of(gd_side)

    @pytest.mark.parametrize(
        "s3_side,gd_side",
        [
            # No version id on either side — both fall back to the ETag, which is
            # the only field guaranteed present.
            ({"etag": "e1"}, {"eTag": "e1"}),
        ],
    )
    def test_the_etag_fallback_is_symmetric(self, s3_side, gd_side):
        import index

        assert (
            index.object_version_of(s3_side)
            == index.object_version_of(gd_side)
            == "e:e1"
        )

    def test_a_version_id_is_preferred_over_the_etag(self):
        """An ETag is content-addressed, so re-uploading identical bytes yields the
        same ETag and a stale verdict would match. The version id does not."""
        import index

        assert index.object_version_of({"version-id": "v2", "etag": "e1"}) == "v:v2"

    def test_the_value_carries_its_kind(self):
        """A version id and an ETag must not be comparable as bare strings.

        The two sides are independent producers. If one supplies a version id and
        the other only an ETag, both values are non-empty and unequal — which
        without the kind prefix is indistinguishable from a same-key re-upload, so
        the verdict is discarded as superseded. That would happen for EVERY
        document in the deployment, not as a race, with `MalwareScanVerdictSuperseded`
        blaming users for replacing files.
        """
        import index

        assert index.object_version_of({"version-id": "x"}).startswith("v:")
        assert index.object_version_of({"etag": "x"}).startswith("e:")
        assert index.object_version_of({"version-id": "x"}) != index.object_version_of(
            {"etag": "x"}
        )

    def test_etag_quoting_does_not_change_the_value(self):
        """S3 wraps an ETag in literal quotes on some surfaces and not others, and
        that difference alone would read as a different object."""
        import index

        assert index.object_version_of({"etag": '"abc"'}) == index.object_version_of(
            {"eTag": "abc"}
        )

    def test_a_kind_mismatch_is_not_comparable(self):
        """The predicate the caller keys on. A mismatch must route to the same
        fallback as a missing value — drop the version clause — rather than to the
        superseded branch."""
        import index

        assert not index.version_kinds_are_comparable("v:abc", "e:abc")
        assert index.version_kinds_are_comparable("v:abc", "v:def")
        assert index.version_kinds_are_comparable("e:abc", "e:abc")

    def test_an_absent_side_is_not_comparable_either(self):
        """Both-empty must not pin the condition on empty-equals-empty: the
        service only writes the attribute under a truthiness guard, so the stored
        value is absent and such a condition can never hold."""
        import index

        assert not index.version_kinds_are_comparable("", "v:abc")
        assert not index.version_kinds_are_comparable("v:abc", "")
        assert not index.version_kinds_are_comparable("", "")

    def test_an_object_with_neither_yields_the_empty_string(self):
        """Not an invented sentinel: a value shared by every such object would let
        any verdict match any document. Empty compares unequal to a recorded
        version, so the document waits and the alarm reports it."""
        import index

        assert index.object_version_of({}) == ""


@pytest.mark.unit
class TestTheStallSignal:
    """`MalwareScanHeld` and `MalwareScanVerdictApplied` are what the
    no-verdict-stall alarm compares, and they are the only signal for the one
    failure every other metric is blind to: GuardDuty never answering at all. If
    either series is wrong the alarm is wrong in a way nothing else reports.

    Asserted behaviourally, per path, rather than by checking the names appear in
    the source: a presence check cannot see ONE branch losing the emit, and the
    refusal branch losing it would make the alarm fire on a refusal-heavy stack.
    """

    def test_holding_also_publishes_a_zero_for_the_applied_series(self):
        """What makes the no-verdicts alarm able to fire at all.

        That alarm is metric math over held-vs-applied, and ``FILL`` fills gaps
        BETWEEN datapoints — it cannot fill a series with no datapoints. The state
        the alarm exists for is GuardDuty never answering, which is precisely when
        ``MalwareScanVerdictApplied`` is never published; the expression would then
        evaluate over an empty series and the alarm would sit at OK with
        ``TreatMissingData: notBreaching``. Publishing 0 on every hold makes the
        series exist as soon as there is anything to be held up.
        """
        import index

        doc = _mock_document()
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "sqs"),
            patch.object(index, "document_service"),
            patch.object(index, "s3"),
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "delete_current_output_objects", return_value=0),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            index.handler(make_event("doc.pdf"), None)

            published = {}
            for call in mock_cw.put_metric_data.call_args_list:
                for datum in call.kwargs.get("MetricData", []):
                    published[datum["MetricName"]] = datum["Value"]

        assert published.get(index.METRIC_SCAN_HELD) == 1
        # Present AND zero: a 1 here would make the alarm think a verdict landed.
        assert index.METRIC_SCAN_VERDICT_APPLIED in published, published
        assert published[index.METRIC_SCAN_VERDICT_APPLIED] == 0

    def test_holding_a_document_is_counted(self):
        import index

        doc = _mock_document()
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "sqs"),
            patch.object(index, "document_service"),
            patch.object(index, "s3"),
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "delete_current_output_objects", return_value=0),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            index.handler(make_event("doc.pdf"), None)

        assert "MalwareScanHeld" in str(mock_cw.put_metric_data.call_args_list)

    def test_nothing_is_counted_as_held_when_the_gate_is_off(self):
        """Otherwise a DISABLED stack would publish a held series with no applied
        series to balance it, and the alarm would fire on a stack that has no
        gate at all."""
        import index

        doc = _mock_document()
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", False),
            patch.object(index, "sqs"),
            patch.object(index, "document_service"),
            patch.object(index, "s3"),
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "delete_current_output_objects", return_value=0),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            index.handler(make_event("doc.pdf"), None)

        assert "MalwareScanHeld" not in str(mock_cw.put_metric_data.call_args_list)

    def _applied_metrics(self, result_status, allow_unscannable=False):
        import index

        doc = _mock_document()
        doc.status = Status.MALWARE_SCANNING
        doc.malware_scan_version_id = "v:vid"
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs"),
            patch.object(index, "sns"),
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={
                    "allow_unscannable": allow_unscannable,
                    "alert_on_block": True,
                },
            ),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.return_value = doc
            index.handler(
                make_scan_result_event(
                    result_status=result_status,
                    scan_status="COMPLETED"
                    if result_status in ("NO_THREATS_FOUND", "THREATS_FOUND")
                    else "SKIPPED",
                    threats=[{"name": "EICAR"}],
                ),
                None,
            )
        return str(mock_cw.put_metric_data.call_args_list)

    @pytest.mark.parametrize(
        "result_status,allow",
        [
            ("NO_THREATS_FOUND", False),  # admitted clean
            ("THREATS_FOUND", False),  # refused: threat
            ("UNSUPPORTED", False),  # refused: unscannable
            ("UNSUPPORTED", True),  # admitted unscanned
        ],
    )
    def test_every_applied_verdict_is_counted(self, result_status, allow):
        """All four outcomes, because the alarm compares held against applied: a
        path that decides a document without counting it leaves the alarm
        believing nothing was decided."""
        assert "MalwareScanVerdictApplied" in self._applied_metrics(
            result_status, allow
        )

    def test_an_unapplied_verdict_is_not_counted_as_applied(self):
        """The whole comparison rests on this: a superseded verdict decided
        nothing, so counting it would mask the stall it is a symptom of."""
        import index

        def fresh():
            d = _mock_document()
            d.status = Status.MALWARE_SCANNING
            d.malware_scan_version_id = "v:v2"
            return d

        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs"),
            patch.object(index, "sns"),
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3") as mock_s3,
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index, "job_service", MagicMock()),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            # The bucket holds v2, so the v1 verdict is superseded, not early.
            mock_s3.head_object.return_value = {"VersionId": "v2"}
            mock_doc_service.get_document.side_effect = lambda *_a, **_k: fresh()
            mock_doc_service.update_document_status.side_effect = (
                ConditionalCheckFailed()
            )
            event = make_scan_result_event()
            event["detail"]["s3ObjectDetails"]["versionId"] = "v1"
            index.handler(event, None)

        emitted = str(mock_cw.put_metric_data.call_args_list)
        assert "MalwareScanVerdictSuperseded" in emitted
        assert "MalwareScanVerdictApplied" not in emitted


@pytest.mark.unit
class TestTheEnqueuedDocumentMatchesTheUngatedPath:
    """The gate must not change the document the pipeline receives.

    ⚠️ **Building it from the tracking row alone looks tidier and does not work.**
    The row persists the key, the status, the timestamps, the submission source
    and the test-set id, and **not** the buckets, the config version or the
    forced class. A row-built document therefore reaches OCR with
    `input_bucket=None`, which reads `s3://None/<key>` and fails the document;
    a pinned config version is silently replaced by the active one, which is
    worse because nothing fails.

    ⚠️ **Unit tests do not catch that on their own.** `get_document` is doubled by
    a fully populated `_mock_document()`, so a row-built document looks complete
    in every test while being incomplete in production. A double richer than the
    thing it doubles is the blind spot, which is why the row double here is
    shaped like what `_dynamodb_item_to_document` really returns, buckets unset.

    Both halves are asserted here, because neither source is sufficient: what the
    S3 object knows (buckets, metadata) and what only the row knows (when the
    upload happened, and under which trace).
    """

    def _run(self):
        import index

        # Shaped like the upload path's own document: what
        # `Document.from_s3_event` returns, buckets included.
        from_event = _mock_document()
        from_event.input_bucket = "test-input-bucket"
        from_event.output_bucket = "test-output-bucket"
        from_event.config_version = "pinned-v7"
        from_event.config_revision = 3
        # from_s3_event reads the VERDICT event, so its time is the verdict's.
        from_event.initial_event_time = "2026-10-11T00:00:00Z"
        from_event.queued_time = None
        from_event.trace_id = None

        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "sns"),
            patch.object(index, "cloudwatch"),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.Document, "from_s3_event", return_value=from_event),
            patch.object(index, "resolve_configuration", return_value=None),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.return_value = _row_double()
            index.handler(make_scan_result_event(), None)
        return from_event, mock_sqs

    def test_the_enqueued_document_knows_which_bucket_to_read(self):
        """The defect, stated as a test. `input_bucket=None` is not a degraded
        document — OCR reads `s3://None/<key>` and the document fails."""
        doc, mock_sqs = self._run()

        mock_sqs.send_message.assert_called_once()
        assert doc.input_bucket == "test-input-bucket"
        assert doc.output_bucket == "test-output-bucket"

    def test_a_pinned_configuration_version_survives_the_gate(self):
        """The second half of the same defect, and the quieter one: the row does
        not persist ConfigVersion, so a document uploaded with a pinned profile
        would silently process under the ACTIVE one — no failure, just the wrong
        configuration."""
        doc, _ = self._run()

        assert doc.config_version == "pinned-v7"
        assert doc.config_revision == 3

    def test_the_upload_time_is_not_overwritten_by_the_verdict_time(self):
        """What only the row knows. `initial_event_time` is the document list's
        "Submitted" column and the basis of every duration computed from it, so
        taking it from the verdict event reads minutes late."""
        doc, _ = self._run()

        assert doc.initial_event_time == "2026-10-11T09:00:00Z"
        assert doc.queued_time == "2026-10-11T09:00:01Z"

    def test_the_uploads_xray_trace_is_carried_through(self):
        doc, _ = self._run()

        assert doc.trace_id == "1-upload-trace"

    def test_the_verdict_is_on_the_document_handed_to_the_pipeline(self):
        doc, _ = self._run()

        assert doc.malware_scan_result == "NO_THREATS_FOUND"
        assert doc.status == Status.QUEUED


@pytest.mark.unit
class TestTheEmptyDiscriminatorPath:
    """A silent stall for an unlikely but real failure shape.

    The condition pins the stored version against the verdict's. If either side
    is empty — a versioning-disabled bucket plus a missing ETag — pinning
    empty-equals-empty is unsatisfiable: the service only writes
    ``MalwareScanVersionId`` under a truthiness guard, so the stored value is
    absent, the compare-and-set never holds, and the handler would take the
    "stored equals verdict" duplicate path and silently drop the verdict. The
    document would then sit at MALWARE_SCANNING until the no-verdicts alarm
    fired an hour later — a success-looking failure, which is the worst shape.
    """

    def _run(self, verdict_version, stored_version):
        import index

        def fresh():
            d = _mock_document()
            d.status = Status.MALWARE_SCANNING
            d.malware_scan_version_id = stored_version
            return d

        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "sns"),
            patch.object(index, "cloudwatch"),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(
                index.Document, "from_s3_event", return_value=_mock_document()
            ),
            patch.object(index, "resolve_configuration", return_value=None),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.side_effect = lambda *_a, **_k: fresh()
            event = make_scan_result_event()
            event["detail"]["s3ObjectDetails"]["versionId"] = verdict_version
            event["detail"]["s3ObjectDetails"]["eTag"] = ""
            index.handler(event, None)
            return mock_doc_service, mock_sqs

    def test_both_discriminators_present_pins_the_version(self):
        """The normal case — the condition includes the version clause."""
        mock_doc_service, _ = self._run(verdict_version="v1", stored_version="v:v1")

        condition = mock_doc_service.update_document_status.call_args.kwargs[
            "condition_expression"
        ]
        assert "#MalwareScanVersionId = :verdict_version" in condition

    def test_both_empty_drops_the_version_clause(self):
        """The failure shape the fix was for. Both sides empty would compare
        equal and quietly admit the document on an unsatisfiable condition — the
        handler now drops the clause instead."""
        mock_doc_service, mock_sqs = self._run(verdict_version="", stored_version="")

        condition = mock_doc_service.update_document_status.call_args.kwargs[
            "condition_expression"
        ]
        assert "#MalwareScanVersionId" not in condition
        # The at-least-once guard on status survives, and the document is
        # admitted on it (write succeeds in this unit test).
        mock_sqs.send_message.assert_called_once()

    def test_one_side_empty_is_logged_but_admitted(self, caplog):
        """An event carrying neither a version id nor an ETag on one side. The
        condition keeps its status clause; the mismatch is logged so a sustained
        rate is attributable rather than looking like normal operation."""
        with caplog.at_level("WARNING"):
            mock_doc_service, _ = self._run(verdict_version="v1", stored_version="")

        condition = mock_doc_service.update_document_status.call_args.kwargs[
            "condition_expression"
        ]
        assert "#MalwareScanVersionId" not in condition
        assert "version mismatch" in caplog.text


@pytest.mark.unit
class TestTheNullVersionIdFallback:
    """A suspended-versioning bucket reports ``version-id="null"`` for every
    object. That string is truthy, so a plain ``or`` chain would short-circuit
    on it and the ETag — which actually discriminates — would never be read.
    """

    def test_null_falls_through_to_the_etag(self):
        import index

        assert index.object_version_of({"version-id": "null", "etag": "e1"}) == "e:e1"

    def test_null_on_the_guardduty_side_too(self):
        import index

        assert index.object_version_of({"versionId": "null", "eTag": "e1"}) == "e:e1"

    def test_two_distinct_objects_do_not_collide_as_null(self):
        """The property this is about. Without the fallback, both would yield
        ``'null'`` and look identical."""
        import index

        a = index.object_version_of({"versionId": "null", "eTag": "abc"})
        b = index.object_version_of({"versionId": "null", "eTag": "def"})
        assert a != b


@pytest.mark.unit
def index_status():
    import index

    return index.Status


def _issue_document(key="k"):
    """A document double whose issue list is a real list, so what the handler
    appends to it is what the test reads back."""
    document = MagicMock()
    document.id = key
    document.input_key = key
    document.config_version = None
    document.config_revision = None
    document.submission_source = None
    document.processing_issues = []
    document.to_json.return_value = "{}"
    return document


class TestPrefixMappingLookupFailureIsRecordedOnTheDocument:
    """#597, item 2: the fall-back stays, and the document says it happened."""

    @staticmethod
    def _run(document, list_error=None, config_table=True):
        import index

        env = {} if config_table else {"CONFIG_TABLE": ""}
        with (
            patch.dict(os.environ, env),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "delete_current_output_objects"),
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "PrefixMappingStore") as mock_store,
            patch.object(index, "ConfigurationManager"),
            patch.object(index.Document, "from_s3_event", return_value=document),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            if list_error is not None:
                mock_store.return_value.list.side_effect = list_error
            else:
                mock_store.return_value.list.return_value = []
            index.handler(make_event(document.input_key), None)
        metrics = [
            datum["MetricName"]
            for call in mock_cw.put_metric_data.call_args_list
            for datum in call.kwargs.get("MetricData", [])
        ]
        return metrics, mock_sqs, mock_doc_service

    def test_a_failed_read_flags_the_document_and_still_processes_it(self):
        document = _issue_document()
        metrics, mock_sqs, mock_doc_service = self._run(
            document, list_error=RuntimeError("throttled")
        )
        assert "PrefixMappingLookupFailed" in metrics
        assert mock_sqs.send_message.called is True
        [issue] = document.processing_issues
        assert isinstance(issue, ProcessingIssue)
        assert (issue.stage, issue.severity, issue.code) == (
            "ingest",
            "warning",
            "config_prefix_mapping_lookup_failed",
        )
        assert issue.root_cause == "RuntimeError"
        assert "no mapping was applied" in issue.message
        # Recorded BEFORE the row is created, so the row carries it.
        created = mock_doc_service.create_document.call_args.args[0]
        assert created.processing_issues == [issue]

    def test_an_aws_error_is_recorded_by_code_and_never_by_message(self):
        """The issue is shown to anyone who can see the document; an AWS error
        message can carry a role ARN, and with it an account id."""
        document = _issue_document()
        aws_message = "arn:aws:sts::123456789012:assumed-role/x/y is not authorized"
        error = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": aws_message}},
            "GetItem",
        )
        self._run(document, list_error=error)
        [issue] = document.processing_issues
        assert issue.root_cause == "ClientError: AccessDeniedException"
        assert "123456789012" not in issue.root_cause + issue.message

    def test_an_unset_config_table_is_flagged_too(self):
        document = _issue_document()
        metrics, mock_sqs, _ = self._run(document, config_table=False)
        assert "PrefixMappingLookupFailed" in metrics
        assert mock_sqs.send_message.called is True
        [issue] = document.processing_issues
        assert issue.code == "config_prefix_mapping_lookup_failed"

    def test_an_internal_producers_document_is_not_flagged(self):
        """Mappings never apply to it, so the issue's advice would be false."""
        document = _issue_document()
        document.submission_source = "test-studio"
        metrics, mock_sqs, _ = self._run(document, list_error=RuntimeError("x"))
        assert "PrefixMappingLookupFailed" in metrics
        assert mock_sqs.send_message.called is True
        assert document.processing_issues == []

    def test_the_resolver_is_given_a_real_profile_existence_check(self):
        """#597, item 3 at ingest: the refusal depends on `profile_exists`, so the
        seam handed to the resolver must answer from the profile head item -- a
        present head reads as existing and an absent one as missing."""
        import index

        document = _issue_document("acme/x.pdf")
        table = MagicMock()
        table.get_item.side_effect = lambda **kw: (
            {"Item": {"Configuration": kw["Key"]["Configuration"]}}
            if kw["Key"]["Configuration"] == "Config#present"
            else {}
        )
        with (
            patch.object(index, "_config_table", return_value=table),
            patch.object(index, "PrefixMappingStore") as mock_store,
            patch.object(index, "ConfigurationManager"),
            patch.object(
                index, "resolve_config_assignment", return_value=FakeAssignment()
            ) as mock_resolve,
        ):
            mock_store.return_value.list.return_value = []
            index.resolve_configuration(document, "acme/x.pdf")
        exists = mock_resolve.call_args.kwargs["profile_exists"]
        assert callable(exists)
        assert exists("present") is True
        assert exists("absent") is False

    @pytest.mark.parametrize("attributes", [{}, {"document_type": "bordereau"}])
    def test_attribute_mappings_are_read_only_for_a_document_with_attributes(
        self, attributes
    ):
        """#1851: a document without attributes costs the reads it always did."""
        import index

        document = _issue_document("acme/x.pdf")
        document.attributes = attributes
        with (
            patch.object(index, "_config_table", return_value=MagicMock()),
            patch.object(index, "PrefixMappingStore") as mock_store,
            patch.object(index, "AttributeMappingStore") as mock_attr_store,
            patch.object(index, "ConfigurationManager"),
            patch.object(
                index, "resolve_config_assignment", return_value=FakeAssignment()
            ) as mock_resolve,
        ):
            mock_store.return_value.list.return_value = []
            mock_attr_store.return_value.list.return_value = ["a mapping"]
            index.resolve_configuration(document, "acme/x.pdf")
        kwargs = mock_resolve.call_args.kwargs
        assert kwargs["attributes"] == attributes
        if attributes:
            assert kwargs["attribute_mappings"] == ["a mapping"]
        else:
            mock_attr_store.assert_not_called()
            assert kwargs["attribute_mappings"] == []

    def test_a_successful_read_records_nothing(self):
        document = _issue_document()
        metrics, _, _ = self._run(document)
        assert "PrefixMappingLookupFailed" not in metrics
        assert document.processing_issues == []


class TestAMappingRefusalAtTheVerdict:
    """A refusal discovered when the malware verdict re-resolves (the mapping or
    its profile changed during the scan) must not be admitted unpinned: that would
    process the document under the active profile, the fall-through #597 removed.
    A quarantine is not overwritten with it."""

    @staticmethod
    def _run(assignment, threats=False):
        import index

        doc = _mock_document("acme/x.pdf")
        doc.submission_source = None
        doc.config_assignment_error = None
        doc.processing_issues = []
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "sns"),
            patch.object(index, "cloudwatch"),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index, "resolve_configuration", return_value=assignment),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.return_value = _row_double()
            event = (
                make_scan_result_event(
                    key="acme/x.pdf",
                    result_status="THREATS_FOUND",
                    threats=[{"name": "EICAR"}],
                )
                if threats
                else make_scan_result_event(key="acme/x.pdf")
            )
            index.handler(event, None)
        return doc, mock_sqs, mock_doc_service

    def test_a_clean_verdict_for_a_now_unresolvable_mapping_is_refused(self):
        doc, mock_sqs, mock_doc_service = self._run(
            FakeAssignment(
                profile=None,
                rejected=True,
                unresolvable=True,
                source="rejected",
                reason="Refused: that profile does not exist.",
            )
        )
        assert doc.status == Status.FAILED
        mock_sqs.send_message.assert_not_called()
        extra = mock_doc_service.update_document_status.call_args.kwargs[
            "extra_attributes"
        ]
        assert extra["ConfigAssignmentError"] == "Refused: that profile does not exist."
        assert extra["ConfigSource"] == "rejected"

    def test_a_quarantine_is_not_overwritten_by_a_routing_refusal(self):
        doc, mock_sqs, mock_doc_service = self._run(
            FakeAssignment(profile=None, rejected=True, unresolvable=True),
            threats=True,
        )
        assert doc.status == Status.QUARANTINED
        mock_sqs.send_message.assert_not_called()
        extra = mock_doc_service.update_document_status.call_args.kwargs[
            "extra_attributes"
        ]
        assert "ConfigAssignmentError" not in extra

    def test_an_admitted_document_replaces_the_rows_ingest_issues(self):
        """The row's issues describe the resolution it is admitted under."""
        doc, mock_sqs, mock_doc_service = self._run(FakeAssignment(profile="lending"))
        assert doc.status == Status.QUEUED
        extra = mock_doc_service.update_document_status.call_args.kwargs[
            "extra_attributes"
        ]
        assert extra["ProcessingIssues"] == []
        assert extra["ProcessingIssueCount"] == 0


class TestConfigPrefixMappings:
    """What this Lambda asks the resolver for, and what it does with the answer.

    The precedence rules themselves live in
    lib/idp_common_pkg/tests/unit/config/test_prefix_mappings.py, over a pure
    function with no AWS. These cover the wiring, which that suite cannot see.
    """

    @staticmethod
    def _run(assignment, key="acme/invoices/x.pdf"):
        """Drive the handler with one resolver outcome; return what it did."""
        import index

        document = MagicMock()
        document.id = key
        document.input_key = key
        document.config_version = None
        document.config_revision = None
        document.submission_source = None
        document.to_json.return_value = "{}"

        with (
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "delete_current_output_objects") as mock_purge,
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "PrefixMappingStore") as mock_store,
            patch.object(index, "ConfigurationManager"),
            patch.object(index.Document, "from_s3_event", return_value=document),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
            patch.object(
                index, "resolve_config_assignment", return_value=assignment
            ) as mock_resolve,
        ):
            mock_store.return_value.list.return_value = [{"prefix": "acme/invoices/"}]
            response = index.handler(make_event(key), None)

        metrics = [
            datum["MetricName"]
            for call in mock_cw.put_metric_data.call_args_list
            for datum in call.kwargs.get("MetricData", [])
        ]
        return {
            "response": response,
            "document": document,
            "metrics": metrics,
            "enqueued": mock_sqs.send_message.called,
            "created": mock_doc_service.create_document.called,
            "purged": mock_purge.called,
            "resolve_kwargs": mock_resolve.call_args.kwargs
            if mock_resolve.call_args
            else {},
        }

    def test_the_resolved_configuration_and_its_provenance_land_on_the_document(self):
        result = self._run(
            FakeAssignment(
                profile="lending",
                revision=7,
                source="prefix-mapping",
                mapping_prefix="acme/invoices/",
            )
        )
        document = result["document"]
        assert document.config_version == "lending"
        assert document.config_revision == 7
        assert document.config_source == "prefix-mapping"
        assert document.config_mapping_prefix == "acme/invoices/"
        assert result["enqueued"] is True

    def test_the_upload_metadata_and_submission_source_are_passed_to_the_resolver(self):
        """The resolver cannot see the object; everything it adjudicates is passed in,
        and `submission-source` is what exempts this deployment's own producers."""
        import index

        document = MagicMock()
        document.id = "k"
        document.input_key = "k"
        document.config_version = "chosen"
        document.config_revision = 3
        document.submission_source = "test-studio"
        document.to_json.return_value = "{}"

        with (
            patch.object(index, "sqs"),
            patch.object(index, "document_service"),
            patch.object(index, "delete_current_output_objects"),
            patch.object(index, "PrefixMappingStore"),
            patch.object(index, "ConfigurationManager"),
            patch.object(index.Document, "from_s3_event", return_value=document),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
            patch.object(
                index, "resolve_config_assignment", return_value=FakeAssignment()
            ) as mock_resolve,
        ):
            index.handler(make_event("k"), None)

        kwargs = mock_resolve.call_args.kwargs
        assert kwargs["metadata_profile"] == "chosen"
        assert kwargs["metadata_revision"] == 3
        assert kwargs["submission_source"] == "test-studio"

    def test_no_caller_scope_is_passed_because_an_s3_event_has_no_caller(self):
        """Passing a scope here would be meaningless: there is nobody to scope. The
        caller-side check lives in the upload resolver, where a caller exists."""
        result = self._run(FakeAssignment())
        assert result["resolve_kwargs"].get("allowed_profiles") is None

    def test_an_applied_mapping_emits_a_metric_with_the_prefix(self):
        result = self._run(
            FakeAssignment(source="prefix-mapping", mapping_prefix="acme/invoices/")
        )
        assert "PrefixMappingApplied" in result["metrics"]

    def test_an_attribute_mapping_claim_emits_its_own_metric(self):
        """#1851: the ingest counterpart of the reprocess path's emit, so the
        metric counts both intake paths."""
        result = self._run(
            FakeAssignment(
                profile="bordereaux",
                source="attribute-mapping",
                mapping_attribute="document_type",
            )
        )
        assert result["metrics"].count("AttributeMappingApplied") == 1
        assert "PrefixMappingApplied" not in result["metrics"]
        assert result["enqueued"] is True

    def test_no_attribute_mapping_claim_emits_no_attribute_metric(self):
        result = self._run(
            FakeAssignment(source="prefix-mapping", mapping_prefix="acme/invoices/")
        )
        assert "AttributeMappingApplied" not in result["metrics"]

    def test_a_refused_attribute_claim_is_not_counted_as_applied(self):
        result = self._run(
            FakeAssignment(
                profile=None,
                source="rejected",
                rejected=True,
                conflict=True,
                mapping_attribute="document_type",
            )
        )
        assert "AttributeMappingApplied" not in result["metrics"]
        assert result["enqueued"] is False

    def test_a_conflict_is_emitted_and_the_document_still_processes(self):
        result = self._run(
            FakeAssignment(
                profile="lending",
                source="prefix-mapping",
                mapping_prefix="acme/",
                conflict=True,
            )
        )
        assert "PrefixMappingConflict" in result["metrics"]
        assert result["enqueued"] is True

    def test_a_stale_mapping_fails_the_document_with_its_own_metric(self):
        """#597: a mapping naming a profile that does not exist refuses the
        document. It is counted as Unresolvable -- the alarm that names a stale
        mapping -- and not as Rejected, which keeps meaning a conflict refusal."""
        result = self._run(
            FakeAssignment(
                profile=None,
                rejected=True,
                unresolvable=True,
                source="rejected",
                mapping_prefix="acme/invoices/",
                reason="Refused: that profile does not exist.",
            )
        )
        assert "PrefixMappingUnresolvable" in result["metrics"]
        assert "PrefixMappingRejected" not in result["metrics"]
        assert result["enqueued"] is False
        assert result["created"] is True
        assert result["response"]["refused"] == "config_prefix_mapping_unresolvable"
        document = result["document"]
        assert document.status is index_status().FAILED
        assert document.config_assignment_error == (
            "Refused: that profile does not exist."
        )
        assert document.config_mapping_prefix == "acme/invoices/"

    def test_a_reject_records_a_failed_document_and_does_not_enqueue(self):
        result = self._run(
            FakeAssignment(rejected=True, source="rejected", reason="no")
        )
        assert result["created"] is True
        assert result["enqueued"] is False
        assert "PrefixMappingRejected" in result["metrics"]
        assert result["response"]["refused"] == "config_prefix_mapping_conflict"

    def test_a_rejected_document_carries_the_reason_so_the_ui_can_show_it(self):
        """`errors` is not persisted and a reject precedes any section, so without a
        dedicated attribute the person refused sees a FAILED document and no reason."""
        import index

        result = self._run(
            FakeAssignment(rejected=True, source="rejected", reason="Refused: because.")
        )
        document = result["document"]
        assert document.config_assignment_error == "Refused: because."
        assert document.status is index.Status.FAILED

    def test_a_reject_does_not_purge_the_previous_runs_output(self):
        """The purge is destructive and the document is not going to be processed, so
        doing it first would delete a prior run's OCR output on behalf of nothing."""
        result = self._run(FakeAssignment(rejected=True))
        assert result["purged"] is False

    def test_a_mapping_lookup_failure_falls_open_and_is_alarmable(self):
        """Fail OPEN deliberately: halting ingest for the whole deployment because a
        ROUTING table is unreadable is worse than processing under the active
        profile, which is what every one of these objects does today."""
        import index

        document = MagicMock()
        document.id = "k"
        document.input_key = "k"
        document.config_version = None
        document.config_revision = None
        document.submission_source = None
        document.to_json.return_value = "{}"

        with (
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service"),
            patch.object(index, "delete_current_output_objects"),
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "PrefixMappingStore") as mock_store,
            patch.object(index, "ConfigurationManager"),
            patch.object(index.Document, "from_s3_event", return_value=document),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
            patch.object(
                index, "resolve_config_assignment", return_value=FakeAssignment()
            ) as mock_resolve,
        ):
            mock_store.return_value.list.side_effect = RuntimeError("throttled")
            index.handler(make_event("k"), None)

        metrics = [
            datum["MetricName"]
            for call in mock_cw.put_metric_data.call_args_list
            for datum in call.kwargs.get("MetricData", [])
        ]
        assert "PrefixMappingLookupFailed" in metrics
        assert mock_sqs.send_message.called is True
        # Resolution still ran, with an empty mapping set -- which is what makes the
        # fallback "today's behaviour" rather than "no configuration at all".
        assert mock_resolve.call_args.kwargs["mappings"] == []

    def test_an_unset_config_table_is_alarmed_like_a_read_failure(self):
        """The same window, on the path where invisibility costs most.

        An unset CONFIG_TABLE bypasses every mapping for EVERY document, not for
        one upload, which is the condition `PrefixMappingLookupFailed` is alarmed
        for. Failing open is still right -- halting ingest because a routing table
        is unreadable is worse -- but the window has to be visible, and the sibling
        resolvers already treat this exact branch that way.
        """
        import index

        document = MagicMock()
        document.id = "k"
        document.input_key = "k"
        document.config_version = None
        document.config_revision = None
        document.submission_source = None
        document.to_json.return_value = "{}"

        with (
            patch.dict(os.environ, {}, clear=False),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service"),
            patch.object(index, "delete_current_output_objects"),
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index.Document, "from_s3_event", return_value=document),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            os.environ.pop("CONFIG_TABLE", None)
            index.handler(make_event("k"), None)

        metrics = [
            datum["MetricName"]
            for call in mock_cw.put_metric_data.call_args_list
            for datum in call.kwargs.get("MetricData", [])
        ]
        assert "PrefixMappingLookupFailed" in metrics
        # Still enqueued: the fail-open is the point, the silence was not.
        assert mock_sqs.send_message.called is True

    def test_a_resolution_fault_does_not_drop_the_document(self):
        import index

        document = MagicMock()
        document.id = "k"
        document.input_key = "k"
        document.to_json.return_value = "{}"

        with (
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service"),
            patch.object(index, "delete_current_output_objects"),
            patch.object(index.Document, "from_s3_event", return_value=document),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
            patch.object(
                index, "resolve_configuration", side_effect=RuntimeError("boom")
            ),
        ):
            response = index.handler(make_event("k"), None)

        assert response["statusCode"] == 200
        assert mock_sqs.send_message.called is True

    def test_telemetry_failure_never_affects_ingest(self):
        import index

        with patch.object(index, "cloudwatch") as mock_cw:
            mock_cw.put_metric_data.side_effect = RuntimeError("CloudWatch is down")
            index._emit("PrefixMappingApplied", {"Prefix": "acme/"})

    def test_a_missing_config_table_degrades_rather_than_failing(self):
        """Resolution needs the table; without it the document still processes."""
        import index

        document = MagicMock()
        document.config_version = None
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CONFIG_TABLE", None)
            assert index.resolve_configuration(document, "k") is None


ACME = {"tenantId": "acme", "prefixes": ["clients/acme/"], "profilePattern": "acme-*"}
GLOBEX = {
    "tenantId": "globex",
    "prefixes": ["clients/globex/"],
    "profilePattern": "globex-*",
}


@pytest.mark.unit
class TestStrictTenantIsolation:
    """The ingest half of ``TenantIsolationMode=Strict``.

    The boundary rule is the real ``ingest_rejection_reason``; only the tenant store
    and the test-run read are stubbed. Each case asserts what the handler DID — wrote
    a FAILED row, enqueued, raised — and not only what it returned.
    """

    @staticmethod
    def _run(
        assignment,
        key,
        *,
        mode="Strict",
        tenants=(ACME, GLOBEX),
        source=None,
        tenant_read_error=None,
        test_run=None,
        test_run_status="RUNNING",
    ):
        import index

        document = MagicMock()
        document.id = key
        document.input_key = key
        document.config_version = None
        document.config_revision = None
        document.submission_source = source
        document.to_json.return_value = "{}"

        store = MagicMock()
        if tenant_read_error:
            store.return_value.list.side_effect = tenant_read_error
        else:
            store.return_value.list.return_value = list(tenants)
        table = MagicMock()
        run_item = {"ConfigVersion": test_run} if test_run else None
        if run_item is not None and test_run_status is not None:
            run_item["Status"] = test_run_status
        table.get_item.return_value = {"Item": run_item} if run_item else {}
        env = {"TENANT_ISOLATION_MODE": mode, "TRACKING_TABLE": "tracking"}
        with (
            patch.dict(os.environ, env),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "delete_current_output_objects") as mock_purge,
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "PrefixMappingStore"),
            patch.object(index, "ConfigurationManager"),
            patch.object(index, "TenantStore", store),
            patch.object(index, "_config_table", return_value=table),
            patch.object(index.Document, "from_s3_event", return_value=document),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
            patch.object(index, "resolve_config_assignment", return_value=assignment),
        ):
            response = index.handler(make_event(key), None)
        metrics = [
            datum["MetricName"]
            for call in mock_cw.put_metric_data.call_args_list
            for datum in call.kwargs.get("MetricData", [])
        ]
        return {
            "response": response,
            "document": document,
            "metrics": metrics,
            "enqueued": mock_sqs.send_message.called,
            "created": mock_doc_service.create_document.called,
            "purged": mock_purge.called,
            "tenant_reads": store.return_value.list.call_count,
            "test_run_reads": table.get_item.call_count,
        }

    def _assert_refused(self, result):
        assert result["response"]["refused"] == "tenant_boundary"
        assert result["document"].status == Status.FAILED
        assert "Refused" in result["document"].config_assignment_error
        assert result["created"] is True, "the refusal must be visible, not dropped"
        assert result["enqueued"] is False
        assert result["purged"] is False
        assert "TenantBoundaryRejected" in result["metrics"]

    def test_an_in_tenant_document_is_processed(self):
        result = self._run(
            FakeAssignment(profile="acme-invoices"), "clients/acme/x.pdf"
        )
        assert result["enqueued"] is True
        assert result["tenant_reads"] == 1
        assert "TenantBoundaryRejected" not in result["metrics"]

    def test_metadata_naming_another_tenants_profile_is_refused(self):
        self._assert_refused(
            self._run(
                FakeAssignment(profile="globex-w2", source="metadata"),
                "clients/acme/x.pdf",
            )
        )

    def test_an_upload_outside_every_tenant_is_refused(self):
        self._assert_refused(
            self._run(FakeAssignment(profile="default"), "loose/x.pdf")
        )

    def test_a_forged_submission_source_does_not_cross_the_boundary(self):
        self._assert_refused(
            self._run(
                FakeAssignment(profile="globex-w2", source="internal-producer"),
                "clients/acme/x.pdf",
                source="pii-anonymizer",
            )
        )

    def test_a_verified_test_run_into_a_tenant_profile_is_processed(self):
        result = self._run(
            FakeAssignment(profile="acme-invoices", source="internal-producer"),
            "run-123/doc.pdf",
            source="test-studio",
            test_run="acme-invoices",
        )
        assert result["enqueued"] is True
        assert result["test_run_reads"] == 1

    @pytest.mark.parametrize(
        "status", ["COMPLETE", "PARTIAL_COMPLETE", "ABORTED", "FAILED", None]
    )
    def test_a_finished_test_run_cannot_be_replayed(self, status):
        """A run that has stopped has no documents left to write, so its record is
        not evidence for a new one. A record with no status is refused too."""
        self._assert_refused(
            self._run(
                FakeAssignment(profile="acme-invoices", source="internal-producer"),
                "run-123/doc.pdf",
                source="test-studio",
                test_run="acme-invoices",
                test_run_status=status,
            )
        )

    @pytest.mark.parametrize("status", ["QUEUED", "RUNNING", "EVALUATING"])
    def test_an_in_flight_test_run_is_honoured(self, status):
        result = self._run(
            FakeAssignment(profile="acme-invoices", source="internal-producer"),
            "run-123/doc.pdf",
            source="test-studio",
            test_run="acme-invoices",
            test_run_status=status,
        )
        assert result["enqueued"] is True

    def test_an_unverified_test_run_is_refused(self):
        self._assert_refused(
            self._run(
                FakeAssignment(profile="acme-invoices", source="internal-producer"),
                "run-123/doc.pdf",
                source="test-studio",
                test_run=None,
            )
        )

    def test_a_tenant_read_failure_fails_closed(self):
        """Raised out of the handler so Lambda's async retries and the alarmed DLQ
        take it; nothing is written and nothing is queued."""
        import index

        with pytest.raises(index.TenantIsolationUnavailable):
            self._run(
                FakeAssignment(profile="acme-invoices"),
                "clients/acme/x.pdf",
                tenant_read_error=RuntimeError("throttled"),
            )

    def test_an_unresolvable_configuration_fails_closed(self):
        import index

        with patch.object(
            index, "resolve_configuration", side_effect=RuntimeError("boom")
        ):
            with pytest.raises(index.TenantIsolationUnavailable):
                self._run(FakeAssignment(), "clients/acme/x.pdf")

    def test_a_mapping_rejection_is_reported_as_one(self):
        result = self._run(
            FakeAssignment(rejected=True, source="rejected", profile=None),
            "clients/acme/x.pdf",
        )
        assert result["response"]["refused"] == "config_prefix_mapping_conflict"
        assert result["tenant_reads"] == 0

    @pytest.mark.parametrize("mode", ["Off", ""])
    def test_off_mode_reads_no_tenants_and_refuses_nothing(self, mode):
        result = self._run(
            FakeAssignment(profile="globex-w2"), "clients/acme/x.pdf", mode=mode
        )
        assert result["tenant_reads"] == 0
        assert result["test_run_reads"] == 0
        assert result["enqueued"] is True
        assert "refused" not in result["response"]


class TestStrictTenantIsolationAtTheVerdict:
    """The malware gate re-resolves the configuration when the verdict arrives, so
    strict mode re-checks the tenant boundary there too: a mapping or tenant change
    during the scan must not admit a document the upload path would have refused."""

    @staticmethod
    def _run(assignment, key, *, mode="Strict", row_source=None):
        import index

        doc = _mock_document(key)
        # What a failed object-metadata read leaves: no submission source on the
        # document built from the verdict, so only the row knows it.
        doc.submission_source = None
        store = MagicMock()
        store.return_value.list.return_value = [ACME, GLOBEX]
        with (
            patch.dict(os.environ, {"TENANT_ISOLATION_MODE": mode}),
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "sns"),
            patch.object(index, "cloudwatch"),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index, "resolve_configuration", return_value=assignment),
            patch.object(index, "TenantStore", store),
            patch.object(index, "_config_table", return_value=MagicMock()),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            row = _row_double()
            row.submission_source = row_source
            mock_doc_service.get_document.return_value = row
            response = index.handler(make_scan_result_event(key=key), None)
        return response, doc, mock_sqs, mock_doc_service, store

    def test_a_clean_verdict_for_a_cross_tenant_document_is_refused(self):
        _, doc, mock_sqs, mock_doc_service, _ = self._run(
            FakeAssignment(profile="globex-w2"), "clients/acme/x.pdf"
        )
        assert doc.status == Status.FAILED
        mock_sqs.send_message.assert_not_called()
        extra = mock_doc_service.update_document_status.call_args.kwargs[
            "extra_attributes"
        ]
        assert "tenant 'acme'" in extra["ConfigAssignmentError"]

    def test_a_clean_verdict_for_an_in_tenant_document_is_admitted(self):
        _, doc, mock_sqs, _, _ = self._run(
            FakeAssignment(profile="acme-invoices"), "clients/acme/x.pdf"
        )
        assert doc.status == Status.QUEUED
        mock_sqs.send_message.assert_called_once()

    def test_the_rows_submission_source_decides_when_the_metadata_read_failed(self):
        """An internal producer's document outside every tenant is admitted on the
        row's authority. Checked before the overlay, it would be refused."""
        _, doc, mock_sqs, _, _ = self._run(
            FakeAssignment(profile="lending"),
            "redacted/x.pdf",
            row_source="pii-anonymizer",
        )
        assert doc.status == Status.QUEUED
        mock_sqs.send_message.assert_called_once()

    def test_off_mode_reads_no_tenants_at_the_verdict(self):
        _, doc, _, _, store = self._run(
            FakeAssignment(profile="globex-w2"), "clients/acme/x.pdf", mode="Off"
        )
        assert doc.status == Status.QUEUED
        assert store.return_value.list.call_count == 0


class _FakeTrackingRow:
    """One tracking-table row, with the gate's compare-and-set evaluated for real.

    The verdict path's decision depends on what the row says *and* on whether the
    conditional write holds against it, so the two are modelled together: the
    write succeeds exactly when the row is ``MALWARE_SCANNING`` and holds the
    verdict's version, which is the condition `handle_scan_result` sends. A test
    can then move the row the way the upload path would (`rewrite_for_upload`)
    and deliver the same verdict again, which is the re-delivery the fix relies on.
    """

    def __init__(self, status, version):
        self.status = status
        self.version = version
        self.writes = []

    def get_document(self, *_a, **_k):
        # A new object per read, as DynamoDB would return: the handler mutates
        # the document it loaded.
        d = _mock_document("report.pdf")
        d.status = self.status
        d.malware_scan_version_id = self.version
        return d

    def update_document_status(self, key, status, **kwargs):
        self.writes.append((key, status, kwargs))
        values = kwargs.get("extra_attributes") or {}
        condition = kwargs.get("condition_expression")
        if condition:
            if self.status != Status.MALWARE_SCANNING:
                raise ConditionalCheckFailed()
            if ":verdict_version" in values and values[":verdict_version"] != (
                self.version
            ):
                raise ConditionalCheckFailed()
        self.status = status

    def rewrite_for_upload(self, version):
        """What `handle_object_created` does to the row for a new upload."""
        self.status = Status.MALWARE_SCANNING
        self.version = version


@pytest.mark.unit
class TestReusedKeyVerdictOrdering:
    """A verdict for the NEWEST upload of a reused key must not be dropped.

    GuardDuty's verdict and the upload's own Object Created event reach this
    function independently, and on a reused key the verdict can win: the row then
    still describes an EARLIER upload — the previous run's terminal state, or a
    gate waiting on an older version — and its version does not match the
    verdict's. Reading that mismatch as "this verdict is stale" dropped it as a
    duplicate or as superseded; the upload event then parked the row at
    MALWARE_SCANNING for the new version, and no verdict for it was ever coming
    again, so the document stayed in MALWARE_SCANNING for good.

    The handler now asks the bucket which version is current. These tests run
    that question against a real versioned bucket (moto), so the version ids and
    the HeadObject response shape are the service's, not hand-written strings.
    """

    KEY = "report.pdf"
    BUCKET = "test-input-bucket"

    @pytest.fixture(autouse=True)
    def versioned_bucket(self):
        import boto3
        from moto import mock_aws

        with mock_aws():
            client = boto3.client("s3", region_name="us-east-1")
            client.create_bucket(Bucket=self.BUCKET)
            client.put_bucket_versioning(
                Bucket=self.BUCKET,
                VersioningConfiguration={"Status": "Enabled"},
            )
            old = client.put_object(Bucket=self.BUCKET, Key=self.KEY, Body=b"run 1")
            new = client.put_object(Bucket=self.BUCKET, Key=self.KEY, Body=b"run 2")
            self.s3 = client
            self.old_vid = old["VersionId"]
            self.new_vid = new["VersionId"]
            self.new_etag = new["ETag"]
            assert self.old_vid != self.new_vid
            yield

    def _deliver(self, row, verdict_vid, result_status="NO_THREATS_FOUND", s3=None):
        """Deliver one verdict for `verdict_vid` against `row`.

        Returns ``(response, raised, mocks)``: exactly one of the first two is set,
        so a caller asserting on one cannot silently get the other.
        """
        import index

        threats = (
            [{"name": "EICAR-Test-File (not a virus)"}]
            if result_status == "THREATS_FOUND"
            else None
        )
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", self.BUCKET),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "sns") as mock_sns,
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3", s3 or self.s3),
            patch.object(
                index,
                "current_object_version",
                wraps=index.current_object_version,
            ) as spy,
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index, "job_service", MagicMock()),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.side_effect = row.get_document
            mock_doc_service.update_document_status.side_effect = (
                row.update_document_status
            )
            event = make_scan_result_event(
                key=self.KEY, result_status=result_status, threats=threats
            )
            if verdict_vid is None:
                del event["detail"]["s3ObjectDetails"]["versionId"]
            else:
                event["detail"]["s3ObjectDetails"]["versionId"] = verdict_vid
            event["detail"]["s3ObjectDetails"]["eTag"] = self.new_etag
            response, raised = None, None
            try:
                response = index.handler(event, None)
            except Exception as e:  # noqa: BLE001 - returned to the caller to assert
                raised = e
        metrics = str(mock_cw.put_metric_data.call_args_list)
        return response, raised, (mock_sqs, mock_sns, metrics, spy)

    # (a) ------------------------------------------------------------------------
    def test_a_current_verdict_against_a_previous_terminal_run_is_redelivered(self):
        """Observed live: the row still held the previous run's COMPLETED state,
        so the new upload's clean verdict was taken as a duplicate and dropped."""
        import index

        row = _FakeTrackingRow(Status.COMPLETED, f"v:{self.old_vid}")
        response, raised, (mock_sqs, _, metrics, spy) = self._deliver(row, self.new_vid)

        assert response is None
        assert isinstance(raised, index.ScanVerdictBeforeIngestError)
        assert "MalwareScanVerdictBeforeIngest" in metrics
        assert "MalwareScanVerdictDuplicate" not in metrics
        # The mechanism: the bucket was asked, and in the verdict's own kind.
        spy.assert_called_once_with(self.BUCKET, self.KEY, "v")
        mock_sqs.send_message.assert_not_called()
        assert row.status == Status.COMPLETED

    def test_a_current_refusal_against_a_terminal_run_is_redelivered_not_applied(
        self,
    ):
        """The refusing variant must not take the late-refusal path either: it
        would quarantine the row and the upload event would then reset it to
        MALWARE_SCANNING, losing the detection and stranding the document."""
        import index

        row = _FakeTrackingRow(Status.COMPLETED, f"v:{self.old_vid}")
        _, raised, (_, mock_sns, metrics, _) = self._deliver(
            row, self.new_vid, result_status="THREATS_FOUND"
        )

        assert isinstance(raised, index.ScanVerdictBeforeIngestError)
        assert "MalwareScanVerdictUnappliedRefusal" not in metrics
        mock_sns.publish.assert_not_called()
        # Only the compare-and-set was attempted; no unconditional write.
        assert [w[2].get("condition_expression") is not None for w in row.writes] == [
            True
        ]

    # (b) ------------------------------------------------------------------------
    def test_a_current_verdict_while_the_gate_waits_on_an_older_version_is_redelivered(
        self,
    ):
        """Observed live: logged as superseded ("describes version v:<new> but
        the document is now waiting on version v:<old>") and dropped."""
        import index

        row = _FakeTrackingRow(Status.MALWARE_SCANNING, f"v:{self.old_vid}")
        response, raised, (mock_sqs, _, metrics, _) = self._deliver(row, self.new_vid)

        assert response is None
        assert isinstance(raised, index.ScanVerdictBeforeIngestError)
        assert "MalwareScanVerdictSuperseded" not in metrics
        assert "MalwareScanVerdictBeforeIngest" in metrics
        mock_sqs.send_message.assert_not_called()

    def test_the_redelivery_is_admitted_once_the_upload_event_lands(self):
        """The point of raising: the same verdict, delivered again after the
        upload path rewrote the row, now satisfies the compare-and-set."""
        import index

        row = _FakeTrackingRow(Status.COMPLETED, f"v:{self.old_vid}")
        _, raised, _ = self._deliver(row, self.new_vid)
        assert isinstance(raised, index.ScanVerdictBeforeIngestError)

        row.rewrite_for_upload(f"v:{self.new_vid}")
        response, raised, (mock_sqs, _, _, _) = self._deliver(row, self.new_vid)

        assert raised is None
        assert response["queued"] is True
        assert row.status == Status.QUEUED
        mock_sqs.send_message.assert_called_once()

    # (c) ------------------------------------------------------------------------
    def test_an_older_verdict_while_the_gate_waits_on_the_current_one_is_superseded(
        self,
    ):
        row = _FakeTrackingRow(Status.MALWARE_SCANNING, f"v:{self.new_vid}")
        response, raised, (mock_sqs, _, metrics, spy) = self._deliver(row, self.old_vid)

        assert raised is None
        assert response["superseded"] is True
        assert "MalwareScanVerdictSuperseded" in metrics
        assert "MalwareScanVerdictBeforeIngest" not in metrics
        spy.assert_called_once()
        mock_sqs.send_message.assert_not_called()
        assert row.status == Status.MALWARE_SCANNING

    def test_a_verdict_for_a_deleted_key_is_superseded(self):
        """No current object means no verdict can describe the current bytes."""
        self.s3.delete_object(Bucket=self.BUCKET, Key=self.KEY)
        row = _FakeTrackingRow(Status.MALWARE_SCANNING, f"v:{self.old_vid}")
        response, raised, _ = self._deliver(row, self.new_vid)

        assert raised is None
        assert response["superseded"] is True

    # (d) ------------------------------------------------------------------------
    def test_a_same_version_duplicate_is_still_a_duplicate_and_reads_nothing(self):
        row = _FakeTrackingRow(Status.QUEUED, f"v:{self.new_vid}")
        response, raised, (mock_sqs, _, metrics, spy) = self._deliver(row, self.new_vid)

        assert raised is None
        assert response["duplicate"] is True
        assert "MalwareScanVerdictDuplicate" in metrics
        mock_sqs.send_message.assert_not_called()
        # Routine at-least-once redelivery costs no S3 call.
        spy.assert_not_called()

    # Failure to ask ---------------------------------------------------------------
    def test_an_unreadable_bucket_raises_rather_than_discarding(self):
        """If the bucket cannot be asked, this verdict may be the only one the
        current upload gets, so it is re-delivered rather than dropped."""
        from botocore.exceptions import ClientError

        failing = MagicMock()
        failing.head_object.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "denied"}}, "HeadObject"
        )
        row = _FakeTrackingRow(Status.COMPLETED, f"v:{self.old_vid}")
        response, raised, (_, _, metrics, _) = self._deliver(
            row, self.new_vid, s3=failing
        )

        assert response is None
        assert isinstance(raised, ClientError)
        assert "MalwareScanVerdictDuplicate" not in metrics
        assert "MalwareScanVerdictSuperseded" not in metrics

    def test_an_etag_only_verdict_is_compared_in_its_own_kind(self):
        """HeadObject on a versioned bucket returns both a version id and an
        ETag. A verdict carrying only the ETag must be compared against the ETag,
        or it would never equal the current object and would always be dropped."""
        import index

        row = _FakeTrackingRow(Status.COMPLETED, "e:some-earlier-etag")
        _, raised, (_, _, _, spy) = self._deliver(row, None)

        assert isinstance(raised, index.ScanVerdictBeforeIngestError)
        spy.assert_called_once_with(self.BUCKET, self.KEY, "e")

    # The upload lands between the compare-and-set and the re-read ---------------
    #
    # Observed live on a reused key, three times in six runs: the verdict's
    # compare-and-set ran against the previous run's row and failed, the upload
    # event then finished rewriting the row to MALWARE_SCANNING for the verdict's
    # own version, and the failure handler's re-read saw that row. It is not a
    # version mismatch, so it fell through to the duplicate path, which returned
    # 200 — nothing re-delivered, and the document waited at the gate for good.
    def _row_rewritten_after_the_condition(self, *, failures=1, rewrite=True):
        """A row the upload event rewrites just after a compare-and-set fails.

        ``failures`` conditional writes fail; with ``rewrite`` the first of them
        leaves the row at MALWARE_SCANNING for the verdict's version, as the
        upload event does. Each generation carries its own upload time, so a test
        can tell which row the document handed to the pipeline was built from.
        """
        test = self

        class _Row(_FakeTrackingRow):
            failures_left = failures

            def get_document(self, *_a, **_k):
                d = super().get_document()
                d.initial_event_time = self.initial_event_time
                d.queued_time = self.initial_event_time
                d.trace_id = None
                d.submission_source = None
                d.test_set_id = None
                return d

            def update_document_status(self, key, status, **kwargs):
                if kwargs.get("condition_expression") and self.failures_left > 0:
                    self.failures_left -= 1
                    self.writes.append((key, status, kwargs))
                    if rewrite:
                        self.rewrite_for_upload(f"v:{test.new_vid}")
                        self.initial_event_time = "2026-11-07T22:47:50Z"
                    raise ConditionalCheckFailed()
                return super().update_document_status(key, status, **kwargs)

        row = _Row(Status.COMPLETED, f"v:{self.old_vid}")
        row.initial_event_time = "2026-11-07T22:42:28Z"
        return row

    def test_a_verdict_whose_row_is_rewritten_after_the_condition_is_applied(self):
        """The observed interleaving: applied, not dropped as a duplicate."""
        row = self._row_rewritten_after_the_condition()
        response, raised, (mock_sqs, _, metrics, _) = self._deliver(row, self.new_vid)

        assert raised is None
        assert response is not None
        assert response.get("queued") is True
        assert "duplicate" not in response
        assert row.status == Status.QUEUED
        mock_sqs.send_message.assert_called_once()
        assert "MalwareScanVerdictApplied" in metrics
        assert "MalwareScanVerdictDuplicate" not in metrics
        assert "MalwareScanVerdictBeforeIngest" not in metrics
        # Two compare-and-sets: the one that lost, and the one that landed.
        assert [w[2].get("condition_expression") is not None for w in row.writes] == [
            True,
            True,
        ]

    def test_the_rerun_builds_the_document_from_the_rewritten_row(self):
        """Retrying the same write would have handed the pipeline a document
        overlaid from the PREVIOUS upload's row; the re-run reads the new one."""
        import index

        row = self._row_rewritten_after_the_condition()
        _, raised, (mock_sqs, _, _, _) = self._deliver(row, self.new_vid)

        assert raised is None
        mock_sqs.send_message.assert_called_once()
        # `Document` is a MagicMock in this suite and `from_s3_event` returns the
        # same object on every call, so this reads what the LAST overlay wrote
        # onto the document that was enqueued. Retrying the write in place would
        # leave the previous upload's time here.
        enqueued = index.Document.from_s3_event.return_value
        assert enqueued.initial_event_time == "2026-11-07T22:47:50Z"
        assert enqueued.queued_time == "2026-11-07T22:47:50Z"

    def test_a_refusal_whose_row_is_rewritten_after_the_condition_is_applied(self):
        """The refusing variant goes through the compare-and-set too, rather than
        the unconditional late-refusal write meant for a row that left the gate."""
        row = self._row_rewritten_after_the_condition()
        response, raised, (mock_sqs, _, metrics, _) = self._deliver(
            row, self.new_vid, result_status="THREATS_FOUND"
        )

        assert raised is None
        assert response is not None
        assert response.get("queued") is False
        assert row.status == Status.QUARANTINED
        mock_sqs.send_message.assert_not_called()
        assert "MalwareScanThreatsFound" in metrics
        assert "MalwareScanVerdictUnappliedRefusal" not in metrics
        assert "MalwareScanVerdictDuplicate" not in metrics
        assert all(w[2].get("condition_expression") for w in row.writes[:2])

    def test_a_row_that_keeps_moving_is_redelivered_after_one_rerun(self):
        """Bounded: one re-run, then raise for Lambda's asynchronous retry rather
        than loop, and never report it as a duplicate."""
        import index

        row = self._row_rewritten_after_the_condition(failures=5)
        response, raised, (mock_sqs, _, metrics, _) = self._deliver(row, self.new_vid)

        assert response is None
        assert isinstance(raised, index.ScanVerdictBeforeIngestError)
        assert "MalwareScanVerdictBeforeIngest" in metrics
        assert "MalwareScanVerdictDuplicate" not in metrics
        mock_sqs.send_message.assert_not_called()
        assert len(row.writes) == 2


@pytest.mark.unit
class TestDocumentAttributes:
    """Caller-supplied attributes at ingest (#1851)."""

    def _ingest(self, indexed):
        import index

        doc = _mock_document("batch/doc.pdf")
        store = MagicMock()
        store.get.return_value = indexed
        with (
            patch.dict(os.environ, {"CONFIG_TABLE": "cfg"}),
            patch.object(index, "sqs"),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "delete_current_output_objects", return_value=0),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
            patch.object(index, "_config_table", return_value=MagicMock()),
            patch.object(index, "IndexedKeysStore", return_value=store),
        ):
            index.handler(make_event("batch/doc.pdf"), None)
        (call,) = mock_doc_service.create_document.call_args_list
        return call.kwargs

    def test_intake_hands_the_indexed_keys_to_create_document(self):
        assert self._ingest(["account_id"])["indexed_attribute_keys"] == ["account_id"]

    def test_with_nothing_indexed_intake_hands_over_no_keys(self):
        assert self._ingest([])["indexed_attribute_keys"] == []

    def test_an_unreadable_index_setting_does_not_stop_intake(self):
        import index

        store = MagicMock()
        store.get.side_effect = RuntimeError("throttled")
        with (
            patch.dict(os.environ, {"CONFIG_TABLE": "cfg"}),
            patch.object(index, "_config_table", return_value=MagicMock()),
            patch.object(index, "IndexedKeysStore", return_value=store),
            patch.object(index, "cloudwatch") as mock_cw,
        ):
            assert index._indexed_attribute_keys() == []
        (call,) = mock_cw.put_metric_data.call_args_list
        assert [d["MetricName"] for d in call.kwargs["MetricData"]] == [
            "AttributeIndexSettingsLookupFailed"
        ]

    def test_intake_hands_create_document_the_lookup_sync_failure_metric(self):
        """#1851: a failed lookup-item write is reported by the document service
        through this callback, which publishes `AttributeLookupSyncFailed`."""
        import index

        callback = self._ingest(["account_id"])["on_lookup_sync_failure"]
        with patch.object(index, "cloudwatch") as mock_cw:
            callback()
        (call,) = mock_cw.put_metric_data.call_args_list
        assert [d["MetricName"] for d in call.kwargs["MetricData"]] == [
            "AttributeLookupSyncFailed"
        ]

    def test_an_attributes_sidecar_is_not_processed_as_a_document(self):
        import index

        with (
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "delete_current_output_objects") as mock_purge,
            patch.object(index.Document, "from_s3_event") as mock_from_event,
        ):
            response = index.handler(
                make_event("batch/doc.pdf" + real_document_attributes.SIDECAR_SUFFIX),
                None,
            )

        assert response["skipped"] == "document_attributes_sidecar"
        mock_from_event.assert_not_called()
        mock_doc_service.create_document.assert_not_called()
        mock_sqs.send_message.assert_not_called()
        mock_purge.assert_not_called()

    def test_a_verdict_for_a_sidecar_is_ignored_not_raised(self):
        """The plan scans the whole bucket, so sidecars get verdicts too; with no
        row for them, handling one as a document would raise on every retry."""
        import index

        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index.Document, "from_s3_event") as build,
        ):
            response = index.handler(
                make_scan_result_event(
                    key="batch/doc.pdf" + real_document_attributes.SIDECAR_SUFFIX
                ),
                None,
            )
        assert response["skipped"] == "document_attributes_sidecar"
        build.assert_not_called()
        mock_doc_service.get_document.assert_not_called()
        mock_cw.put_metric_data.assert_not_called()

    @pytest.mark.parametrize(
        "key", ["batch/doc.idp-attributes.pdf", "batch/data.json", "batch/x.json.pdf"]
    )
    def test_a_document_whose_name_only_resembles_a_sidecar_is_processed(self, key):
        import index

        doc = _mock_document(key)
        with (
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "document_service"),
            patch.object(index, "delete_current_output_objects", return_value=0),
            patch.object(index.Document, "from_s3_event", return_value=doc),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            response = index.handler(make_event(key), None)

        assert "skipped" not in response
        mock_sqs.send_message.assert_called_once()

    def test_the_verdict_carries_the_rows_snapshot_and_its_warning(self):
        """The verdict pass does not re-read attributes (a sidecar edited during
        the scan must not change them), and its write of ProcessingIssues must
        keep the drop warning the upload recorded rather than erase it."""
        import index

        dropped = ProcessingIssue(
            stage="ingest",
            severity="warning",
            code=real_document_attributes.ISSUE_ATTRIBUTES_DROPPED,
            message="1 dropped",
        )
        unrelated = ProcessingIssue(
            stage="ingest", severity="warning", code="something_else", message="m"
        )
        row = _row_double()
        row.attributes = {"account_id": "ACME-0042"}
        row.processing_issues = [dropped, unrelated]
        doc = _mock_document()
        doc.attributes = {"account_id": "FROM-A-RE-READ"}
        doc.processing_issues = []
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs"),
            patch.object(index, "sns"),
            patch.object(index, "cloudwatch"),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.Document, "from_s3_event", return_value=doc) as build,
            patch.object(index, "resolve_configuration", return_value=None),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.return_value = row
            index.handler(make_scan_result_event(), None)

        assert build.call_args.kwargs.get("read_attributes") is False
        assert doc.attributes == {"account_id": "ACME-0042"}
        written = mock_doc_service.update_document_status.call_args.kwargs[
            "extra_attributes"
        ]["ProcessingIssues"]
        assert [i["code"] for i in written] == [
            real_document_attributes.ISSUE_ATTRIBUTES_DROPPED
        ]


@pytest.mark.unit
class TestAVerdictForADocumentAbortedAtTheGate:
    """A document can be aborted while it waits for its verdict.

    The abort writes ABORTED over MALWARE_SCANNING, so the verdict's own
    compare-and-set fails and the re-read finds an ABORTED row with no recorded
    verdict. A clean verdict must not undo the abort -- nothing is queued, the
    status stays ABORTED, nothing raises -- and a refusing one must still be
    applied with all of its handling, because an abort must never let a file
    GuardDuty found a threat in read as anything but quarantined.
    """

    def _deliver(self, result_status="NO_THREATS_FOUND", threats=None, key=None):
        import index

        key = key or "report.pdf"

        def aborted_row():
            d = _mock_document(key)
            d.status = Status.ABORTED
            d.malware_scan_version_id = "v:vid"
            return d

        writes = []

        def update(*args, **kwargs):
            writes.append((args, kwargs))
            if len(writes) == 1:
                # The admission's compare-and-set: the row is not MALWARE_SCANNING.
                raise ConditionalCheckFailed()

        mock_job_completion.finalize_job_file.reset_mock()
        mock_job_completion.finalize_job_file.return_value = {
            "found": True,
            "files": {},
            "job_complete": False,
        }
        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "ALERTS_TOPIC_ARN", "arn:aws:sns:us-east-1:1:alerts"),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "sns") as mock_sns,
            patch.object(index, "cloudwatch") as mock_cw,
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(index, "job_service", MagicMock()),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.side_effect = lambda *_a, **_k: aborted_row()
            mock_doc_service.update_document_status.side_effect = update
            response = index.handler(
                make_scan_result_event(
                    key=key, result_status=result_status, threats=threats
                ),
                None,
            )
        return {
            "response": response,
            "writes": writes,
            "sqs": mock_sqs,
            "sns": mock_sns,
            "metrics": str(mock_cw.put_metric_data.call_args_list),
        }

    def test_a_clean_verdict_does_not_admit_an_aborted_document(self):
        run = self._deliver()

        assert run["response"]["aborted_before_verdict"] is True
        assert run["response"]["queued"] is False
        run["sqs"].send_message.assert_not_called()
        (_, second) = run["writes"]
        assert second[0][1] == Status.ABORTED
        # Recorded on the row, without moving it: the condition pins the abort.
        condition = second[1]["condition_expression"]
        assert "#ObjectStatus = :aborted" in condition
        assert "attribute_not_exists(#MalwareScanTime)" in condition
        attrs = second[1]["extra_attributes"]
        assert attrs[":aborted"] == "ABORTED"
        assert attrs["MalwareScanResult"] == "NO_THREATS_FOUND"
        assert attrs["MalwareScanTime"]

    def test_a_clean_verdict_after_an_abort_raises_no_alarm(self):
        run = self._deliver()

        run["sns"].publish.assert_not_called()
        # Counted as applied, so the no-verdicts alarm does not read an aborted
        # document's verdict as GuardDuty having stopped answering...
        assert "MalwareScanVerdictApplied" in run["metrics"]
        # ...and not as an unapplied refusal or a duplicate.
        assert "MalwareScanVerdictUnappliedRefusal" not in run["metrics"]
        assert "MalwareScanVerdictDuplicate" not in run["metrics"]

    def test_a_threat_verdict_after_an_abort_still_quarantines(self):
        run = self._deliver(
            result_status="THREATS_FOUND",
            threats=[{"name": "EICAR-Test-File (not a virus)"}],
        )

        assert run["response"]["queued"] is False
        run["sqs"].send_message.assert_not_called()
        (_, second) = run["writes"]
        assert second[0][1] == Status.QUARANTINED
        assert "#ObjectStatus = :aborted" in second[1]["condition_expression"]
        attrs = second[1]["extra_attributes"]
        assert attrs["MalwareScanThreat"] == "EICAR-Test-File (not a virus)"
        # The security handling is the gate's ordinary refusal handling.
        run["sns"].publish.assert_called_once()
        assert "malware detected" in run["sns"].publish.call_args.kwargs["Subject"]
        assert "MalwareScanThreatsFound" in run["metrics"]
        assert "MalwareScanVerdictApplied" in run["metrics"]
        # Not the alarm that says a document was processed unscanned: it was not.
        assert "MalwareScanVerdictUnappliedRefusal" not in run["metrics"]

    def test_an_unscannable_verdict_after_an_abort_is_still_refused(self):
        run = self._deliver(result_status="", threats=None)

        (_, second) = run["writes"]
        assert second[0][1] == Status.MALWARE_SCAN_FAILED
        run["sns"].publish.assert_called_once()

    def test_an_aborted_jobs_document_is_marked_terminal(self):
        run = self._deliver(key="jobs/job-1/a.pdf")

        assert run["response"]["aborted_before_verdict"] is True
        mock_job_completion.finalize_job_file.assert_called_once()

    def test_an_aborted_row_that_moves_again_is_handled_from_the_top(self):
        """The aborted compare-and-set lost too: re-run once, then re-deliver."""
        import index

        def aborted_row():
            d = _mock_document("report.pdf")
            d.status = Status.ABORTED
            d.malware_scan_version_id = "v:vid"
            return d

        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "sns"),
            patch.object(index, "cloudwatch"),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.side_effect = lambda *_a, **_k: aborted_row()
            mock_doc_service.update_document_status.side_effect = (
                ConditionalCheckFailed()
            )
            with pytest.raises(index.ScanVerdictBeforeIngestError):
                index.handler(make_scan_result_event(key="report.pdf"), None)

        mock_sqs.send_message.assert_not_called()
        # admission, aborted write; then the one re-run: admission, aborted write.
        assert mock_doc_service.update_document_status.call_count == 4

    def test_a_document_aborted_after_admission_is_still_a_duplicate(self):
        """An ABORTED row that carries a verdict was admitted before the abort, so
        a redelivered verdict for it is the ordinary duplicate."""
        import index

        def admitted_then_aborted():
            d = _mock_document("report.pdf")
            d.status = Status.ABORTED
            d.malware_scan_version_id = "v:vid"
            d.malware_scan_time = "2026-10-11T00:00:00Z"
            return d

        with (
            patch.object(index, "MALWARE_SCANNING_ENABLED", True),
            patch.object(index, "INPUT_BUCKET", "test-input-bucket"),
            patch.object(index, "sqs") as mock_sqs,
            patch.object(index, "sns"),
            patch.object(index, "cloudwatch"),
            patch.object(index, "document_service") as mock_doc_service,
            patch.object(index, "s3"),
            patch.object(
                index,
                "malware_policy_for",
                return_value={"allow_unscannable": False, "alert_on_block": True},
            ),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            mock_doc_service.get_document.side_effect = lambda *_a, **_k: (
                admitted_then_aborted()
            )
            mock_doc_service.update_document_status.side_effect = (
                ConditionalCheckFailed()
            )
            response = index.handler(make_scan_result_event(key="report.pdf"), None)

        assert response["duplicate"] is True
        mock_sqs.send_message.assert_not_called()
        assert mock_doc_service.update_document_status.call_count == 1


@pytest.mark.unit
class TestReuploadPurgeAgainstS3:
    """The re-upload purge, run against a moto bucket with the real helper.

    ``idp_common`` is a ``MagicMock`` in this suite, so the handler's
    ``delete_current_output_objects`` is replaced here with the real function,
    loaded by path (``document_versions`` is standard-library only). The other
    purge tests assert the call; these assert what is left in the bucket.
    """

    INPUT = "test-input-bucket"
    OUTPUT = "test-output-bucket"
    KEY = "statement.pdf"

    @pytest.fixture(autouse=True)
    def buckets(self):
        import importlib.util
        from pathlib import Path

        import boto3
        from moto import mock_aws

        root = next(
            p
            for p in Path(__file__).resolve().parents
            if (p / "lib" / "idp_common_pkg").is_dir()
        )
        path = root / "lib/idp_common_pkg/idp_common/document_versions.py"
        spec = importlib.util.spec_from_file_location("_real_document_versions", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.delete = module.delete_current_output_objects

        with mock_aws():
            client = boto3.client("s3", region_name="us-east-1")
            client.create_bucket(Bucket=self.INPUT)
            client.create_bucket(Bucket=self.OUTPUT)
            self.s3 = client
            yield

    def _put(self, bucket, key, body=b"x"):
        self.s3.put_object(Bucket=bucket, Key=key, Body=body)

    def _keys(self):
        listed = self.s3.list_objects_v2(Bucket=self.OUTPUT).get("Contents", [])
        return sorted(obj["Key"] for obj in listed)

    def _purge(self):
        import index

        with (
            patch.object(index, "s3", self.s3),
            patch.object(index, "delete_current_output_objects", self.delete),
            patch.object(index, "_put_metric") as metric,
        ):
            index._purge_stale_outputs(self.OUTPUT, self.KEY, self.INPUT)
        metric.assert_not_called()

    def test_the_previous_documents_summary_and_pages_are_removed(self):
        """An old ``summary/fulltext.txt`` would otherwise be served by the chat
        processor as the new document's text."""
        for name in ("summary.json", "summary.md", "fulltext.txt"):
            self._put(self.OUTPUT, f"{self.KEY}/summary/{name}", b"old document")
        self._put(self.OUTPUT, f"{self.KEY}/pages/1/rawText.json")
        self._put(self.OUTPUT, f"{self.KEY}/runs/r1/manifest.json")

        self._purge()

        assert self._keys() == [f"{self.KEY}/runs/r1/manifest.json"]

    def test_a_document_nested_beneath_the_key_keeps_its_outputs(self):
        """An upload at ``statement.pdf/summary/notes.pdf`` writes its outputs
        under ``statement.pdf/summary/notes.pdf/``, inside the prefix this purge
        scans. The input bucket says it is another document."""
        nested = f"{self.KEY}/summary/notes.pdf"
        self._put(self.INPUT, nested)
        self._put(self.OUTPUT, f"{nested}/pages/1/rawText.json")
        self._put(self.OUTPUT, f"{nested}/summary/fulltext.txt")
        self._put(self.OUTPUT, f"{self.KEY}/summary/fulltext.txt")

        self._purge()

        assert self._keys() == [
            f"{nested}/pages/1/rawText.json",
            f"{nested}/summary/fulltext.txt",
        ]


# --- Document history (IDP-0015) ----------------------------------------------


class _HistoryStore:
    """Records entries once per key, as the conditional Put does."""

    def __init__(self):
        self.entries = {}

    def record(self, entry):
        key = (entry.object_key, entry.now_ms, entry.source, entry.source_id)
        self.entries.setdefault(key, entry)
        return True


class _Entry:
    @staticmethod
    def new(object_key, event, **fields):
        return SimpleNamespace(object_key=object_key, event=event, **fields)


@pytest.mark.unit
class TestDocumentHistory:
    def _upload(self, reupload, *, order=None, store=None, event=None):
        import index

        store = store if store is not None else _HistoryStore()
        order = order if order is not None else []
        document = MagicMock()
        document.config_version = "v1"
        document.id = document.input_key = "doc.pdf"
        document.to_json.return_value = "{}"

        def carry(*args):
            order.append("carry")
            return reupload

        def create(*args, **kwargs):
            order.append("create_document")
            return "doc.pdf"

        event = event or {
            **make_event("doc.pdf"),
            "time": "2026-07-23T00:00:01Z",
        }
        event["detail"]["object"]["version-id"] = "ver-2"
        with (
            patch.object(index, "sqs"),
            patch.object(index, "document_service") as service,
            patch.object(index, "s3") as s3_client,
            patch.object(
                index,
                "delete_current_output_objects",
                side_effect=lambda *a, **k: order.append("purge") or 0,
            ),
            patch.object(index, "carry_before_row_replaced", side_effect=carry) as c,
            patch.object(index, "_history_store", return_value=store),
            patch.object(index, "DocumentHistoryEntry", _Entry),
            patch.object(index.Document, "from_s3_event", return_value=document),
            patch.object(index.xray_recorder, "current_segment", return_value=None),
        ):
            service.create_document.side_effect = create
            index.handler(event, None)
        c.assert_called_once_with(s3_client, store, "doc.pdf")
        return store, order

    def test_survives_reupload(self):
        store, order = self._upload(True)
        # The row's history and the section results' edits are copied before the
        # row is replaced and the old outputs purged.
        assert order == ["carry", "purge", "create_document"]
        (entry,) = store.entries.values()
        assert entry.event == "reuploaded"
        assert entry.source == "doc" and entry.source_id == "v:ver-2"

    def test_reupload_recorded_once_on_redelivery(self):
        store = _HistoryStore()
        event = {**make_event("doc.pdf"), "time": "2026-07-23T00:00:01Z"}
        self._upload(True, store=store, event=event)
        self._upload(True, store=store, event=json.loads(json.dumps(event)))
        (entry,) = store.entries.values()
        # Stamped with the event's time, not the clock, so the key repeats.
        assert entry.now_ms == 1784764801000

    def test_first_upload_recorded(self):
        store, _ = self._upload(False)
        (entry,) = store.entries.values()
        assert entry.event == "uploaded"
