# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The document a review action returns carries its pages wherever they are stored.

A page list too large for the tracking item is stored in S3 and the item carries
its location (``idp_common.tracking_pages``, #2439). ``build_document_response``
reads the item itself, so it has to follow that location; reading ``Pages`` from
the item alone answered a large document with no pages.
"""

import importlib
import io
import json
import os
import sys
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

from idp_common import tracking_pages

MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
KEY = "packages/large.pdf"
PAGES = [
    {"Id": 1, "Class": "W2", "TextUri": f"s3://out/{KEY}/pages/1/result.json"},
    {"Id": 2, "Class": "1099", "TextUri": f"s3://out/{KEY}/pages/2/result.json"},
]


@pytest.fixture
def mod(monkeypatch):
    if MODULE_DIR not in sys.path:
        sys.path.insert(0, MODULE_DIR)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("TRACKING_TABLE_NAME", "test-tracking")
    monkeypatch.setenv("OUTPUT_BUCKET", "test-output")
    sys.modules.pop("index", None)
    module = importlib.import_module("index")
    # The real module, whatever another test in this suite left in sys.modules.
    monkeypatch.setattr(module, "tracking_pages", tracking_pages)
    return module


def _response_for(mod, item, s3):
    table = MagicMock()
    table.get_item.return_value = {"Item": item}
    resource = MagicMock()
    resource.Table.return_value = table
    with (
        patch.object(mod, "dynamodb", resource),
        patch.object(tracking_pages, "_default_s3_client", return_value=s3),
    ):
        return mod.build_document_response(KEY)


@pytest.mark.unit
def test_pages_stored_in_s3_are_returned(mod):
    s3 = MagicMock()
    s3.get_object.return_value = {"Body": io.BytesIO(json.dumps(PAGES).encode())}
    item = {
        "ObjectKey": KEY,
        "PageCount": Decimal(2),
        "PagesUri": f"s3://out/{KEY}/tracking/pages-abc.json",
    }

    response = _response_for(mod, item, s3)

    assert response["Pages"] == PAGES
    s3.get_object.assert_called_once_with(
        Bucket="out", Key=f"{KEY}/tracking/pages-abc.json"
    )


@pytest.mark.unit
def test_inline_pages_are_returned_without_an_s3_read(mod):
    s3 = MagicMock()
    item = {"ObjectKey": KEY, "Pages": [{"Id": Decimal(1), "Class": "W2"}]}

    response = _response_for(mod, item, s3)

    assert response["Pages"] == [{"Id": 1, "Class": "W2"}]
    s3.get_object.assert_not_called()
