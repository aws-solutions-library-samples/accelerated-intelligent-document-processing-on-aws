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
