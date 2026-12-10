# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""How a document's page list (#2439) and review history are stored on its items.

Both grow with the document, and both are stored inline while they fit and as
gzip-compressed JSON when they do not. The page list is described in the first
block comment below, the review history (``HITLReviewHistory``) in the second.
Every reader of a whole tracking item expands both with ``expand_stored_item``.

This module imports nothing outside the standard library, so a Lambda whose
tests replace ``idp_common`` with a stub can load this file by path, as they load
``config_scope.py``, the API dispatcher can import it without loading the
document service, and a resolver with no idp_common layer can ship a verbatim
copy of it. Shortening reasons is the one step that needs the library's elision
helpers, so the writer supplies it: ``pack_pages`` takes it as
``shorten_reasons``, and the document service passes
``idp_common.models.shorten_class_reasons``.
"""

import base64
import gzip
import json
import logging
from decimal import Decimal
from typing import Any, Callable, Dict, List, Mapping, Optional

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
#    middle (``shorten_class_reasons`` in ``idp_common.models``, which the writer
#    passes to ``pack_pages``) to the largest of ``_CLASS_REASON_STORAGE_CAPS``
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
#: results, failed-attempt metering, list keys and test-run markers. The review
#: history is held to ``REVIEW_HISTORY_MAX_BYTES`` of it (see below); the rest is
#: a judgement rather than a measurement.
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


def _compress_list(values: List[Any]) -> str:
    """A list as a compressed attribute stores it: base64 of gzip of its JSON."""
    payload = json.dumps(values, default=_json_number, separators=(",", ":"))
    # mtime=0 keeps the gzip header free of the write time, so the same list
    # always encodes to the same value and an unchanged list is an unchanged write.
    compressed = gzip.compress(payload.encode("utf-8"), mtime=0)
    return base64.b64encode(compressed).decode("ascii")


def _decompress_list(encoded: Any, what: str) -> List[Any]:
    """The list ``_compress_list`` encoded, numbers as Decimal.

    Numbers come back as ``Decimal`` so an expanded item has the same types as
    one read with an inline list, and every reader converts it the way it
    already converts the rest of the item.
    """
    raw = base64.b64decode(bytes(encoded) if not isinstance(encoded, str) else encoded)
    values = json.loads(
        gzip.decompress(raw).decode("utf-8"), parse_float=Decimal, parse_int=Decimal
    )
    if not isinstance(values, list):
        raise ValueError(f"the stored {what} is not a list")
    return values


def compress_pages(pages_data: List[Dict[str, Any]]) -> str:
    """The page list as ``PAGES_COMPRESSED_ATTRIBUTE`` stores it."""
    return _compress_list(pages_data)


def decompress_pages(encoded: Any) -> List[Dict[str, Any]]:
    """The page list from ``PAGES_COMPRESSED_ATTRIBUTE``, numbers as Decimal."""
    return _decompress_list(encoded, "page list")


def pack_pages(
    pages_data: List[Dict[str, Any]],
    *,
    shorten_reasons: Callable[[List[Dict[str, Any]], int], List[Dict[str, Any]]],
    budget: int = _MAX_STORED_PAGES_BYTES,
    document_key: Optional[str] = None,
) -> Dict[str, Any]:
    """The attributes that store ``pages_data`` on an item, in the form that fits.

    Returns ``{"Pages": [...]}`` when the list fits ``budget`` inline, and
    otherwise ``{"PagesCompressed": "..."}``, with the reasons shortened when the
    compressed list does not fit either. See the block comment above for the
    three forms.

    ``shorten_reasons(pages_data, cap)`` returns a copy of the list with each
    page's ``ClassReason`` bounded to ``cap`` bytes. It is a parameter rather
    than an import so that this module needs nothing outside the standard
    library (see the module docstring); the document service passes
    ``idp_common.models.shorten_class_reasons``.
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
        encoded = compress_pages(shorten_reasons(pages_data, cap))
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


# ---------------------------------------------------------------------------
# Where a document's review history is stored on its tracking item.
#
# Every finished section review, Skip All Reviews and superseded review appends
# an entry to ``HITLReviewHistory``, and nothing ever removed one, so a document
# with many sections reviewed many times could push its item past the ceiling.
# The review write then failed and the reviewer's change was lost: the failure
# #2439 fixed for the page list, by another attribute. Measured with the entry
# shapes the writers build (about 180 bytes for a section review), a 20-page
# document crossed the ceiling at about 2,000 entries and a 2,000-page document
# split into 1,000 sections at about 1,000, its first review.
#
# Appends stay what they were: ``list_append`` on ``HITLReviewHistory``, done by
# DynamoDB, so two reviewers finishing sections at once cannot lose an entry.
# After each one the writer reads the item the append returned and, when the
# history no longer fits its budget, folds it (``plan_review_history_fit``):
#
# 1. Inline, as ``HITLReviewHistory``, for as long as the history, inline and
#    compressed together, is within ``REVIEW_HISTORY_MAX_BYTES``. That bound sits
#    inside the page-list writer's ``UNWRITTEN_ATTRIBUTES_RESERVE``, so the two
#    bounds compose: a whole-document write sized against the reserve still fits
#    beside the history. The budget is smaller when the rest of the item leaves
#    less room.
# 2. Folded: the whole history, oldest first, gzip-compressed into the string
#    attribute ``HITLReviewHistoryCompressed``, and ``HITLReviewHistory`` removed.
#    Later appends start a new inline list, so the full history is the
#    compressed entries followed by the inline ones (``stored_review_history``).
#    The fold is conditional on neither attribute having changed since the item
#    was read, so a concurrent append is never folded away; a fold that loses
#    that race is retried from a fresh read.
# 3. Elided, when even the compressed history exceeds ``_REVIEW_HISTORY_FOLD_TARGET``:
#    entries are removed, oldest first, until it is within
#    ``_REVIEW_HISTORY_ELIDE_TARGET``, and replaced by ONE marker entry at the
#    head of the list (``action: review_history_elided``) that counts them and
#    gives the span of their times. Entries carrying a ``historyId`` go first,
#    because the document history records its own entry for each of those (best
#    effort, after the review is written) and shows that; entries without one go
#    only once those are exhausted, and the
#    marker counts them separately (``elidedUnmirrored``) so the document history
#    can say that some of its records are gone. The writer logs a warning naming
#    the counts. Measured at 37 to 57 bytes per compressed entry (uniform to
#    varied entries), elision starts after roughly 420 to 600 entries, and the
#    first entries it removes are ones the document history also holds.
#
# An item written by an earlier release has only the inline list, which reads as
# before. A writer from an earlier release appends inline beside a compressed
# history it does not know about; its entries are still the newest, which is the
# order ``stored_review_history`` reads them in.
# ---------------------------------------------------------------------------

#: The inline review history's attribute, the target of every append.
REVIEW_HISTORY_ATTRIBUTE = "HITLReviewHistory"
#: The folded review history's attribute: base64 of gzip of the entries' JSON.
REVIEW_HISTORY_COMPRESSED_ATTRIBUTE = "HITLReviewHistoryCompressed"
#: Both stored forms, read together and cleared together.
REVIEW_HISTORY_STORED_ATTRIBUTES = (
    REVIEW_HISTORY_ATTRIBUTE,
    REVIEW_HISTORY_COMPRESSED_ATTRIBUTE,
)

#: The most the review history may take on the item, inline and compressed
#: together. Within ``UNWRITTEN_ATTRIBUTES_RESERVE`` on purpose (see above).
REVIEW_HISTORY_MAX_BYTES = 32_000

#: The most a fold leaves compressed, so the next appends have room inline
#: (``REVIEW_HISTORY_MAX_BYTES`` less this, about 40 section reviews) before the
#: next fold.
_REVIEW_HISTORY_FOLD_TARGET = 24_000

#: Where elision stops, below ``_REVIEW_HISTORY_FOLD_TARGET`` so that a fold
#: after it has room to compress a few hundred more entries before eliding again.
_REVIEW_HISTORY_ELIDE_TARGET = 16_000

#: The ``action`` of the marker entry that stands for the elided entries.
REVIEW_HISTORY_ELIDED_ACTION = "review_history_elided"

#: Tries of a fold that keeps losing the race with a concurrent append.
_REVIEW_HISTORY_FIT_ATTEMPTS = 3


def stored_review_history(item: Mapping[str, Any]) -> List[Any]:
    """An item's whole review history: the folded entries, then the inline ones.

    An unreadable compressed history is logged and read as no folded entries
    rather than failing the read of the whole item; the inline entries still
    read.
    """
    inline = list(item.get(REVIEW_HISTORY_ATTRIBUTE) or [])
    encoded = item.get(REVIEW_HISTORY_COMPRESSED_ATTRIBUTE)
    if not encoded:
        return inline
    try:
        folded = _decompress_list(encoded, "review history")
    except Exception as e:  # noqa: BLE001 - a corrupt history must not fail the read
        logger.error(
            "Could not read the compressed review history of %s: %s",
            item.get("ObjectKey") or item.get("PK"),
            e,
        )
        folded = []
    return folded + inline


def expand_stored_review_history(item: Any) -> Any:
    """``item`` with a folded review history expanded back into ``HITLReviewHistory``.

    The same object when nothing is folded, as ``expand_stored_pages`` does.
    """
    if not isinstance(item, Mapping) or REVIEW_HISTORY_COMPRESSED_ATTRIBUTE not in item:
        return item
    expanded = {
        k: v for k, v in item.items() if k != REVIEW_HISTORY_COMPRESSED_ATTRIBUTE
    }
    expanded[REVIEW_HISTORY_ATTRIBUTE] = stored_review_history(item)
    return expanded


def expand_stored_item(item: Any) -> Any:
    """``item`` with its page list and its review history both expanded.

    For every reader that hands a whole tracking item on as it was read (an API
    response, an agent tool), so its consumer sees ``Pages`` and
    ``HITLReviewHistory`` whichever form the writers chose.
    """
    return expand_stored_review_history(expand_stored_pages(item))


def _entry_time(entry: Any) -> str:
    if not isinstance(entry, Mapping):
        return ""
    value = entry.get("reviewedAt") or entry.get("timestamp")
    return value if isinstance(value, str) else ""


def _elided_marker(previous: Optional[Mapping[str, Any]], dropped: List[Any]) -> Dict:
    """The marker standing for ``dropped`` and whatever ``previous`` stood for."""
    previous = previous or {}
    times = [t for t in (_entry_time(e) for e in dropped) if t]
    times += [
        t
        for t in (previous.get("elidedFrom"), previous.get("elidedThrough"))
        if isinstance(t, str) and t
    ]
    unmirrored = sum(
        1 for e in dropped if not (isinstance(e, Mapping) and e.get("historyId"))
    )
    marker: Dict[str, Any] = {
        "action": REVIEW_HISTORY_ELIDED_ACTION,
        "elidedEntries": int(previous.get("elidedEntries") or 0) + len(dropped),
        "elidedUnmirrored": int(previous.get("elidedUnmirrored") or 0) + unmirrored,
    }
    if times:
        marker["elidedFrom"] = min(times)
        marker["elidedThrough"] = max(times)
        # Where the document history places the marker: after what it replaced.
        marker["timestamp"] = max(times)
    return marker


def _elide_review_history(
    entries: List[Any], target: int, document_key: Optional[str]
) -> str:
    """The compressed history with the fewest entries elided that fits ``target``.

    Entries with a ``historyId`` are elided first, oldest first, then the rest,
    oldest first (see the block comment above). The order of what is kept is
    unchanged. When even the marker alone does not fit, the marker alone is
    returned: the write then fails as it did before rather than this dropping
    the marker too.
    """
    previous = None
    if (
        entries
        and isinstance(entries[0], Mapping)
        and entries[0].get("action") == REVIEW_HISTORY_ELIDED_ACTION
    ):
        previous, entries = entries[0], entries[1:]
    order = [
        i
        for i, e in enumerate(entries)
        if isinstance(e, Mapping) and e.get("historyId")
    ]
    mirrored = set(order)
    order += [i for i in range(len(entries)) if i not in mirrored]

    def encode(count: int) -> str:
        dropped = set(order[:count])
        kept = [e for i, e in enumerate(entries) if i not in dropped]
        marker = _elided_marker(previous, [entries[i] for i in order[:count]])
        return _compress_list([marker, *kept])

    # The smallest count that fits. The size falls as the count grows, though
    # not strictly, so the search's answer is checked and stepped past if needed.
    low, high = min(1, len(entries)), len(entries)
    while low < high:
        middle = (low + high) // 2
        if len(encode(middle)) <= target:
            high = middle
        else:
            low = middle + 1
    count = low
    encoded = encode(count)
    while len(encoded) > target and count < len(entries):
        count += 1
        encoded = encode(count)
    logger.warning(
        "Elided %d review history entries of %s, oldest first among those with a "
        "document history entry and then among the rest (%d of them had none), so "
        "its history fits the tracking item",
        count,
        document_key,
        sum(1 for i in order[:count] if i not in mirrored),
    )
    return encoded


def _compressed_review_history(
    entries: List[Any], budget: int, document_key: Optional[str]
) -> str:
    """The history compressed into at most ``budget`` bytes, elided if it must be."""
    target = max(
        0,
        min(_REVIEW_HISTORY_FOLD_TARGET, budget)
        - len(REVIEW_HISTORY_COMPRESSED_ATTRIBUTE),
    )
    encoded = _compress_list(entries)
    if len(encoded) <= target:
        return encoded
    return _elide_review_history(
        entries, min(_REVIEW_HISTORY_ELIDE_TARGET, target), document_key
    )


def review_history_budget(other_bytes: int) -> int:
    """What the review history may take beside ``other_bytes`` of other attributes."""
    return max(0, min(REVIEW_HISTORY_MAX_BYTES, DYNAMODB_ITEM_LIMIT - other_bytes))


def pack_review_history(
    entries: List[Any], *, other_bytes: int, document_key: Optional[str] = None
) -> Dict[str, Any]:
    """The attributes that store ``entries`` on an item written whole.

    ``{"HITLReviewHistory": [...]}`` when the history fits its budget inline,
    and otherwise ``{"HITLReviewHistoryCompressed": "..."}``, elided if even that
    does not fit. ``other_bytes`` is the size of the rest of the item.
    """
    budget = review_history_budget(other_bytes)
    if updated_attributes_size({REVIEW_HISTORY_ATTRIBUTE: entries}) <= budget:
        return {REVIEW_HISTORY_ATTRIBUTE: entries}
    return {
        REVIEW_HISTORY_COMPRESSED_ATTRIBUTE: _compressed_review_history(
            entries, budget, document_key
        )
    }


def plan_review_history_fit(
    item: Mapping[str, Any], *, pending_bytes: int = 0, force: bool = False
) -> Optional[Dict[str, Any]]:
    """The update that folds ``item``'s review history, or ``None`` if it fits.

    ``item`` is the whole tracking item as read. ``pending_bytes`` is room to
    leave for a write not yet made (an append the item was too large for).
    ``force`` is for when DynamoDB has refused that write: its accounting is the
    authority, so the history is folded into at most half its present size even
    if this module's estimate says it fits. The answer is ``update_item`` keyword
    arguments without ``Key``, in the boto3 resource shape, conditioned on the
    history being unchanged since the read.
    """
    present = {k: item[k] for k in REVIEW_HISTORY_STORED_ATTRIBUTES if k in item}
    rest = {k: v for k, v in item.items() if k not in REVIEW_HISTORY_STORED_ATTRIBUTES}
    other_bytes = updated_attributes_size(rest) + pending_bytes
    budget = review_history_budget(other_bytes)
    history_bytes = updated_attributes_size(present)
    if force and history_bytes:
        if other_bytes >= DYNAMODB_ITEM_LIMIT:
            # The rest of the item and the refused write fill it without the
            # history: no fold can make room, so the history is left whole and
            # the retry reports the refusal rather than this eliding everything.
            return None
        budget = min(budget, history_bytes // 2)
    elif history_bytes <= budget:
        return None
    document_key = item.get("ObjectKey") or item.get("PK")
    entries = stored_review_history(item)
    encoded = _compressed_review_history(entries, budget, document_key)
    names = {"#h": REVIEW_HISTORY_ATTRIBUTE, "#c": REVIEW_HISTORY_COMPRESSED_ATTRIBUTE}
    values: Dict[str, Any] = {":c": encoded}
    conditions = []
    if REVIEW_HISTORY_ATTRIBUTE in item:
        inline = list(item[REVIEW_HISTORY_ATTRIBUTE] or [])
        conditions.append("size(#h) = :n")
        values[":n"] = len(inline)
        # The count alone would accept a list replaced by as many other entries
        # (the history cleared and appended to again since the read), so the last
        # entry the read saw must still be where it was.
        last = inline[-1] if inline and isinstance(inline[-1], Mapping) else {}
        for field in ("historyId", "reviewedAt", "timestamp"):
            if isinstance(last.get(field), str) and last[field]:
                conditions.append(f"#h[{len(inline) - 1}].#k = :last")
                names["#k"] = field
                values[":last"] = last[field]
                break
    else:
        conditions.append("attribute_not_exists(#h)")
    if REVIEW_HISTORY_COMPRESSED_ATTRIBUTE in item:
        conditions.append("#c = :old")
        values[":old"] = item[REVIEW_HISTORY_COMPRESSED_ATTRIBUTE]
    else:
        conditions.append("attribute_not_exists(#c)")
    logger.info(
        "Folding the review history of %s: %d entries, %d bytes compressed",
        document_key,
        len(entries),
        len(encoded),
    )
    return {
        "UpdateExpression": "SET #c = :c"
        + (" REMOVE #h" if REVIEW_HISTORY_ATTRIBUTE in item else ""),
        "ConditionExpression": " AND ".join(conditions),
        "ExpressionAttributeNames": names,
        "ExpressionAttributeValues": values,
    }


def _error_code(error: Exception) -> str:
    response = getattr(error, "response", None)
    if isinstance(response, Mapping):
        return str((response.get("Error") or {}).get("Code") or "")
    return str(getattr(error, "error_code", "") or "")


def is_item_size_error(error: Exception) -> bool:
    """Whether DynamoDB refused a write because the item would exceed its limit."""
    return _error_code(error) == "ValidationException" and (
        "maximum allowed size" in str(error)
    )


def fit_review_history(
    table: Any,
    key: Mapping[str, Any],
    item: Optional[Mapping[str, Any]] = None,
    *,
    pending_bytes: int = 0,
    force: bool = False,
) -> None:
    """Fold the review history of the item at ``key`` if it no longer fits.

    ``table`` is a boto3 ``Table`` resource. ``item`` is the item as an append
    returned it (``ReturnValues="ALL_NEW"``); without it, or after a fold lost
    the race with a concurrent append, the item is read again, consistently.
    ``pending_bytes`` and ``force`` are ``plan_review_history_fit``'s. Never
    raises: after an append the entries are already stored and a fold that
    cannot be made now is made after the next one, and before a retried append
    the retry reports the refusal itself.
    """
    for _ in range(_REVIEW_HISTORY_FIT_ATTEMPTS):
        try:
            if item is None:
                item = table.get_item(Key=dict(key), ConsistentRead=True).get("Item")
            if not item:
                return
            plan = plan_review_history_fit(
                item, pending_bytes=pending_bytes, force=force
            )
            if plan is None:
                return
            table.update_item(Key=dict(key), **plan)
            return
        except Exception as e:  # noqa: BLE001 - see the docstring
            if _error_code(e) != "ConditionalCheckFailedException":
                logger.warning("Could not fold the review history of %s: %s", key, e)
                return
            item = None
    logger.warning(
        "Did not fold the review history of %s: concurrent appends kept changing it",
        key,
    )


def append_review_history_entries(
    table: Any, update: Mapping[str, Any]
) -> Dict[str, Any]:
    """Run ``update``, which appends to the review history, then fit the history.

    ``update`` is the keyword arguments, with ``Key``, of the boto3
    ``Table.update_item`` that appends the new entries with ``list_append``, over
    ``if_not_exists``: a fold removes the inline list, so the retry below appends
    to an attribute that may no longer exist. If
    DynamoDB refuses it because the item would exceed its limit, the history is
    folded, leaving room for everything the update sets, and the update is made
    once more, so the reviewer's change is written rather than lost. Any other
    error, and a second refusal, propagate as before. Returns the response.
    """
    key = update["Key"]
    kwargs = {**update, "ReturnValues": "ALL_NEW"}
    try:
        response = table.update_item(**kwargs)
    except Exception as e:
        if not is_item_size_error(e):
            raise
        logger.warning(
            "The tracking item %s has no room for a review history append; "
            "folding its history and writing again",
            key,
        )
        fit_review_history(
            table,
            key,
            pending_bytes=updated_attributes_size(
                update.get("ExpressionAttributeValues") or {}
            ),
            force=True,
        )
        response = table.update_item(**kwargs)
    fit_review_history(table, key, response.get("Attributes"))
    return response
