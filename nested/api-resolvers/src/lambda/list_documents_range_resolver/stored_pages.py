# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""How a document's page list is stored on its tracking and run items (#2439).

Reading a stored list needs only the standard library, so a Lambda whose tests
replace ``idp_common`` with a stub can load this file by path, as they load
``config_scope.py``, and the API dispatcher can import it without loading the
document service. Shortening reasons, which only the writer does, imports
``idp_common.models`` when it runs.
"""

import base64
import gzip
import json
import logging
from decimal import Decimal
from typing import Any, Dict, List, Mapping, Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Where a document's page list is stored on its tracking (and run) item.
#
# The list has one entry per page and every whole-document write replaces it.
# Inline and uncapped it pushed the item past DynamoDB's 409,600-byte ceiling at a few
# hundred pages once classification had added each page's reason — the write
# raised and the document failed at classification (GitHub #2439). How many pages
# that takes depends on how long the model's reasons are, not on a fixed count.
#
# So the list is written in the first of three forms that fits its budget: what
# the rest of the write leaves under the ceiling (``page_list_budget``), and never
# more than ``_MAX_STORED_PAGES_BYTES``. The rest matters because the list is not
# the only attribute that grows with the page count: ``Sections`` holds one entry
# per section, each with its page ids, so a packet split into many short sections
# can carry a ``Sections`` list as large as the page list. This bounds the page
# list only. A ``Sections`` list that alone approaches the ceiling still fails the
# write, as it did before.
#
# 1. Inline, as ``Pages``, exactly as before, for every list within the budget.
#    A list between the budget and the old ceiling, which used to be written
#    inline, now takes the second form; its readers see the same pages.
# 2. Compressed, as ``PagesCompressed``: the same list as gzip-compressed JSON,
#    base64-encoded into a STRING attribute. This is the mechanism large
#    configurations already use (``ConfigurationManager._compress_item``), kept
#    as a string rather than a Binary so that a reader not yet taught to expand it
#    still serialises the item instead of failing on a ``Binary`` value. Every
#    reader in this repository expands it with ``expand_stored_pages``.
# 3. Compressed, with each page's classification reason shortened from the
#    middle (``_elide_middle``) to the largest of ``_CLASS_REASON_STORAGE_CAPS``
#    that fits. Nothing else on a page is touched: its class, confidence,
#    boundary and every location stay, so viewing, reprocessing and chat keep
#    working. A shortened reason carries the elision marker (``… [N bytes
#    elided] …``) in its own text, so it stays recognisable on every later read
#    and rewrite, and the writer logs a warning naming the cap. At the last cap,
#    0, a reason is replaced by the marker alone rather than removed, so a page
#    whose reason was not stored never reads as a page that had none.
#
# The writers never leave both forms on one item: a write in one form REMOVEs
# the other (``update_document``), and a run item is written whole once. An item
# can still carry both if a writer from before this change rewrote it inline
# (a rollback, or a Lambda still running the earlier release), and then the
# inline list is the newer one, so readers prefer it (``stored_pages``).
# ---------------------------------------------------------------------------

#: The inline page list's attribute.
PAGES_ATTRIBUTE = "Pages"
#: The compressed page list's attribute: base64 of gzip of the list's JSON.
PAGES_COMPRESSED_ATTRIBUTE = "PagesCompressed"
#: Both stored forms, so a write in one can REMOVE the other.
PAGES_STORED_ATTRIBUTES = (PAGES_ATTRIBUTE, PAGES_COMPRESSED_ATTRIBUTE)

#: DynamoDB's item size limit, in its own size accounting.
DYNAMODB_ITEM_LIMIT = 409_600

#: The most the page list may take on one item, whatever the rest leaves: about
#: half of the ceiling. A list within it, on an item whose other attributes leave
#: room, is stored inline exactly as before this bound existed.
_MAX_STORED_PAGES_BYTES = 200_000

#: Held back from the tracking item's budget for the attributes a whole-document
#: update does not rewrite, and so cannot measure: the review history and
#: results, failed-attempt metering, list keys and test-run markers. A margin,
#: not a bound: it is a judgement rather than a measurement, and the review
#: history (``HITLReviewHistory``) is appended to without a cap, so a heavily
#: reviewed document can still outgrow it.
UNWRITTEN_ATTRIBUTES_RESERVE = 40_000

#: Per-page reason caps tried, largest first, when even the compressed list does
#: not fit. A reason of 1,024 bytes is several sentences; 0 keeps only the
#: elision marker and is the last resort.
_CLASS_REASON_STORAGE_CAPS = (1024, 512, 256, 128, 64, 0)


def dynamodb_attribute_size(value: Any) -> int:
    """The size DynamoDB counts against its item limit for one attribute VALUE.

    Follows DynamoDB's published accounting: a string is its UTF-8 length, a
    binary its byte length, a number one byte per two significant digits plus
    one, a boolean or null one byte, and a list or map three bytes plus one per
    element plus its elements (and, for a map, its keys). It rounds up wherever
    the published rule is approximate, so a value it accepts is one DynamoDB
    accepts.
    """
    if value is None or isinstance(value, bool):
        return 1
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, (bytes, bytearray)):
        return len(value)
    if isinstance(value, (int, float, Decimal)):
        digits = len(
            str(abs(Decimal(str(value))).normalize()).replace(".", "").lstrip("0")
        )
        return (max(digits, 1) + 1) // 2 + 1
    if isinstance(value, Mapping):
        return (
            3
            + len(value)
            + sum(
                len(str(key).encode("utf-8")) + dynamodb_attribute_size(item)
                for key, item in value.items()
            )
        )
    if isinstance(value, (list, tuple, set, frozenset)):
        return 3 + len(value) + sum(dynamodb_attribute_size(item) for item in value)
    # Anything else (a boto3 Binary) is measured by its bytes.
    return len(bytes(value))


def updated_attributes_size(values: Mapping[str, Any]) -> int:
    """The size of the attributes a write sets, each counted with its key.

    ``values`` is an item, or an update's ``ExpressionAttributeValues``, whose
    ``:Name`` keys are about as long as the attribute names they set.
    """
    return sum(
        len(str(key).encode("utf-8")) + dynamodb_attribute_size(value)
        for key, value in values.items()
    )


def page_list_budget(other_bytes: int, *, reserve: int) -> int:
    """What the page list may take beside ``other_bytes`` of other attributes.

    The ceiling less the rest of the write and ``reserve``, and never more than
    ``_MAX_STORED_PAGES_BYTES``. It can be zero, when the rest alone fills the
    item; the list is then shortened as far as it goes, and the write fails as it
    did before rather than this module dropping pages.
    """
    return max(
        0, min(_MAX_STORED_PAGES_BYTES, DYNAMODB_ITEM_LIMIT - other_bytes - reserve)
    )


def _json_number(value: Any) -> Any:
    """``json.dumps`` default: a DynamoDB Decimal as the JSON number it is."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


def compress_pages(pages_data: List[Dict[str, Any]]) -> str:
    """The page list as ``PAGES_COMPRESSED_ATTRIBUTE`` stores it."""
    payload = json.dumps(pages_data, default=_json_number, separators=(",", ":"))
    # mtime=0 keeps the gzip header free of the write time, so the same list
    # always encodes to the same value and an unchanged list is an unchanged write.
    compressed = gzip.compress(payload.encode("utf-8"), mtime=0)
    return base64.b64encode(compressed).decode("ascii")


def decompress_pages(encoded: Any) -> List[Dict[str, Any]]:
    """The page list from ``PAGES_COMPRESSED_ATTRIBUTE``, numbers as Decimal.

    Numbers come back as ``Decimal`` so an expanded item has the same types as
    one read with an inline list, and every reader converts it the way it
    already converts the rest of the item.
    """
    raw = base64.b64decode(bytes(encoded) if not isinstance(encoded, str) else encoded)
    pages = json.loads(
        gzip.decompress(raw).decode("utf-8"), parse_float=Decimal, parse_int=Decimal
    )
    if not isinstance(pages, list):
        raise ValueError("the stored page list is not a list")
    return pages


def _with_reasons_capped(
    pages_data: List[Dict[str, Any]], cap: int
) -> List[Dict[str, Any]]:
    # Imported here so that reading a stored list needs nothing outside the
    # standard library (see the module docstring); only the writer shortens.
    from idp_common.models import (
        _ELISION_MARKER_PREFIX,
        _ELISION_MARKER_SUFFIX,
        _elide_middle,
    )

    capped = []
    for page in pages_data:
        reason = page.get("ClassReason")
        if not reason:
            capped.append(page)
            continue
        page = dict(page)
        if cap <= 0:
            page["ClassReason"] = (
                f"{_ELISION_MARKER_PREFIX}{len(reason.encode('utf-8'))} bytes"
                f"{_ELISION_MARKER_SUFFIX}"
            )
        else:
            page["ClassReason"] = _elide_middle(reason, cap, cap // 4)
        capped.append(page)
    return capped


def pack_pages(
    pages_data: List[Dict[str, Any]],
    *,
    budget: int = _MAX_STORED_PAGES_BYTES,
    document_key: Optional[str] = None,
) -> Dict[str, Any]:
    """The attributes that store ``pages_data`` on an item, in the form that fits.

    Returns ``{"Pages": [...]}`` when the list fits ``budget`` inline, and
    otherwise ``{"PagesCompressed": "..."}``, with the reasons shortened when the
    compressed list does not fit either. See the block comment above for the
    three forms.
    """
    if dynamodb_attribute_size(pages_data) <= budget:
        return {PAGES_ATTRIBUTE: pages_data}
    encoded = compress_pages(pages_data)
    if len(encoded) <= budget:
        logger.info(
            "Storing the page list of %s compressed: %d pages, %d bytes",
            document_key,
            len(pages_data),
            len(encoded),
        )
        return {PAGES_COMPRESSED_ATTRIBUTE: encoded}
    cap = 0
    for cap in _CLASS_REASON_STORAGE_CAPS:
        encoded = compress_pages(_with_reasons_capped(pages_data, cap))
        if len(encoded) <= budget:
            break
    else:
        # Even with every reason reduced to its marker the list does not fit.
        # Write it anyway: DynamoDB refuses the item with its own error, which is
        # what happened before, rather than this writer dropping pages.
        logger.error(
            "The page list of %s does not fit the tracking item even with every "
            "classification reason removed: %d pages, %d bytes compressed",
            document_key,
            len(pages_data),
            len(encoded),
        )
        return {PAGES_COMPRESSED_ATTRIBUTE: encoded}
    logger.warning(
        "Shortened the stored classification reasons of %s to %d bytes per page so "
        "its %d-page list fits the tracking item; the rest of each reason is not "
        "stored",
        document_key,
        cap,
        len(pages_data),
    )
    return {PAGES_COMPRESSED_ATTRIBUTE: encoded}


def stored_pages(item: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """An item's page list, whichever form it was stored in.

    The inline list wins when an item carries both, because only a writer from
    before the compressed form existed can leave both, by rewriting the inline
    list beside a compressed one it does not know about. An unreadable
    compressed list is logged and read as no pages rather than failing the read
    of the whole item.
    """
    inline = item.get(PAGES_ATTRIBUTE)
    if inline:
        return list(inline)
    encoded = item.get(PAGES_COMPRESSED_ATTRIBUTE)
    if encoded:
        try:
            return decompress_pages(encoded)
        except Exception as e:  # noqa: BLE001 - a corrupt list must not fail the read
            logger.error(
                "Could not read the compressed page list of %s: %s",
                item.get("ObjectKey") or item.get("PK"),
                e,
            )
            return []
    return list(item.get(PAGES_ATTRIBUTE) or [])


def expand_stored_pages(item: Any) -> Any:
    """``item`` with a compressed page list expanded back into ``Pages``.

    For every reader that hands a tracking or run item on as it was read — an
    API response, an agent tool — so its consumer sees ``Pages`` whichever form
    the writer chose. An item without a compressed list is returned unchanged
    (the same object), so this costs nothing for the documents that fit inline.
    """
    if not isinstance(item, Mapping) or PAGES_COMPRESSED_ATTRIBUTE not in item:
        return item
    # Both forms present: the inline one is the newer (see ``stored_pages``), and
    # the compressed one is dropped from the answer either way.
    expanded = {k: v for k, v in item.items() if k != PAGES_COMPRESSED_ATTRIBUTE}
    expanded[PAGES_ATTRIBUTE] = stored_pages(item)
    return expanded
