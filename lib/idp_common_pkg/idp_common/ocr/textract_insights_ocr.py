# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Amazon Textract Insights as a Pipeline mode OCR backend (``ocr.backend: textract-insights``).

A Textract Insights project with no blueprints returns only its standard
("extraction") output: page and element text in Markdown, and every line and
word with its confidence and bounding box. That output has the same shape as
Bedrock Data Automation's standard output, so the ``bda`` OCR backend's
converter (``idp_common.ocr.bda_ocr.bda_standard_output_to_textract_blocks``)
turns it into Textract-format blocks unchanged, and the rest of Pipeline mode
(classification, extraction, assessment, the page viewer) reads it as it reads
any other OCR backend.

Textract Insights has no synchronous operation, so each page is a short job:
``StartDocumentInsights`` on the page image, polled with ``GetDocumentInsights``
until it finishes, then the extraction result read from S3. Measured on a
single-page lending-package image in us-east-1, a job takes about 10 seconds.

The project is stack-scoped and created at deploy time by the
``TextractInsightsOCRProjectG2`` custom resource, which passes its ARN to the OCR
function as ``TEXTRACT_INSIGHTS_OCR_PROJECT_ARN``. In a Region or account where
Textract Insights is not available the custom resource creates nothing and the
variable is empty, and selecting this backend fails with a message saying so.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable, Dict, Optional

from idp_common.blueprints.textract_insights import NON_TERMINAL_STATUSES
from idp_common.utils.s3util import S3Util

logger = logging.getLogger(__name__)

#: The ``ocr.backend`` value that selects this backend.
OCR_BACKEND = "textract-insights"

#: The environment variable carrying the stack's OCR project ARN.
PROJECT_ARN_ENV = "TEXTRACT_INSIGHTS_OCR_PROJECT_ARN"

#: Pricing key (config_library/pricing.yaml): Extraction output, per page.
METERING_KEY = "OCR/textract-insights/documents-extraction"

#: How long one page's job may take before the page fails. A single page took
#: about 10 seconds when measured; the bound leaves room for throttling.
DEFAULT_PAGE_TIMEOUT_SECONDS = 300
DEFAULT_POLL_SECONDS = 2.0


def ocr_extraction_configuration() -> Dict[str, Any]:
    """The standard output an OCR project asks for.

    Lines and words with bounding boxes, which the converter turns into
    Textract-format ``LINE`` and ``WORD`` blocks with geometry and confidence,
    and page Markdown, which becomes the page text. The Blueprint mode projects
    ask for less (``idp_common.blueprints.textract_insights``), because there
    the custom output carries the field geometry.
    """
    return {
        "BoundingBox": {"State": "ENABLED"},
        "Granularity": {"Types": ["PAGE", "ELEMENT", "LINE", "WORD"]},
        "OutputFormat": {
            "AdditionalFileFormat": {"State": "DISABLED"},
            "TextFormat": {"Types": ["MARKDOWN"]},
        },
    }


def ocr_project_name(stack_name: str) -> str:
    """The OCR project's name for ``stack_name``: ``[a-zA-Z0-9-_]{1,128}``."""
    cleaned = "".join(c if c.isalnum() or c in "-_" else "-" for c in stack_name)
    # The stem is cut before the suffix is added, so the suffix always survives.
    return f"{(cleaned.strip('-') or 'idp')[:124]}-ocr"


class TextractInsightsOcrError(RuntimeError):
    """A page's Textract Insights job did not produce an extraction result."""


def run_page(
    client: Any,
    project_arn: str,
    image_s3_uri: str,
    output_s3_uri: str,
    *,
    timeout_seconds: float = DEFAULT_PAGE_TIMEOUT_SECONDS,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    read_json: Optional[Callable[[str], Dict[str, Any]]] = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Dict[str, Any]:
    """The extraction output of a job on one page image.

    Args:
        client: A ``textract`` client with the insights operations.
        project_arn: The OCR project (no blueprints).
        image_s3_uri: The page image; JPEG, PNG, TIFF or PDF.
        output_s3_uri: Where the job writes; a trailing ``/`` is removed.
        read_json: Reads a JSON object from an ``s3://`` URI (S3 by default).

    Raises:
        TextractInsightsOcrError: the job failed, timed out, or wrote no
            extraction result. The message carries Textract's own error.
    """
    read_json = read_json or _read_s3_json
    job_arn = client.start_document_insights(
        ProjectArn=project_arn,
        InputConfiguration={"S3Uri": image_s3_uri},
        OutputConfiguration={"S3Uri": output_s3_uri.rstrip("/")},
    )["JobArn"]
    deadline = clock() + timeout_seconds
    while True:
        job = client.get_document_insights(JobArn=job_arn)
        status = job.get("Status")
        if str(status).upper() not in NON_TERMINAL_STATUSES:
            break
        if clock() >= deadline:
            raise TextractInsightsOcrError(
                f"Textract Insights job {job_arn} for {image_s3_uri} did not finish "
                f"within {timeout_seconds:.0f} seconds"
            )
        sleep(poll_seconds)
    if str(status).upper() not in ("SUCCEEDED", "PARTIAL_SUCCESS"):
        raise TextractInsightsOcrError(
            f"Textract Insights job {job_arn} for {image_s3_uri} ended {status}: "
            f"{job.get('ErrorType') or ''} {job.get('ErrorMessage') or ''}".rstrip()
        )
    metadata_uri = (job.get("OutputConfiguration") or {}).get("S3Uri")
    if not metadata_uri:
        raise TextractInsightsOcrError(
            f"Textract Insights job {job_arn} reported no output location"
        )
    metadata = read_json(metadata_uri)
    for asset in metadata.get("output_metadata") or []:
        for segment in (asset or {}).get("segment_metadata") or []:
            path = (segment or {}).get("extraction_path")
            if path:
                return read_json(path)
    raise TextractInsightsOcrError(
        f"Textract Insights job {job_arn} wrote no extraction result "
        f"(job_metadata.json at {metadata_uri})"
    )


def _read_s3_json(uri: str) -> Dict[str, Any]:
    bucket, key = S3Util.s3_url_to_bucket_key(s3_url=uri)
    data = S3Util.get_dict(bucket, key)
    if isinstance(data, (bytes, str)):
        data = json.loads(data)
    return data
