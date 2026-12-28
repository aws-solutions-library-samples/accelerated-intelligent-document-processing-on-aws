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

**The account's concurrent-job limit.** Textract Insights limits how many jobs may be
open at once per account, and ``StartDocumentInsights`` answers
``LimitExceededException`` when a new job would exceed it. This backend opens one job
per page, up to ``ocr.max_workers`` pages at a time per document, and many documents
run at once, so a batch reaches the limit routinely. The limit clears as jobs finish,
so :func:`run_page` waits and tries again (:data:`DEFAULT_JOB_LIMIT_WAIT_SECONDS` in
total, with jittered exponential backoff). botocore's own retries do not cover it: the
client retries the code, but the retry quota it shares across every page thread can run
out under sustained throttling, and then the error arrives without being retried.

When the wait is spent, or the invocation has too little time left to wait and still
finish the page, the page fails with :class:`TextractInsightsRetryLater`. That error
carries ``retry_later = True``, which ``idp_common.utils.transient_errors`` reads as
transient, so the OCR handler raises it as ``TransientError`` and ``OCRStep`` retries
the document; pages that already finished are recovered from S3 on the retry. A page
whose job is still running when the invocation is about to end fails the same way,
rather than letting the function be killed on its timeout, which Step Functions does
not retry. ``LimitExceededException`` itself stays out of the shared transient
vocabulary, because on other services it reports a quota a retry cannot clear.
"""

from __future__ import annotations

import json
import logging
import random
import time
from typing import Any, Callable, Dict, Optional

from botocore.exceptions import ClientError

from idp_common.blueprints.textract_insights import NON_TERMINAL_STATUSES
from idp_common.lambda_deadline import attempt_cannot_finish, clamp_sleep_to_budgets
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

#: The error code ``StartDocumentInsights`` answers when the account's concurrent-job
#: limit is full. It is one of the operation's modeled errors in the botocore service
#: model, which ``test_textract_insights_ocr.py`` asserts.
JOB_LIMIT_ERROR_CODE = "LimitExceededException"

#: How long, in total, one page waits for a job slot before it fails as retry-later.
#: A job holds its slot for about 10 seconds, so a slot normally frees well within
#: this; past it the document is better retried by the state machine, whose backoff is
#: far longer, than by holding this invocation.
DEFAULT_JOB_LIMIT_WAIT_SECONDS = 240.0

#: The first wait after the limit is hit, and the longest single wait.
JOB_LIMIT_FIRST_BACKOFF_SECONDS = 2.0
JOB_LIMIT_MAX_BACKOFF_SECONDS = 30.0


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


class TextractInsightsRetryLater(TextractInsightsOcrError):
    """A page that did not finish for a reason a later attempt can clear.

    Raised when the concurrent-job limit did not clear within the page's wait, and
    when the invocation is too close to its end to wait for a job slot or for a
    running job. ``retry_later`` is the verdict ``utils.transient_errors`` reads
    (rule 5), so the OCR handler re-raises the page failure as ``TransientError``
    and ``OCRStep`` retries the document.
    """

    retry_later = True


def run_page(
    client: Any,
    project_arn: str,
    image_s3_uri: str,
    output_s3_uri: str,
    *,
    timeout_seconds: float = DEFAULT_PAGE_TIMEOUT_SECONDS,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    read_json: Optional[Callable[[str], Dict[str, Any]]] = None,
    job_limit_wait_seconds: float = DEFAULT_JOB_LIMIT_WAIT_SECONDS,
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
        job_limit_wait_seconds: How long, in total, to wait for a job slot when
            the account's concurrent-job limit is full.

    Raises:
        TextractInsightsRetryLater: the concurrent-job limit did not clear in
            time, or the invocation ran too low on time to wait for a job slot
            or for the running job. Transient: the state machine retries it.
        TextractInsightsOcrError: the job failed, timed out, or wrote no
            extraction result. The message carries Textract's own error.
    """
    read_json = read_json or _read_s3_json
    job_arn = _start_job(
        client,
        project_arn,
        image_s3_uri,
        output_s3_uri,
        max_wait_seconds=job_limit_wait_seconds,
        sleep=sleep,
    )
    deadline = clock() + timeout_seconds
    worst_attempt_seconds = 0.0
    while True:
        attempt_start_time = time.time()
        job = client.get_document_insights(JobArn=job_arn)
        worst_attempt_seconds = max(
            worst_attempt_seconds, time.time() - attempt_start_time
        )
        status = job.get("Status")
        if str(status).upper() not in NON_TERMINAL_STATUSES:
            break
        if clock() >= deadline:
            raise TextractInsightsOcrError(
                f"Textract Insights job {job_arn} for {image_s3_uri} did not finish "
                f"within {timeout_seconds:.0f} seconds"
            )
        pause = _pause_within_invocation(
            poll_seconds, worst_attempt_seconds, "GetDocumentInsights"
        )
        if pause is None:
            raise TextractInsightsRetryLater(
                f"Textract Insights job {job_arn} for {image_s3_uri} was still "
                f"{status} with too little of this invocation left to wait for it"
            )
        sleep(pause)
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


def _start_job(
    client: Any,
    project_arn: str,
    image_s3_uri: str,
    output_s3_uri: str,
    *,
    max_wait_seconds: float,
    sleep: Callable[[float], None],
) -> str:
    """Start the page's job, waiting for a slot while the concurrent-job limit is full.

    Only :data:`JOB_LIMIT_ERROR_CODE` is waited out here; every other error is raised
    as it arrives, for the handler to classify. The wait ends, and the page fails as
    :class:`TextractInsightsRetryLater`, when the next backoff would take the total
    past ``max_wait_seconds`` or would not fit in what is left of the invocation.
    Waiting without sleeping is not offered, because retrying a full job limit
    immediately only adds to the load that filled it.
    """
    worst_attempt_seconds = 0.0
    waited = 0.0
    attempt = 0
    while True:
        # Bound before the try, so the handler below can always read it.
        attempt_start_time = time.time()
        try:
            return client.start_document_insights(
                ProjectArn=project_arn,
                InputConfiguration={"S3Uri": image_s3_uri},
                OutputConfiguration={"S3Uri": output_s3_uri.rstrip("/")},
            )["JobArn"]
        except ClientError as e:
            if (e.response.get("Error") or {}).get("Code") != JOB_LIMIT_ERROR_CODE:
                raise
            worst_attempt_seconds = max(
                worst_attempt_seconds, time.time() - attempt_start_time
            )
            requested = min(
                JOB_LIMIT_MAX_BACKOFF_SECONDS,
                JOB_LIMIT_FIRST_BACKOFF_SECONDS * (2**attempt),
            ) * random.uniform(0.5, 1.0)
            backoff = _pause_within_invocation(
                requested,
                worst_attempt_seconds,
                "StartDocumentInsights",
                total_slept=waited,
                max_total_delay=max_wait_seconds,
            )
            if backoff is None:
                raise TextractInsightsRetryLater(
                    f"Textract Insights concurrent-job limit for {image_s3_uri} did "
                    f"not clear after {attempt + 1} attempts and {waited:.0f}s of "
                    f"waiting: {e}"
                ) from e
            logger.warning(
                "Textract Insights concurrent-job limit reached for %s; retrying in "
                "%.1fs (attempt %d)",
                image_s3_uri,
                backoff,
                attempt + 2,
            )
            sleep(backoff)
            waited += backoff
            attempt += 1


def _pause_within_invocation(
    seconds: float,
    worst_attempt_seconds: float,
    what: str,
    *,
    total_slept: float = 0.0,
    max_total_delay: Optional[float] = None,
) -> Optional[float]:
    """``seconds``, or None when the full pause does not fit the budgets.

    None when the cumulative allowance or the invocation's deadline (less
    ``lambda_deadline.DEADLINE_RESERVE_SECONDS``) would shorten the pause, or when
    the costliest call measured so far plus the pause cannot finish in the time
    left. Outside Lambda, where no deadline is published, only the cumulative
    allowance applies.
    """
    backoff = clamp_sleep_to_budgets(
        seconds, total_slept=total_slept, max_total_delay=max_total_delay
    )
    if backoff < seconds:
        return None
    if attempt_cannot_finish(worst_attempt_seconds + backoff, what):
        return None
    return backoff


def _read_s3_json(uri: str) -> Dict[str, Any]:
    bucket, key = S3Util.s3_url_to_bucket_key(s3_url=uri)
    data = S3Util.get_dict(bucket, key)
    if isinstance(data, (bytes, str)):
        data = json.loads(data)
    return data
