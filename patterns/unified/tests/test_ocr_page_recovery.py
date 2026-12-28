# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The OCR Lambda's own page recovery wrapper, driven against an in-memory bucket.

``discover_existing_ocr_pages`` hands its arguments to
``idp_common.ocr.recovery.completed_pages``. The library's tests cover the scan;
this covers the wrapper: that it scans the output bucket under the document's key,
with an S3 client it makes itself.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from typing import Any, Dict, Iterator
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.unit

HANDLER = Path(__file__).resolve().parents[1] / "src/ocr_function/index.py"
TEXT_FILES = ("rawText.json", "result.json", "textConfidence.json")


class Store:
    """An in-memory bucket behind a paginated ``list_objects_v2``."""

    def __init__(self) -> None:
        self.keys: set[tuple[str, str]] = set()

    def put(self, bucket: str, key: str) -> None:
        self.keys.add((bucket, key))

    def get_paginator(self, name: str) -> "Store":
        assert name == "list_objects_v2"
        return self

    def paginate(self, Bucket: str, Prefix: str) -> Iterator[Dict[str, Any]]:
        keys = sorted(k for b, k in self.keys if b == Bucket and k.startswith(Prefix))
        yield {"Contents": [{"Key": key} for key in keys]} if keys else {}


@pytest.fixture(scope="module")
def handler():
    with (
        patch.dict(os.environ, {"AWS_XRAY_SDK_ENABLED": "false"}),
        patch("aws_xray_sdk.core.patch_all"),
    ):
        if str(HANDLER.parent) not in sys.path:
            sys.path.insert(0, str(HANDLER.parent))
        spec = importlib.util.spec_from_file_location("ocr_page_recovery", HANDLER)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


def _finished(store: Store, page_id: str, key: str = "folder/doc.pdf") -> None:
    for name in ("image.jpg", *TEXT_FILES):
        store.put("out", f"{key}/pages/{page_id}/{name}")


def test_the_wrapper_recovers_the_finished_pages_of_the_document(handler):
    store = Store()
    _finished(store, "1")
    _finished(store, "3")
    store.put("out", "folder/doc.pdf/pages/2/image.jpg")
    _finished(store, "9", key="folder/other.pdf")

    with patch.object(handler.boto3, "client", return_value=store) as make_client:
        pages = handler.discover_existing_ocr_pages("out", "folder/doc.pdf")

    make_client.assert_called_once_with("s3")
    assert sorted(pages) == ["1", "3"]
    assert pages["3"].image_uri == "s3://out/folder/doc.pdf/pages/3/image.jpg"
    assert pages["3"].raw_text_uri == "s3://out/folder/doc.pdf/pages/3/rawText.json"


def test_the_bucket_and_the_key_are_not_interchangeable(handler):
    """Swapping the wrapper's arguments scans the wrong bucket and finds nothing."""
    store = Store()
    _finished(store, "1")
    with patch.object(handler.boto3, "client", return_value=store):
        assert list(handler.discover_existing_ocr_pages("out", "folder/doc.pdf")) == [
            "1"
        ]
        assert handler.discover_existing_ocr_pages("folder/doc.pdf", "out") == {}
