# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Amazon Textract Insights as a Pipeline mode OCR backend.

The extraction output below is a real single-page job's, trimmed to two lines.
Its shape is Bedrock Data Automation's standard output, which is why the ``bda``
backend's converter reads it unchanged.
"""

from unittest.mock import MagicMock

import pytest

from idp_common.ocr import bda_ocr
from idp_common.ocr import textract_insights_ocr as tio

JOB_METADATA = {
    "job_id": "j",
    "output_metadata": [
        {
            "asset_id": 0,
            "segment_metadata": [
                {"extraction_path": "s3://w/doc.pdf/ocr/1/j/0/extraction/0/result.json"}
            ],
        }
    ],
}

EXTRACTION = {
    "metadata": {"number_of_pages": 1, "start_page_index": 0, "end_page_index": 0},
    "document": {"representation": {"markdown": "# Earnings Statement"}},
    "pages": [
        {
            "page_index": 0,
            "representation": {
                "markdown": "# Earnings Statement\n\nPay date: 7/25/2008"
            },
        }
    ],
    "text_lines": [
        {
            "id": "l1",
            "text": "Earnings Statement",
            "confidence": 0.99,
            "page_index": 0,
            "locations": [
                {
                    "page_index": 0,
                    "bounding_box": {
                        "left": 0.1,
                        "top": 0.1,
                        "width": 0.3,
                        "height": 0.02,
                    },
                }
            ],
        },
        {
            "id": "l2",
            "text": "Pay date: 7/25/2008",
            "confidence": 0.95,
            "page_index": 0,
            "locations": [
                {
                    "page_index": 0,
                    "bounding_box": {
                        "left": 0.6,
                        "top": 0.1,
                        "width": 0.2,
                        "height": 0.02,
                    },
                }
            ],
        },
    ],
    "text_words": [
        {
            "id": "w1",
            "text": "Earnings",
            "confidence": 0.99,
            "line_id": "l1",
            "page_index": 0,
            "locations": [
                {
                    "page_index": 0,
                    "bounding_box": {
                        "left": 0.1,
                        "top": 0.1,
                        "width": 0.1,
                        "height": 0.02,
                    },
                }
            ],
        }
    ],
}


def _client(*statuses, error=None):
    client = MagicMock()
    client.start_document_insights.return_value = {"JobArn": "arn:job"}
    responses = [{"Status": s} for s in statuses]
    responses[-1]["OutputConfiguration"] = {
        "S3Uri": "s3://w/doc.pdf/ocr/1/j/job_metadata.json"
    }
    if error:
        responses[-1].update(error)
    client.get_document_insights.side_effect = responses
    return client


def _reader(uri):
    return JOB_METADATA if uri.endswith("job_metadata.json") else EXTRACTION


@pytest.mark.unit
class TestRunPage:
    def test_a_finished_job_returns_its_extraction_output(self):
        # Mixed case is read the same way at every step.
        client = _client("QUEUED", "in_progress", "Succeeded")
        sleeps = []
        out = tio.run_page(
            client,
            "arn:p",
            "s3://o/doc.pdf/pages/1/image.jpg",
            "s3://w/doc.pdf/ocr/1/",
            read_json=_reader,
            sleep=sleeps.append,
        )
        assert out is EXTRACTION
        assert len(sleeps) == 2
        kwargs = client.start_document_insights.call_args.kwargs
        assert kwargs["ProjectArn"] == "arn:p"
        assert kwargs["OutputConfiguration"] == {"S3Uri": "s3://w/doc.pdf/ocr/1"}
        assert "Blueprints" not in kwargs and "NotificationConfiguration" not in kwargs

    def test_a_failed_job_names_textracts_error(self):
        client = _client(
            "FAILED",
            error={
                "ErrorType": "InvalidDocument",
                "ErrorMessage": "Document format is invalid",
            },
        )
        with pytest.raises(
            tio.TextractInsightsOcrError,
            match="InvalidDocument Document format is invalid",
        ):
            tio.run_page(
                client,
                "arn:p",
                "s3://o/i.jpg",
                "s3://w/o",
                read_json=_reader,
                sleep=lambda s: None,
            )

    def test_a_job_that_never_finishes_times_out(self):
        client = MagicMock()
        client.start_document_insights.return_value = {"JobArn": "arn:job"}
        client.get_document_insights.return_value = {"Status": "IN_PROGRESS"}
        clock = iter(range(0, 1000, 100)).__next__
        with pytest.raises(
            tio.TextractInsightsOcrError, match="did not finish within 300"
        ):
            tio.run_page(
                client,
                "arn:p",
                "s3://o/i.jpg",
                "s3://w/o",
                read_json=_reader,
                sleep=lambda s: None,
                clock=lambda: float(clock()),
            )

    def test_a_job_without_an_extraction_result_is_an_error(self):
        client = _client("SUCCEEDED")
        with pytest.raises(tio.TextractInsightsOcrError, match="no extraction result"):
            tio.run_page(
                client,
                "arn:p",
                "s3://o/i.jpg",
                "s3://w/o",
                read_json=lambda uri: {"output_metadata": [{"segment_metadata": [{}]}]},
                sleep=lambda s: None,
            )


@pytest.mark.unit
class TestTheOutputConverts:
    def test_lines_words_and_text_come_through_the_bda_converter(self):
        blocks = bda_ocr.bda_standard_output_to_textract_blocks(EXTRACTION)["Blocks"]
        lines = [b for b in blocks if b["BlockType"] == "LINE"]
        words = [b for b in blocks if b["BlockType"] == "WORD"]
        assert [line["Text"] for line in lines] == [
            "Earnings Statement",
            "Pay date: 7/25/2008",
        ]
        assert lines[0]["Confidence"] == pytest.approx(99.0)
        assert lines[0]["Geometry"]["BoundingBox"]["Left"] == pytest.approx(0.1)
        assert words and words[0]["Text"] == "Earnings"
        assert bda_ocr.extract_markdown(EXTRACTION, page_index=0).startswith(
            "# Earnings"
        )


@pytest.mark.unit
def test_the_project_name_is_valid_for_any_stack_name():
    assert tio.ocr_project_name("IDP-TXI") == "IDP-TXI-ocr"
    assert tio.ocr_project_name("my stack!") == "my-stack-ocr"
    assert len(tio.ocr_project_name("a" * 200)) == 128
    assert tio.ocr_project_name("a" * 200).endswith("-ocr")


# ------------------------------------------------- the concurrent-job limit (#2662)


def _start_operation():
    import botocore.session

    model = botocore.session.get_session().get_service_model("textract")
    return model.operation_model("StartDocumentInsights")


def _job_limit_error():
    """The error ``StartDocumentInsights`` answers when the job limit is full.

    Built through botocore's Stubber from the operation's own modeled error shape,
    so the code is the service model's spelling rather than one written here. The
    model gives the shape no HTTP status, so the protocol's client-error default
    (400) is used.
    """
    import boto3
    from botocore.stub import Stubber

    (shape,) = [
        s for s in _start_operation().error_shapes if s.name == tio.JOB_LIMIT_ERROR_CODE
    ]
    status = (shape.metadata.get("error") or {}).get("httpStatusCode", 400)
    client = boto3.client(
        "textract",
        region_name="us-east-1",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="EXAMPLEKEYEXAMPLEKEYEXAMPLEKEY",
    )
    with Stubber(client) as stub:
        stub.add_client_error(
            "start_document_insights",
            service_error_code=shape.name,
            service_message=(
                "Your request is using standard output configuration. Concurrent "
                "jobs limit of 20 exceeded, 21 jobs are open."
            ),
            http_status_code=status,
        )
        try:
            client.start_document_insights(
                ProjectArn="arn:aws:textract:us-east-1:111122223333:project/p",
                InputConfiguration={"S3Uri": "s3://o/i.jpg"},
                OutputConfiguration={"S3Uri": "s3://w/o"},
            )
        except Exception as e:  # noqa: BLE001 - the stubbed error is the fixture
            return e
    raise AssertionError("the stubbed call did not raise")


def _limited_client(failures, *statuses):
    """A client whose first ``failures`` starts hit the job limit."""
    client = _client(*statuses) if statuses else MagicMock()
    error = _job_limit_error()
    client.start_document_insights.side_effect = [error] * failures + [
        {"JobArn": "arn:job"}
    ]
    return client


@pytest.fixture
def no_deadline():
    from idp_common.lambda_deadline import (
        lambda_deadline_scope,
        set_lambda_deadline_epoch,
    )

    with lambda_deadline_scope():
        set_lambda_deadline_epoch(None)
        yield set_lambda_deadline_epoch


@pytest.mark.unit
class TestTheJobLimitIsWaitedOut:
    def test_the_code_is_one_the_operation_models(self):
        names = {s.name for s in _start_operation().error_shapes}
        assert tio.JOB_LIMIT_ERROR_CODE in names
        assert _job_limit_error().response["Error"]["Code"] == tio.JOB_LIMIT_ERROR_CODE

    def test_a_full_limit_is_retried_until_a_slot_frees(self, no_deadline):
        client = _limited_client(3, "SUCCEEDED")
        sleeps = []
        out = tio.run_page(
            client,
            "arn:p",
            "s3://o/i.jpg",
            "s3://w/o",
            read_json=_reader,
            sleep=sleeps.append,
        )
        assert out is EXTRACTION
        assert client.start_document_insights.call_count == 4
        # Exponential with jitter in [0.5, 1.0] of 2, 4, 8 seconds.
        for slept, ceiling in zip(sleeps, (2.0, 4.0, 8.0)):
            assert ceiling / 2 <= slept <= ceiling
        assert len(sleeps) == 3

    def test_each_wait_is_jittered(self, no_deadline, monkeypatch):
        """Page threads that hit the limit together must not retry together."""
        draws = iter([0.5, 0.75, 1.0])
        monkeypatch.setattr(tio.random, "uniform", lambda a, b: next(draws))
        sleeps = []
        tio.run_page(
            _limited_client(3, "SUCCEEDED"),
            "arn:p",
            "s3://o/i.jpg",
            "s3://w/o",
            read_json=_reader,
            sleep=sleeps.append,
        )
        assert sleeps == [1.0, 3.0, 8.0]

    def test_a_limit_that_does_not_clear_fails_as_retry_later(self, no_deadline):
        from idp_common.utils.transient_errors import is_transient_error

        client = _limited_client(1000)
        sleeps = []
        with pytest.raises(tio.TextractInsightsRetryLater) as raised:
            tio.run_page(
                client,
                "arn:p",
                "s3://o/i.jpg",
                "s3://w/o",
                read_json=_reader,
                sleep=sleeps.append,
                job_limit_wait_seconds=120.0,
            )
        assert sum(sleeps) <= 120.0
        assert sleeps and max(sleeps) <= tio.JOB_LIMIT_MAX_BACKOFF_SECONDS
        assert client.get_document_insights.call_count == 0
        # The handler re-raises it as TransientError, which OCRStep retries; the
        # service's own error stays the cause for the log.
        assert is_transient_error(raised.value)
        assert raised.value.__cause__.response["Error"]["Code"] == (
            tio.JOB_LIMIT_ERROR_CODE
        )
        # The bare service error is not transient at the task level, which is why
        # this backend has to say so itself.
        assert not is_transient_error(_job_limit_error())

    def test_any_other_start_error_is_raised_at_once(self, no_deadline):
        from botocore.exceptions import ClientError

        client = MagicMock()
        client.start_document_insights.side_effect = ClientError(
            {"Error": {"Code": "ValidationException", "Message": "bad"}},
            "StartDocumentInsights",
        )
        sleeps = []
        with pytest.raises(ClientError):
            tio.run_page(
                client,
                "arn:p",
                "s3://o/i.jpg",
                "s3://w/o",
                read_json=_reader,
                sleep=sleeps.append,
            )
        assert sleeps == [] and client.start_document_insights.call_count == 1

    def test_no_wait_begins_that_the_invocation_cannot_hold(self, no_deadline):
        import time

        # Inside DEADLINE_RESERVE_SECONDS of the end: no backoff fits.
        no_deadline(time.time() + 20)
        client = _limited_client(5)
        sleeps = []
        with pytest.raises(tio.TextractInsightsRetryLater):
            tio.run_page(
                client,
                "arn:p",
                "s3://o/i.jpg",
                "s3://w/o",
                read_json=_reader,
                sleep=sleeps.append,
            )
        assert sleeps == [] and client.start_document_insights.call_count == 1

    def test_a_running_job_is_not_waited_for_past_the_invocation(self, no_deadline):
        import time

        from idp_common.utils.transient_errors import is_transient_error

        no_deadline(time.time() + 20)
        client = MagicMock()
        client.start_document_insights.return_value = {"JobArn": "arn:job"}
        client.get_document_insights.return_value = {"Status": "IN_PROGRESS"}
        sleeps = []
        with pytest.raises(tio.TextractInsightsRetryLater) as raised:
            tio.run_page(
                client,
                "arn:p",
                "s3://o/i.jpg",
                "s3://w/o",
                read_json=_reader,
                sleep=sleeps.append,
            )
        assert sleeps == [] and client.get_document_insights.call_count == 1
        assert is_transient_error(raised.value)
