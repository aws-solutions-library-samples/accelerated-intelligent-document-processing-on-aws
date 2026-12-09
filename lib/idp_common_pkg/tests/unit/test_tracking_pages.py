# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``idp_common.tracking_pages``: where a tracking item's page list is read from."""

import io
import json
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from idp_common import tracking_pages

pytestmark = pytest.mark.unit

KEY = "packages/large.pdf"
URI = f"s3://out/{KEY}/tracking/pages-abc.json"
PAGES = [{"Id": 1, "Class": "W2", "TextUri": f"s3://out/{KEY}/pages/1/result.json"}]


def _s3(pages=PAGES):
    client = MagicMock()
    client.get_object.return_value = {"Body": io.BytesIO(json.dumps(pages).encode())}
    return client


def test_the_same_list_always_serializes_to_the_same_bytes_and_key():
    """The live document's key is derived from the bytes, so they must be stable."""
    one = [{"Id": 1, "ClassConfidence": Decimal("0.91"), "Class": "W2"}]
    other = [{"Class": "W2", "Id": 1, "ClassConfidence": 0.91}]

    assert tracking_pages.serialize_pages(one) == tracking_pages.serialize_pages(other)
    assert tracking_pages.live_pages_key(
        KEY, tracking_pages.serialize_pages(one)
    ) == tracking_pages.live_pages_key(KEY, tracking_pages.serialize_pages(other))


def test_a_changed_list_has_a_different_key():
    changed = [dict(PAGES[0], Class="1099")]

    assert tracking_pages.live_pages_key(
        KEY, tracking_pages.serialize_pages(PAGES)
    ) != tracking_pages.live_pages_key(KEY, tracking_pages.serialize_pages(changed))


def test_the_two_locations_are_under_the_documents_reserved_prefixes():
    body = tracking_pages.serialize_pages(PAGES)

    assert tracking_pages.live_pages_key(KEY, body).startswith(f"{KEY}/tracking/pages-")
    assert tracking_pages.run_pages_key(KEY, "run-1") == f"{KEY}/runs/run-1/pages.json"


def test_the_inline_limit_leaves_room_for_the_rest_of_the_item():
    assert tracking_pages.MAX_INLINE_PAGES_BYTES < 409_600 / 2
    assert not tracking_pages.exceeds_inline_limit(b"x" * 200_000)
    assert tracking_pages.exceeds_inline_limit(b"x" * 200_001)


def test_an_inline_list_is_returned_without_an_s3_client():
    item = {"ObjectKey": KEY, "Pages": PAGES, "PagesUri": URI}
    client = _s3()

    assert tracking_pages.load_item_pages(item, client) == PAGES
    client.get_object.assert_not_called()


def test_a_stored_list_is_read_from_the_items_location():
    client = _s3()

    assert tracking_pages.load_item_pages({"ObjectKey": KEY, "PagesUri": URI}, client)
    client.get_object.assert_called_once_with(
        Bucket="out", Key=f"{KEY}/tracking/pages-abc.json"
    )


def test_an_item_with_no_list_has_no_pages():
    assert tracking_pages.load_item_pages({"ObjectKey": KEY}, _s3()) == []
    assert tracking_pages.load_item_pages(None, _s3()) == []


def test_hydrating_fills_pages_and_leaves_the_item_it_was_given_alone():
    item = {"ObjectKey": KEY, "PagesUri": URI}

    hydrated = tracking_pages.hydrate_item_pages(item, _s3())

    assert hydrated["Pages"] == PAGES
    assert "Pages" not in item
    inline = {"ObjectKey": KEY, "Pages": PAGES}
    assert tracking_pages.hydrate_item_pages(inline, _s3()) is inline


def test_a_location_under_another_document_is_refused():
    item = {"ObjectKey": "packages/large.pdf.bak", "PagesUri": URI}

    with pytest.raises(tracking_pages.PagesLocationError):
        tracking_pages.load_item_pages(item, _s3())


def test_the_bucket_is_read_from_the_pages_own_artifacts():
    assert tracking_pages.bucket_of_pages(PAGES) == "out"
    assert tracking_pages.bucket_of_pages([{"Id": 1, "TextUri": ""}]) is None
