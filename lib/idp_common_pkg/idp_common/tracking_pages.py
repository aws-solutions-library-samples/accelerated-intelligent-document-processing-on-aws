# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Where a document's page list is stored: in the tracking item, or in S3.

The tracking item carries one ``Pages`` entry per page, and a DynamoDB item has
a 409,600-byte ceiling shared with everything else in it (sections, alerts,
metering). The size of the list follows what the pipeline writes per page (the
classification reason in particular), so a document of a few hundred pages can
exceed the ceiling, and the write that carries the list then fails (#2439).

A list larger than ``MAX_INLINE_PAGES_BYTES`` is written to S3 as JSON instead,
and the item stores its location in ``PagesUri``. A smaller list stays inline in
``Pages``, exactly as before. An item carries one or the other, never both: the
writers set one and remove the other in the same update.

Two locations, both under the document's output prefix:

- the live document's list, ``<key>/tracking/pages-<content hash>.json``. The key
  is content-addressed so the pointer changes atomically with the item: a
  conditional update that is refused leaves the item pointing at the list it had.
- a run (version-history) record's own copy, ``<key>/runs/<run id>/pages.json``,
  so a past version keeps the pages it finished with.

Every reader of the item goes through ``load_item_pages`` or
``hydrate_item_pages``. Reading ``item["Pages"]`` directly returns nothing for a
document whose list is in S3.

This module imports only the standard library and
``idp_common.document_versions`` (standard library only), and ``boto3`` on first
use, so a Lambda that reads the tracking item without the rest of ``idp_common``
can use it.
"""

import hashlib
import json
import logging
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from idp_common.document_versions import runs_prefix, tracking_prefix

logger = logging.getLogger(__name__)

#: The item attribute holding the inline list.
PAGES_ATTRIBUTE = "Pages"
#: The item attribute holding the S3 location of a list too large to inline.
PAGES_URI_ATTRIBUTE = "PagesUri"

#: The largest page list, in bytes of its JSON form, that is stored in the item.
#: About half the 409,600-byte item ceiling: the rest of the item (sections with
#: their capped alert lists, processing issues, metering) shares that ceiling,
#: and the JSON form is a close upper estimate of the list's DynamoDB size, not
#: an exact one.
MAX_INLINE_PAGES_BYTES = 200_000


#: Set on a document object read from an item whose list is in S3 by a reader
#: that did not follow the location (a listing, or a service built not to use
#: S3): the location that was not read. See ``pages_not_loaded``.
_PAGES_NOT_LOADED = "_pages_not_loaded_uri"


def mark_pages_not_loaded(document: Any, uri: str) -> None:
    """Record that ``document`` was read without the page list stored at ``uri``."""
    setattr(document, _PAGES_NOT_LOADED, uri)


def pages_not_loaded(document: Any) -> Optional[str]:
    """The location of a page list ``document`` has but was read without.

    ``None`` for a document that has its pages, or has none to have. A document
    this answers for is complete in every other respect and safe to read a
    status from or to write back (a write with no pages leaves the stored list
    alone), but it must not be handed on as the whole document: a run started
    from it would start with no pages.
    """
    if getattr(document, "pages", None):
        return None
    return getattr(document, _PAGES_NOT_LOADED, None)


class PagesLocationError(ValueError):
    """A ``PagesUri`` that does not name an object under the document's prefix."""


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


def serialize_pages(pages: List[Dict[str, Any]]) -> bytes:
    """The JSON form of a page list, as stored in S3 and as measured for size.

    Deterministic (sorted keys, no whitespace), so the same list always has the
    same bytes and therefore the same content-addressed key.
    """
    return json.dumps(
        pages, default=_json_default, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def exceeds_inline_limit(body: bytes) -> bool:
    """Whether a serialized page list is too large to store in the item."""
    return len(body) > MAX_INLINE_PAGES_BYTES


def live_pages_key(input_key: str, body: bytes) -> str:
    """The content-addressed key of the live document's page list."""
    digest = hashlib.sha256(body).hexdigest()[:32]
    return f"{tracking_prefix(input_key)}pages-{digest}.json"


def run_pages_key(input_key: str, run_id: str) -> str:
    """The key of a run (version-history) record's own page list."""
    return f"{runs_prefix(input_key)}{run_id}/pages.json"


def split_s3_uri(uri: str) -> Tuple[str, str]:
    """``s3://bucket/key`` as ``(bucket, key)``; raises ``ValueError`` otherwise."""
    if not isinstance(uri, str) or not uri.startswith("s3://"):
        raise ValueError(f"Not an S3 URI: {uri!r}")
    bucket, _, key = uri[len("s3://") :].partition("/")
    if not bucket or not key:
        raise ValueError(f"Not an S3 URI: {uri!r}")
    return bucket, key


def bucket_of_pages(pages: List[Dict[str, Any]]) -> Optional[str]:
    """The bucket a page list's own artifacts are in, read from its URIs.

    A document rebuilt from the tracking item does not carry its output bucket,
    but every page names objects in it.
    """
    for page in pages:
        for field in ("TextUri", "ImageUri", "OcrPageDataUri"):
            try:
                return split_s3_uri(page.get(field) or "")[0]
            except ValueError:
                continue
    return None


def store_pages(s3_client: Any, bucket: str, key: str, body: bytes) -> str:
    """Write a serialized page list to S3 and return its ``s3://`` URI."""
    s3_client.put_object(
        Bucket=bucket, Key=key, Body=body, ContentType="application/json"
    )
    return f"s3://{bucket}/{key}"


def pages_object_exists(s3_client: Any, bucket: str, key: str) -> bool:
    """Whether a page list is already stored at ``key``.

    Any failure reads as "not known to exist", so the caller writes the object:
    S3 answers 403, not 404, for a missing key when the caller may not list the
    bucket, and a caller that cannot write then fails on the write itself.
    """
    try:
        s3_client.head_object(Bucket=bucket, Key=key)
    except Exception:  # noqa: BLE001 - see the docstring
        return False
    return True


def _is_missing_object(error: Exception) -> bool:
    response = getattr(error, "response", None)
    if not isinstance(response, dict):
        return False
    code = str((response.get("Error") or {}).get("Code") or "")
    return code in ("NoSuchKey", "404", "NotFound")


def load_pages(
    s3_client: Any, uri: str, *, object_key: Optional[str] = None
) -> List[Dict[str, Any]]:
    """Read a page list from the location a tracking or run item names.

    ``object_key`` is the document the item belongs to. When given, the location
    must be under that document's output prefix, so an item cannot direct a
    reader to another document's objects; ``PagesLocationError`` otherwise.

    An object that no longer exists reads as an empty list, with a warning: a
    reprocess from the beginning clears the document's outputs, this list among
    them, before the new run writes its own. Any other failure propagates, so a
    reader that lacks permission fails instead of answering with no pages.
    """
    bucket, key = split_s3_uri(uri)
    if object_key is not None and not key.startswith(f"{object_key.rstrip('/')}/"):
        raise PagesLocationError(
            f"Page list location {uri!r} is not under document {object_key!r}"
        )
    try:
        response = s3_client.get_object(Bucket=bucket, Key=key)
    except Exception as error:
        if _is_missing_object(error):
            logger.warning("Page list %s no longer exists; reading no pages", uri)
            return []
        raise
    pages = json.loads(response["Body"].read())
    return pages if isinstance(pages, list) else []


def _default_s3_client() -> Any:
    import boto3

    return boto3.client("s3")


def load_item_pages(
    item: Optional[Dict[str, Any]], s3_client: Any = None
) -> List[Dict[str, Any]]:
    """The page list of a tracking item or a run item, wherever it is stored.

    The inline ``Pages`` list when the item has one, otherwise the list at
    ``PagesUri``, otherwise an empty list. ``s3_client`` is created on demand, so
    an item with an inline list needs no S3 access at all.
    """
    if not item:
        return []
    inline = item.get(PAGES_ATTRIBUTE)
    if inline:
        return list(inline)
    uri = item.get(PAGES_URI_ATTRIBUTE)
    if not uri:
        return []
    return load_pages(
        s3_client or _default_s3_client(), uri, object_key=item.get("ObjectKey")
    )


def hydrate_item_pages(
    item: Optional[Dict[str, Any]], s3_client: Any = None
) -> Optional[Dict[str, Any]]:
    """A copy of ``item`` whose ``Pages`` holds the list, wherever it is stored.

    For readers that return the item itself (the document detail API, section
    review). An item with an inline list, or with no list, is returned unchanged.
    """
    if not item or item.get(PAGES_ATTRIBUTE) or not item.get(PAGES_URI_ATTRIBUTE):
        return item
    hydrated = dict(item)
    hydrated[PAGES_ATTRIBUTE] = load_item_pages(item, s3_client)
    return hydrated
