# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A step retried after a transient failure is not shown as FAILED, and the failed
attempt's usage is recorded (#2122), for every failed attempt rather than the most
recent one (#2155).

When classification or summarization fails transiently the handler raises
``TransientError`` and Step Functions runs the step again. Writing ``FAILED`` to the
tracking record first showed a document that was about to succeed as failed, in the
Web UI and to anything polling its status, for as long as the retries lasted. And the
model calls the attempt had completed were billed but recorded nowhere, so an
execution that ended unsuccessfully under-reported its spend: the workflow tracker
reports such a run from the tracking record's ``Metering`` (#1951).

Each attempt starts by writing the document it was given, which replaces the
record's ``Metering``, so a failed attempt's usage is recorded apart from it, in the
row's ``FailedAttemptMetering`` under the execution and the attempt, and the workflow
tracker adds it to the execution's usage. Page-level classification is the exception:
its page cache restores earlier attempts' pages with their usage on every attempt, so
its failed attempt's usage goes onto ``Metering`` and nothing is kept apart.

Each test drives the real handler and the real service down to
``idp_common.bedrock.invoke_model``, with the tracking table in moto and read back
through the real document service, so the assertions are about the record a user and
the tracker would see. A deterministic failure at the same call is the control: it
must still be persisted as FAILED, now with the usage of the calls that completed.
"""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import os
import sys
import threading
from pathlib import Path
from unittest.mock import patch

import boto3
import moto
import pytest
from botocore.exceptions import ClientError

from idp_common.config.merge_utils import merge_config_with_defaults
from idp_common.config.models import IDPConfig
from idp_common.docs_service import create_document_service
from idp_common.models import Document, Page, Section, Status
from idp_common.utils import attach_failure_metering
from idp_common.utils.transient_errors import TransientError

pytestmark = pytest.mark.unit

_SRC = Path(__file__).resolve().parents[1] / "src"
_PRESET = (
    Path(__file__).resolve().parents[3]
    / "config_library/unified/lending-package-sample/config.yaml"
)
REGION = "us-east-1"
TRACKING = "tracking-table"
KEY = "run1/packet.pdf"
ARN = "arn:aws:states:us-east-1:111122223333:execution:sm:x"

#: What the document had spent before this step (OCR), which must be neither lost
#: nor counted twice by the record the failed attempt writes.
EARLIER_STEPS = {"OCR/textract/analyze_document": {"pages": 2}}
#: Input tokens the fake model reports for every call it answers.
TOKENS = 100

ThrottlingException = type("ThrottlingException", (ClientError,), {})


def _throttle() -> BaseException:
    return ThrottlingException(
        {"Error": {"Code": "ThrottlingException", "Message": "Too many tokens"}},
        "Converse",
    )


def _deterministic() -> BaseException:
    return ClientError(
        {"Error": {"Code": "ValidationException", "Message": "malformed input"}},
        "Converse",
    )


def _load(rel: str, name: str):
    path = _SRC / rel
    with (
        patch.dict(os.environ, {"AWS_XRAY_SDK_ENABLED": "false"}),
        patch("aws_xray_sdk.core.patch_all"),
    ):
        if str(path.parent) not in sys.path:
            sys.path.insert(0, str(path.parent))
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


def _preset_config(**classification) -> IDPConfig:
    """The shipped preset on the system defaults, with one small class."""
    import yaml

    preset = yaml.safe_load(_PRESET.read_text(encoding="utf-8"))
    preset.setdefault("classification", {}).update(classification)
    preset["classes"] = [
        {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": "Payslip",
            "x-aws-idp-document-type": "Payslip",
            "type": "object",
            "description": "An employee's pay statement.",
            "properties": {
                "YTDNetPay": {"type": "string", "description": "Net pay to date."}
            },
        }
    ]
    return IDPConfig.model_validate(merge_config_with_defaults(preset))


@pytest.fixture(scope="module")
def config() -> IDPConfig:
    return _preset_config()


@pytest.fixture
def tracking(monkeypatch):
    """A moto tracking table, the one the handlers and the page cache write to."""
    for name, value in {
        "AWS_REGION": REGION,
        "AWS_DEFAULT_REGION": REGION,
        "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
        "AWS_SECRET_ACCESS_KEY": "testing",  # nosec B105 - moto placeholder
        "TRACKING_TABLE": TRACKING,
        "DOCUMENT_TRACKING_MODE": "dynamodb",
        "AWS_XRAY_SDK_ENABLED": "false",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with moto.mock_aws():
        boto3.client("dynamodb", region_name=REGION).create_table(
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
        yield create_document_service()


def _document(status: Status, sections: bool) -> Document:
    doc = Document(
        id=KEY,
        input_key=KEY,
        input_bucket="in",
        output_bucket="out",
        status=status,
        workflow_execution_arn=ARN,
    )
    doc.metering = copy.deepcopy(EARLIER_STEPS)
    doc.pages = {
        str(n): Page(
            page_id=str(n),
            image_uri=f"s3://out/{KEY}/pages/{n}/image.jpg",
            raw_text_uri=f"s3://out/{KEY}/pages/{n}/raw.json",
            parsed_text_uri=f"s3://out/{KEY}/pages/{n}/result.json",
        )
        for n in (1, 2)
    }
    if sections:
        doc.sections = [
            Section(section_id=str(n), classification="Payslip", page_ids=[str(n)])
            for n in (1, 2)
        ]
    return doc


class Model:
    """Stands in for ``invoke_model``: fails the call ``fails`` selects with
    ``fault``, after every other call has been answered, and answers the rest
    with ``text`` and ``TOKENS`` input tokens under the caller's context."""

    def __init__(self, text: str, fault=None, fails=None):
        self.text = text
        self.fault = fault
        self.fails = fails or (lambda kwargs: False)
        self.answered = 0
        self.raised = 0
        self._lock = threading.Lock()

    def __call__(self, *args, **kwargs):
        with self._lock:
            if self.fault is not None and self.fails(kwargs):
                self.raised += 1
                raise self.fault
            self.answered += 1
        context = kwargs.get("context") or "Model"
        return {
            "response": {"output": {"message": {"content": [{"text": self.text}]}}},
            "metering": {f"{context}/bedrock/m": {"inputTokens": TOKENS}},
        }


def _about_page(page: str):
    def selects(kwargs) -> bool:
        text = "".join(
            block.get("text", "")
            for block in kwargs.get("content") or []
            if isinstance(block, dict)
        )
        return f"<page-number>{page}</page-number>" in text or f"PAGE {page}" in text

    return selects


def _png() -> bytes:
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(buffer, format="PNG")
    return buffer.getvalue()


@contextlib.contextmanager
def _storage():
    """Page text and images from memory; result writes and metrics dropped."""
    with (
        patch(
            "idp_common.s3.get_text_content",
            side_effect=lambda uri: (
                f"PAGE {uri.split('/pages/')[1].split('/')[0]} text"
            ),
        ),
        patch("idp_common.s3.get_binary_content", return_value=_png()),
        patch("idp_common.image.get_binary_content", return_value=_png()),
        patch("idp_common.s3.get_json_content", return_value={"summary": "ok"}),
        patch("idp_common.s3.write_content"),
        patch("idp_common.metrics.put_metric"),
        patch.object(Document, "serialize_document", return_value={}),
    ):
        yield


def _bedrock_tokens(document: Document) -> float:
    return sum(
        float(units.get("inputTokens", 0))
        for key, units in (document.metering or {}).items()
        if "/bedrock/" in key
    )


class _Context:
    """A Lambda context: each attempt is a separate invocation with its own id."""

    _count = 0

    def __init__(self):
        type(self)._count += 1
        self.aws_request_id = f"request-{type(self)._count}"


def _failed_attempts(service, execution_arn: str = ARN):
    return service.get_failed_attempt_usage(KEY, execution_arn)


def _failed_tokens(service) -> float:
    return sum(
        float(units.get("inputTokens", 0))
        for key, units in _failed_attempts(service).metering.items()
        if "/bedrock/" in key
    )


def _recorded(service) -> Document:
    row = service.get_document(KEY, consistent_read=True)
    assert row is not None, "the handler never wrote the tracking record"
    return row


def _earlier_steps_kept(row: Document) -> bool:
    return row.metering.get("OCR/textract/analyze_document") == {"pages": 2}


@contextlib.contextmanager
def _record_write_fails(module):
    """The handler's own in-progress write succeeds; every later write raises,
    including the write of a failed attempt's usage."""
    real = module.create_document_service

    class Service:
        writes = 0

        def __init__(self):
            self._inner = real()

        def update_document(self, document):
            Service.writes += 1
            if Service.writes > 1:
                raise RuntimeError("tracking table unavailable")
            return self._inner.update_document(document)

        def record_failed_attempt_usage(self, *args, **kwargs):
            Service.writes += 1
            raise RuntimeError("tracking table unavailable")

    with patch.object(module, "create_document_service", Service):
        yield Service


# ---------------------------------------------------------------------------
# Summarization
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def summarization():
    return _load("summarization_function/index.py", "summarization_attempt_tracking")


def _summarize(module, config, model, sections=True):
    document = _document(Status.ASSESSING, sections)
    with (
        patch.object(module.Document, "load_document", return_value=document),
        patch.object(module, "get_config", return_value=config),
        patch.object(module, "calculate_lambda_metering", return_value={}),
        patch("idp_common.bedrock.invoke_model", model),
        _storage(),
    ):
        return module.handler(
            {"document": {"id": KEY}, "execution_arn": ARN}, _Context()
        )


class TestSummarization:
    def test_a_throttled_section_leaves_the_document_summarizing_with_its_usage(
        self, summarization, config, tracking
    ):
        model = Model('{"summary": "ok"}', _throttle(), _about_page("2"))

        with pytest.raises(TransientError):
            _summarize(summarization, config, model)

        row = _recorded(tracking)
        assert model.raised == 1 and model.answered == 1
        assert row.status == Status.SUMMARIZING
        # Section 1's call was billed; it is recorded once, as a failed attempt's,
        # and Metering keeps what the attempt started with.
        assert _failed_tokens(tracking) == TOKENS * model.answered
        assert len(_failed_attempts(tracking).keys) == 1
        assert row.metering == EARLIER_STEPS

    def test_usage_the_failed_section_carried_is_recorded_too(
        self, summarization, config, tracking
    ):
        """A call can fail after a billed reply, and then carries that usage."""
        fault = attach_failure_metering(
            _throttle(), {"Summarization/bedrock/m": {"inputTokens": 7}}
        )
        model = Model('{"summary": "ok"}', fault, _about_page("2"))

        with pytest.raises(TransientError):
            _summarize(summarization, config, model)

        assert _failed_tokens(tracking) == TOKENS + 7

    def test_a_throttled_whole_document_call_is_not_marked_failed(
        self, summarization, config, tracking
    ):
        """The path with no sections raises the raw error, so only the handler's
        own check keeps the FAILED status off it."""
        model = Model('{"summary": "ok"}', _throttle(), lambda kwargs: True)

        with pytest.raises(TransientError):
            _summarize(summarization, config, model, sections=False)

        row = _recorded(tracking)
        assert model.raised == 1
        assert row.status == Status.SUMMARIZING
        assert _failed_attempts(tracking).keys == []
        assert row.metering == EARLIER_STEPS

    def test_a_whole_document_call_that_carried_usage_records_it_unfailed(
        self, summarization, config, tracking
    ):
        """The service marks its in-memory document FAILED on this path before
        raising, so nothing written may be that document."""
        fault = attach_failure_metering(
            _throttle(), {"Summarization/bedrock/m": {"inputTokens": 7}}
        )
        model = Model('{"summary": "ok"}', fault, lambda kwargs: True)

        with pytest.raises(TransientError):
            _summarize(summarization, config, model, sections=False)

        row = _recorded(tracking)
        assert row.status == Status.SUMMARIZING
        assert _failed_tokens(tracking) == 7
        assert row.metering == EARLIER_STEPS

    def test_a_failing_record_write_cannot_replace_the_transient_error(
        self, summarization, config, tracking
    ):
        """Step Functions retries on the error's name, so a failure to record the
        attempt's usage is logged and the TransientError still escapes."""
        model = Model('{"summary": "ok"}', _throttle(), _about_page("2"))

        with _record_write_fails(summarization) as service:
            with pytest.raises(TransientError):
                _summarize(summarization, config, model)

        assert service.writes == 2

    def test_every_failed_attempt_is_kept(self, summarization, config, tracking):
        """Each attempt starts by writing the document it was given, which replaces
        the record's Metering. The failed attempts' usage is kept apart from it, so
        after three failed attempts all three are there, each once (#2155)."""
        attempts = [
            Model('{"summary": "ok"}', _throttle(), _about_page("2")),
            Model('{"summary": "ok"}', _throttle(), _about_page("2")),
            Model('{"summary": "ok"}', _throttle(), lambda kwargs: True),
        ]
        for model in attempts:
            with pytest.raises(TransientError):
                _summarize(summarization, config, model)

        row = _recorded(tracking)
        assert row.status == Status.SUMMARIZING
        assert [m.answered for m in attempts] == [1, 1, 0]
        assert _failed_tokens(tracking) == TOKENS * 2
        assert len(_failed_attempts(tracking).keys) == 2
        assert row.metering == EARLIER_STEPS

    def test_another_executions_failed_attempts_are_not_counted(
        self, summarization, config, tracking
    ):
        model = Model('{"summary": "ok"}', _throttle(), _about_page("2"))
        with pytest.raises(TransientError):
            _summarize(summarization, config, model)

        other = _failed_attempts(tracking, ARN + "-reprocessed")
        assert other.metering == {} and other.keys == []
        assert len(other.other_keys) == 1

    def test_a_deterministic_failure_is_still_persisted_as_failed(
        self, summarization, config, tracking
    ):
        model = Model('{"summary": "ok"}', _deterministic(), _about_page("2"))

        with pytest.raises(Exception) as caught:
            _summarize(summarization, config, model)

        assert not isinstance(caught.value, TransientError)
        row = _recorded(tracking)
        assert row.status == Status.FAILED
        # The section that completed is counted on the failed document too, and
        # nothing is recorded as a retried attempt.
        assert _bedrock_tokens(row) == TOKENS * model.answered == TOKENS
        assert _failed_attempts(tracking).keys == []
        assert _earlier_steps_kept(row)


# ---------------------------------------------------------------------------
# Classification, page granularity (the preset's default)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def classification():
    return _load("classification_function/index.py", "classification_attempt_tracking")


def _classify(module, config, model):
    document = _document(Status.OCR, sections=False)
    with (
        patch.object(module.Document, "load_document", return_value=document),
        patch.object(module, "get_config", return_value=config),
        patch.object(module, "calculate_lambda_metering", return_value={}),
        patch.object(module, "metrics"),
        patch("idp_common.bedrock.invoke_model", model),
        _storage(),
    ):
        return module.handler(
            {"OCRResult": {"document": {}}, "execution_arn": ARN}, _Context()
        )


@contextlib.contextmanager
def _one_worker(module):
    """One pool worker, so every other call has completed when the last one fails.

    ``region`` is read when the module is imported, before the fixture sets it, and
    the page cache's table is opened in that region.
    """
    with patch.object(module, "MAX_WORKERS", 1), patch.object(module, "region", REGION):
        yield


class TestPageClassification:
    def test_a_throttled_page_leaves_the_document_classifying_with_its_usage(
        self, classification, config, tracking
    ):
        model = Model('{"class": "Payslip"}', _throttle(), _about_page("2"))

        with _one_worker(classification), pytest.raises(TransientError):
            _classify(classification, config, model)

        row = _recorded(tracking)
        assert model.raised == 1 and model.answered == 1
        assert row.status == Status.CLASSIFYING
        # The document as the attempt started it, not the half-classified one.
        assert not row.pages["2"].classification
        assert _bedrock_tokens(row) == TOKENS
        assert _earlier_steps_kept(row)
        # On Metering, not kept apart: the page cache carries it to the retry.
        assert _failed_attempts(tracking).keys == []

    def test_the_retry_counts_the_failed_attempts_page_once(
        self, classification, config, tracking
    ):
        """Page 1 is answered from the page cache on the retry, which carries its
        usage; recording the failed attempt must not add it a second time."""
        failing = Model('{"class": "Payslip"}', _throttle(), _about_page("2"))
        with _one_worker(classification), pytest.raises(TransientError):
            _classify(classification, config, failing)

        retry = Model('{"class": "Payslip"}')
        with _one_worker(classification):
            _classify(classification, config, retry)

        row = _recorded(tracking)
        assert retry.answered == 1  # page 2 only; page 1 came from the cache
        assert row.status != Status.FAILED
        assert _bedrock_tokens(row) == TOKENS * (failing.answered + retry.answered)
        assert _earlier_steps_kept(row)
        assert _failed_attempts(tracking).keys == []

    def test_a_failing_record_write_cannot_replace_the_transient_error(
        self, classification, config, tracking
    ):
        model = Model('{"class": "Payslip"}', _throttle(), _about_page("2"))

        with _one_worker(classification), _record_write_fails(classification):
            with pytest.raises(TransientError):
                _classify(classification, config, model)

    def test_a_deterministic_error_from_the_service_writes_no_attempt_record(
        self, classification, config, tracking
    ):
        """The control for the raised-error path: a hard failure that carries usage
        is not recorded as a retried attempt (the failed execution reports it)."""
        error = attach_failure_metering(
            _deterministic(), {"Classification/bedrock/m": {"inputTokens": 7}}
        )

        with (
            _one_worker(classification),
            patch.object(
                classification.classification.ClassificationService,
                "classify_document",
                side_effect=error,
            ),
            pytest.raises(ClientError) as caught,
        ):
            _classify(classification, config, Model('{"class": "Payslip"}'))

        assert not isinstance(caught.value, TransientError)
        row = _recorded(tracking)
        assert _bedrock_tokens(row) == 0
        assert row.metering == EARLIER_STEPS
        assert _failed_attempts(tracking).keys == []

    def test_a_deterministic_page_failure_still_writes_the_classified_document(
        self, classification, config, tracking
    ):
        """The control. The page-level path writes the document it classified,
        failed page included, before raising; it never set FAILED itself (the
        failed execution does). That write is unchanged for a hard failure."""
        model = Model('{"class": "Payslip"}', _deterministic(), _about_page("2"))

        with _one_worker(classification), pytest.raises(ClientError) as caught:
            _classify(classification, config, model)

        assert not isinstance(caught.value, TransientError)
        row = _recorded(tracking)
        assert row.pages["2"].classification == "error (backoff/retry)"
        assert _bedrock_tokens(row) == TOKENS
        assert _earlier_steps_kept(row)


# ---------------------------------------------------------------------------
# Classification, split-then-classify (the path that raises from a pool)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def split_config() -> IDPConfig:
    return _preset_config(
        strategy="split_then_classify",
        split_then_classify={"splitting": {"llm": {"granularity": "page"}}},
    )


class TestSplitThenClassify:
    def test_a_throttled_segment_records_the_splitting_and_labelling_usage(
        self, classification, split_config, tracking
    ):
        def fails(kwargs) -> bool:
            # The second segment's labelling call; every splitting call succeeds.
            return kwargs.get("context") == "SectionClassification" and _about_page(
                "2"
            )(kwargs)

        model = Model(
            '{"document_boundary": "start", "class": "Payslip"}', _throttle(), fails
        )

        with _one_worker(classification), pytest.raises(TransientError):
            _classify(classification, split_config, model)

        row = _recorded(tracking)
        # Two splitting calls and the first segment's labelling call.
        assert model.raised == 1 and model.answered == 3
        assert row.status == Status.CLASSIFYING
        assert _failed_tokens(tracking) == TOKENS * model.answered
        assert row.metering == EARLIER_STEPS

    def test_a_second_failed_attempt_adds_to_the_first(
        self, classification, split_config, tracking
    ):
        """No page cache on this path: the retry makes every call again, and each
        failed attempt's calls are kept (#2155)."""

        def fails(kwargs) -> bool:
            return kwargs.get("context") == "SectionClassification" and _about_page(
                "2"
            )(kwargs)

        attempts = [
            Model(
                '{"document_boundary": "start", "class": "Payslip"}', _throttle(), fails
            )
            for _ in range(2)
        ]
        for model in attempts:
            with _one_worker(classification), pytest.raises(TransientError):
                _classify(classification, split_config, model)

        assert [m.answered for m in attempts] == [3, 3]
        assert _failed_tokens(tracking) == TOKENS * 6
        assert len(_failed_attempts(tracking).keys) == 2
        assert _recorded(tracking).metering == EARLIER_STEPS
