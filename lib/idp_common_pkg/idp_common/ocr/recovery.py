# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The pages an earlier OCR attempt finished, found from what it left in S3.

``OcrService.process_document`` skips a PDF page that already has its image, raw
text and parsed text URIs on ``document.pages``. A caller that retries OCR, such as
the pipeline's OCR Lambda after a throttled attempt, starts again from a document
with no pages, so it finds the finished pages with :func:`completed_pages` and hands
them in. Only the pages the earlier attempt did not finish are then processed, and
the service reads the finished pages' usage back from their ``metering.json``.

Expected S3 layout per page, the one ``OcrService`` writes::

    {input_key}/pages/{page_id}/image.<ext>
    {input_key}/pages/{page_id}/rawText.json
    {input_key}/pages/{page_id}/result.json
    {input_key}/pages/{page_id}/textConfidence.json
    {input_key}/pages/{page_id}/pageData.json      (optional; older pages predate it)
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from idp_common.models import Page

__all__ = ["REQUIRED_PAGE_FILES", "completed_pages"]

logger = logging.getLogger(__name__)

#: The text artifacts a page needs, beside an ``image.*``, to count as finished.
REQUIRED_PAGE_FILES = frozenset({"rawText.json", "result.json", "textConfidence.json"})


def completed_pages(
    output_bucket: str, input_key: str, *, s3_client: Optional[Any] = None
) -> Dict[str, Page]:
    """Each finished page under ``{input_key}/pages/``, keyed by page id.

    A page is finished when it has an ``image.*`` and every file in
    :data:`REQUIRED_PAGE_FILES`. Pages come back in listing order. Any error while
    listing is logged and answers ``{}``: the caller then processes every page, which
    is slower but correct. ``s3_client`` defaults to a new boto3 S3 client.
    """
    if s3_client is None:
        import boto3

        s3_client = boto3.client("s3")
    prefix = f"{input_key}/pages/"
    found: Dict[str, Page] = {}

    try:
        paginator = s3_client.get_paginator("list_objects_v2")
        page_files: Dict[str, Dict[str, str]] = {}

        for page in paginator.paginate(Bucket=output_bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                parts = key[len(prefix) :].split("/", 1)
                if len(parts) == 2:
                    page_id = parts[0]
                    filename = parts[1]
                    if page_id not in page_files:
                        page_files[page_id] = {}
                    page_files[page_id][filename] = f"s3://{output_bucket}/{key}"

        for page_id, files in page_files.items():
            image_uri = None
            for fname, uri in files.items():
                if fname.startswith("image."):
                    image_uri = uri
                    break

            if image_uri and REQUIRED_PAGE_FILES.issubset(files.keys()):
                found[page_id] = Page(
                    page_id=page_id,
                    image_uri=image_uri,
                    raw_text_uri=files["rawText.json"],
                    parsed_text_uri=files["result.json"],
                    text_confidence_uri=files["textConfidence.json"],
                    ocr_page_data_uri=files.get("pageData.json"),
                )

    except Exception as e:
        logger.warning(f"Failed to discover existing OCR pages from S3: {e}")

    return found
