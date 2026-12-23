# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Look documents up by a caller-supplied attribute value (#1851).

Attributes (:mod:`idp_common.document_attributes`) are returned with a document's
results, but finding "every document with ``account_id = ACME-0042``" would
otherwise need a scan of the tracking table. This module makes it a query, for the
attribute keys an Admin chooses to index.

Design: sparse lookup items behind one generic index
----------------------------------------------------

For each indexed attribute value a document carries, one small **lookup item** is
written into the tracking table, beside the document's own item:

* ``PK = doc#<document key>``, ``SK = attr#<key>#<normalised value>`` — the same
  partition as the document item (``SK = none``) and its run items
  (``SK = run#...``), so deleting a document or re-syncing it on reprocess is one
  strongly consistent single-partition query;
* ``AttributeLookup = attr#<key>#<normalised value>``, the hash key of the one
  generic index :data:`LOOKUP_INDEX_NAME`, whose range key is ``PK``. Seen through
  the index, an entry is therefore ``(attr#<key>#<value>, doc#<document key>)``,
  and a lookup is one ``Query`` on it, for any indexed key. Only lookup items carry
  ``AttributeLookup``, so the index holds nothing else;
* the index projects ``KEYS_ONLY``: the document key is the range key, and a
  projection cannot be changed once an index exists, so it carries nothing that
  could later need to change. Everything else about a document is read from its
  own item.

Adding a key to the index needs no schema change, only a backfill
(:func:`backfill_lookups`) for documents ingested before it was indexed.

Value normalisation
-------------------

:func:`normalise_value` is the one definition, used by intake, by backfill and by
the lookup itself, so a value written and a value looked up always agree:

* every normalised value is **type-tagged**, so ``1``, ``"1"`` and ``true`` are
  three different values: ``s:<text>``, ``n:<number>``, ``b:true``/``b:false``;
* a string is Unicode **NFC**-normalised and otherwise kept exactly: case,
  whitespace and punctuation all count, as they do in the stored attribute;
* a number is written in one canonical form: an integer, or a float with an
  integral value, as its decimal integer (``1`` and ``1.0`` are the same value,
  which matches how DynamoDB returns a stored whole-valued float), and any other
  float by Python's shortest round-trip ``repr``;
* a **list** value indexes each distinct element as its own item, so a document
  tagged ``["a", "b"]`` is found by a lookup for ``"a"`` and by one for ``"b"``. A
  list is never looked up as a whole.

Bounds
------

* A normalised value longer than :data:`MAX_INDEXED_VALUE_BYTES` is not indexed (it
  must fit DynamoDB's 1024-byte sort-key limit with its prefix), and a lookup for
  one is refused rather than answered with nothing.
* At most :data:`MAX_LOOKUP_ITEMS_PER_DOCUMENT` lookup items per document, chosen
  deterministically (sorted key, then list order); the rest are not indexed.
* At most :data:`MAX_INDEXED_KEYS` indexed keys per stack.

Every skip is logged with counts and keys only. Attribute **values** are never
logged here: an account or claim number can be personal data.

Where the indexed keys are configured
-------------------------------------

The indexed keys are a **stack-wide** setting, held as one item in the
configuration table (:class:`IndexedKeysStore`), not a profile setting. The index
is one structure shared by every profile, and a lookup returns documents across
every profile the caller can see, so a per-profile setting would make a lookup
silently incomplete for documents processed under a profile that did not list the
key. It follows config prefix mappings (``idp_common.config.prefix_mappings``),
the comparable stack-wide intake setting: one item in the configuration table,
read with one strongly consistent ``GetItem`` per document at intake, and changed
only by an Admin. Its key does not begin with ``Config``, so no profile listing or
configuration scan reads it, and a release that does not know it simply ignores it.
Nothing is indexed by default.

Staleness
---------

Intake and reprocess re-sync a document's lookup items with
:func:`sync_document_lookups`: desired items are written first (refreshing their
TTL to the document's), then any other ``attr#`` item in the partition is deleted,
so there are never duplicates and a re-upload with different attributes leaves no
stale entry. When no key is indexed the sync is skipped entirely: intake then makes
only the one settings read, and writes and deletes nothing. A lookup also re-checks
each hit against the document's stored attributes (:func:`document_matches`), so a
lookup item left behind while the index was switched off can never produce a wrong
answer.
"""

from __future__ import annotations

import logging
import math
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from idp_common.document_attributes import key_problem

logger = logging.getLogger(__name__)

#: The generic lookup index on the tracking table.
LOOKUP_INDEX_NAME = "AttributeLookupIndex"
#: The index's hash-key attribute, carried only by lookup items.
LOOKUP_KEY_ATTRIBUTE = "AttributeLookup"
#: Sort-key prefix of a lookup item in its document's partition.
LOOKUP_SK_PREFIX = "attr#"
#: ``ItemType`` and ``RecordType`` of a lookup item. An explicit ``ItemType`` keeps
#: the tracking table's attribute backfill from classifying the item as a document.
LOOKUP_ITEM_TYPE = "attribute-lookup"

DOCUMENT_PK_PREFIX = "doc#"

#: Longest normalised value that is indexed, in UTF-8 bytes. With the ``attr#``
#: prefix, a 63-character key and the separators it stays well inside DynamoDB's
#: 1024-byte sort-key limit.
MAX_INDEXED_VALUE_BYTES = 512
#: Most lookup items one document gets.
MAX_LOOKUP_ITEMS_PER_DOCUMENT = 100
#: Most attribute keys a stack may index.
MAX_INDEXED_KEYS = 20
#: Largest page a lookup returns.
MAX_LOOKUP_PAGE = 100

#: The configuration-table item holding the indexed keys. Must not begin with
#: ``Config``: profile listings and the rollback detector read those.
SETTINGS_CONFIGURATION_KEY = "AttributeIndex#__settings"
SETTINGS_KEYS_ATTRIBUTE = "IndexedKeys"


class LookupValueError(ValueError):
    """A lookup or setting was given a key or value the index cannot hold."""


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------
def _normalise_number(value: Any) -> str:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise LookupValueError("number is not finite")
        if value == value.to_integral_value():
            return str(int(value))
        value = float(value)
    if isinstance(value, int):
        return str(value)
    if not math.isfinite(value):
        raise LookupValueError("number is not finite")
    if value.is_integer():
        return str(int(value))
    return repr(value)


def normalise_value(value: Any) -> str:
    """The type-tagged canonical form of one scalar attribute value.

    Raises :class:`LookupValueError` for anything that is not a string, number or
    boolean, and for a value whose normalised form is longer than
    :data:`MAX_INDEXED_VALUE_BYTES`. The message names the problem, never the value.
    """
    if isinstance(value, bool):
        text = "b:true" if value else "b:false"
    elif isinstance(value, str):
        text = "s:" + unicodedata.normalize("NFC", value)
    elif isinstance(value, (int, float, Decimal)):
        text = "n:" + _normalise_number(value)
    else:
        raise LookupValueError(
            f"a lookup value must be a string, number or boolean, "
            f"not {type(value).__name__}"
        )
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as e:
        raise LookupValueError("value is not valid Unicode") from e
    if size > MAX_INDEXED_VALUE_BYTES:
        raise LookupValueError(
            f"value is longer than {MAX_INDEXED_VALUE_BYTES} bytes, the longest "
            "value the attribute index holds"
        )
    return text


def lookup_key(attribute_key: str, value: Any) -> str:
    """``attr#<key>#<normalised value>``: the index hash key and the item's sort key."""
    problem = key_problem(attribute_key)
    if problem:
        raise LookupValueError(problem)
    return f"{LOOKUP_SK_PREFIX}{attribute_key}#{normalise_value(value)}"


@dataclass
class DesiredLookups:
    """The lookup keys a document should have, and what was left out."""

    keys: List[str] = field(default_factory=list)
    #: ``(attribute key, reason)`` per value left out of the index.
    skipped: List[Tuple[str, str]] = field(default_factory=list)


def desired_lookups(
    attributes: Optional[Mapping[str, Any]], indexed_keys: Iterable[str]
) -> DesiredLookups:
    """The lookup keys for ``attributes`` under ``indexed_keys``, deduplicated.

    Deterministic: keys in sorted order, list elements in list order, so which
    values survive :data:`MAX_LOOKUP_ITEMS_PER_DOCUMENT` does not depend on how a
    producer ordered them.
    """
    result = DesiredLookups()
    if not attributes:
        return result
    seen = set()
    indexed = set(indexed_keys)
    for key in sorted(k for k in attributes if isinstance(k, str) and k in indexed):
        value = attributes[key]
        values = value if isinstance(value, list) else [value]
        for element in values:
            try:
                item_key = lookup_key(key, element)
            except LookupValueError as e:
                result.skipped.append((key, str(e)))
                continue
            if item_key in seen:
                continue
            if len(result.keys) >= MAX_LOOKUP_ITEMS_PER_DOCUMENT:
                result.skipped.append(
                    (key, f"more than {MAX_LOOKUP_ITEMS_PER_DOCUMENT} indexed values")
                )
                continue
            seen.add(item_key)
            result.keys.append(item_key)
    return result


def document_matches(
    attributes: Optional[Mapping[str, Any]], attribute_key: str, value: Any
) -> bool:
    """Whether a document's stored attributes hold ``value`` under ``attribute_key``.

    A lookup applies this to every hit, so the answer is always the document's
    current attributes rather than whatever lookup items happen to exist.
    """
    if not attributes or attribute_key not in attributes:
        return False
    wanted = normalise_value(value)
    stored = attributes[attribute_key]
    for element in stored if isinstance(stored, list) else [stored]:
        try:
            if normalise_value(element) == wanted:
                return True
        except LookupValueError:
            continue
    return False


# ---------------------------------------------------------------------------
# Lookup items in the tracking table
# ---------------------------------------------------------------------------
def document_pk(object_key: str) -> str:
    return f"{DOCUMENT_PK_PREFIX}{object_key}"


def existing_lookup_keys(tracking_table: Any, object_key: str) -> List[str]:
    """The sort keys of every lookup item in ``object_key``'s partition."""
    from boto3.dynamodb.conditions import Key

    found: List[str] = []
    kwargs: Dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(document_pk(object_key))
        & Key("SK").begins_with(LOOKUP_SK_PREFIX),
        "ProjectionExpression": "SK",
        "ConsistentRead": True,
    }
    while True:
        response = tracking_table.query(**kwargs)
        found.extend(str(item["SK"]) for item in response.get("Items", []))
        # Membership, not .get(): a bare mock's attribute is always truthy.
        if "LastEvaluatedKey" not in response:
            return found
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


@dataclass
class SyncResult:
    written: int = 0
    deleted: int = 0
    skipped: List[Tuple[str, str]] = field(default_factory=list)


def sync_document_lookups(
    tracking_table: Any,
    object_key: str,
    attributes: Optional[Mapping[str, Any]],
    indexed_keys: Sequence[str],
    *,
    expires_after: Optional[int] = None,
) -> SyncResult:
    """Make ``object_key``'s lookup items exactly those its attributes call for.

    Writes every desired item (a put, so a repeat is a no-op and the TTL follows
    the document's), then deletes every other lookup item in the partition. Does
    nothing at all when ``indexed_keys`` is empty.
    """
    result = SyncResult()
    if not indexed_keys:
        return result
    desired = desired_lookups(attributes, indexed_keys)
    result.skipped = desired.skipped
    pk = document_pk(object_key)
    stale = set(existing_lookup_keys(tracking_table, object_key)) - set(desired.keys)
    with tracking_table.batch_writer() as batch:
        for sort_key in desired.keys:
            item: Dict[str, Any] = {
                "PK": pk,
                "SK": sort_key,
                LOOKUP_KEY_ATTRIBUTE: sort_key,
                "ItemType": LOOKUP_ITEM_TYPE,
                "RecordType": LOOKUP_ITEM_TYPE,
            }
            if expires_after:
                item["ExpiresAfter"] = int(expires_after)
            batch.put_item(Item=item)
            result.written += 1
        for sort_key in sorted(stale):
            batch.delete_item(Key={"PK": pk, "SK": sort_key})
            result.deleted += 1
    if desired.skipped:
        logger.warning(
            "Attribute index: %d value(s) of document %s not indexed (keys: %s)",
            len(desired.skipped),
            object_key,
            sorted({key for key, _ in desired.skipped}),
        )
    return result


def delete_document_lookups(tracking_table: Any, object_key: str) -> int:
    """Delete every lookup item of ``object_key``. Returns how many were deleted."""
    keys = existing_lookup_keys(tracking_table, object_key)
    if not keys:
        return 0
    pk = document_pk(object_key)
    with tracking_table.batch_writer() as batch:
        for sort_key in keys:
            batch.delete_item(Key={"PK": pk, "SK": sort_key})
    return len(keys)


def query_document_keys(
    tracking_table: Any,
    attribute_key: str,
    value: Any,
    *,
    limit: int = MAX_LOOKUP_PAGE,
    exclusive_start_key: Optional[Mapping[str, Any]] = None,
) -> Tuple[List[str], Optional[Dict[str, Any]]]:
    """One page of document keys whose lookup items match, and the next start key.

    A page can hold keys of documents that no longer match (see
    :func:`document_matches`); the caller re-checks each against its item.
    """
    from boto3.dynamodb.conditions import Key

    kwargs: Dict[str, Any] = {
        "IndexName": LOOKUP_INDEX_NAME,
        "KeyConditionExpression": Key(LOOKUP_KEY_ATTRIBUTE).eq(
            lookup_key(attribute_key, value)
        ),
        "Limit": max(1, min(int(limit), MAX_LOOKUP_PAGE)),
    }
    if exclusive_start_key:
        kwargs["ExclusiveStartKey"] = dict(exclusive_start_key)
    response = tracking_table.query(**kwargs)
    keys = [
        str(item["PK"])[len(DOCUMENT_PK_PREFIX) :]
        for item in response.get("Items", [])
        if str(item.get("PK", "")).startswith(DOCUMENT_PK_PREFIX)
    ]
    last = response["LastEvaluatedKey"] if "LastEvaluatedKey" in response else None
    return keys, last


#: The document-item attributes a lookup returns per document.
RESULT_ATTRIBUTES = (
    "ObjectKey",
    "ObjectStatus",
    "ConfigVersion",
    "ConfigurationVersion",
    "InitialEventTime",
    "CompletionTime",
    "DocumentAttributes",
)


class AttributeNotIndexed(LookupValueError):
    """The key is not one the stack indexes, so a lookup could not be answered."""


def check_start_key(
    start_key: Optional[Mapping[str, Any]], attribute_key: str, value: Any
) -> Optional[Dict[str, str]]:
    """``start_key`` if it is a resume position of this lookup, else a refusal.

    A start key is exactly an index key of this lookup's hash key, so one handed
    back by a caller cannot steer the query anywhere else.
    """
    if not start_key:
        return None
    expected = lookup_key(attribute_key, value)
    data = dict(start_key)
    if (
        set(data) != {LOOKUP_KEY_ATTRIBUTE, "PK", "SK"}
        or not all(isinstance(v, str) for v in data.values())
        or data[LOOKUP_KEY_ATTRIBUTE] != expected
        or data["SK"] != expected
        or not data["PK"].startswith(DOCUMENT_PK_PREFIX)
    ):
        raise LookupValueError("invalid nextToken")
    return {k: str(v) for k, v in data.items()}


def encode_unsealed_token(last_key: Optional[Mapping[str, Any]]) -> Optional[str]:
    """A plain token for an UNRESTRICTED caller (the SDK, on IAM credentials).

    It is readable: it names the last document the query read. A scoped caller's
    token must be sealed instead (``idp_common.page_tokens``), because the last
    document read can be one the scope left out.
    """
    if not last_key:
        return None
    import base64
    import json

    return base64.urlsafe_b64encode(
        json.dumps(dict(last_key), sort_keys=True).encode("utf-8")
    ).decode("ascii")


def decode_unsealed_token(token: Optional[str]) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    import base64
    import binascii
    import json

    try:
        data = json.loads(base64.urlsafe_b64decode(token.encode("ascii")))
    except (ValueError, binascii.Error, UnicodeError) as e:
        raise LookupValueError("invalid nextToken") from e
    if not isinstance(data, dict):
        raise LookupValueError("invalid nextToken")
    return data


@dataclass
class LookupPage:
    documents: List[Dict[str, Any]] = field(default_factory=list)
    #: Where the next page starts, or None at the end. Raw: seal it for a scoped
    #: caller before returning it.
    last_key: Optional[Dict[str, Any]] = None


def lookup_documents(
    tracking_table: Any,
    attribute_key: str,
    value: Any,
    *,
    indexed_keys: Sequence[str],
    allowed_config_versions: Optional[Sequence[str]] = None,
    hide_test_run_documents: bool = False,
    limit: int = 50,
    exclusive_start_key: Optional[Mapping[str, Any]] = None,
) -> LookupPage:
    """One page of the documents whose ``attribute_key`` holds ``value``.

    The shared answer behind the API operation, the SDK and the MCP tool:

    * a key the stack does not index is refused (:class:`AttributeNotIndexed`),
      rather than answered with an empty page that reads as "no such document";
    * each hit is re-read from its document item and kept only when the document
      still exists and its stored attributes still hold the value;
    * ``allowed_config_versions`` is the caller's configuration scope (``None`` for an
      unrestricted caller). A document outside it, or with no profile recorded,
      is left out, so a caller sees only documents they can already see.
    * ``hide_test_run_documents`` leaves out a document a Test Studio run submitted
      (``idp_common.testrun_documents``), for a caller who holds no group that has
      Test Studio. Like the scope, it is applied to each hit after the index read,
      so ``last_key`` can name a document it left out; seal it.

    A page can hold fewer than ``limit`` documents, and even none, while
    ``last_key`` says there are more to read.
    """
    from idp_common import testrun_documents
    from idp_common.config_scope import scope_allows
    from idp_common.dynamodb.service import convert_decimals_to_native

    problem = key_problem(attribute_key)
    if problem:
        raise LookupValueError(problem)
    if attribute_key not in set(indexed_keys):
        raise AttributeNotIndexed(
            f"attribute key {attribute_key!r} is not indexed; an Admin can add it "
            "to the indexed keys and then backfill the index"
        )
    start = check_start_key(exclusive_start_key, attribute_key, value)
    object_keys, last = query_document_keys(
        tracking_table, attribute_key, value, limit=limit, exclusive_start_key=start
    )
    page = LookupPage(last_key=last)
    if not object_keys:
        return page
    items = _batch_get_documents(tracking_table, object_keys)
    test_runs = (
        testrun_documents.RunRecordLookup(tracking_table)
        if hide_test_run_documents
        else None
    )
    for object_key in object_keys:
        item = items.get(object_key)
        if item is None:
            continue
        attributes = convert_decimals_to_native(item.get("DocumentAttributes") or {})
        if not document_matches(attributes, attribute_key, value):
            continue
        profile = item.get("ConfigVersion") or item.get("ConfigurationVersion")
        if allowed_config_versions is not None:
            if not profile or not scope_allows(allowed_config_versions, str(profile)):
                continue
        if test_runs is not None and testrun_documents.is_test_run_document(
            object_key, item, test_runs
        ):
            continue
        row: Dict[str, Any] = {"ObjectKey": object_key}
        for name in RESULT_ATTRIBUTES:
            if name in item and name not in ("ObjectKey", "ConfigurationVersion"):
                row[name] = convert_decimals_to_native(item[name])
        if profile:
            row["ConfigVersion"] = str(profile)
        page.documents.append(row)
    return page


def _batch_get_documents(
    tracking_table: Any, object_keys: Sequence[str]
) -> Dict[str, Dict[str, Any]]:
    """The document items of ``object_keys``, by key; absent documents omitted.

    Uses the table's own client, which a ``boto3.resource`` table carries with the
    high-level (native Python) type transformation, so keys and items are plain
    values rather than DynamoDB's typed form.
    """
    from idp_common.testrun_documents import MARKER_ATTRIBUTES

    client = tracking_table.meta.client
    # The Test Studio markers are read for the filter and not returned.
    projected = ("PK",) + RESULT_ATTRIBUTES + MARKER_ATTRIBUTES
    names = {f"#a{i}": name for i, name in enumerate(projected)}
    found: Dict[str, Dict[str, Any]] = {}
    pending = [{"PK": document_pk(k), "SK": "none"} for k in dict.fromkeys(object_keys)]
    while pending:
        batch, pending = pending[:100], pending[100:]
        request: Dict[str, Any] = {
            tracking_table.name: {
                "Keys": batch,
                "ProjectionExpression": ", ".join(names),
                "ExpressionAttributeNames": names,
            }
        }
        attempts = 0
        while request:
            response = client.batch_get_item(RequestItems=request)
            for item in response.get("Responses", {}).get(tracking_table.name, []):
                found[str(item["PK"])[len(DOCUMENT_PK_PREFIX) :]] = item
            request = response.get("UnprocessedKeys") or {}
            if request:
                attempts += 1
                if attempts > 8:
                    raise RuntimeError(
                        "attribute lookup: document reads still unprocessed"
                    )
                time.sleep(min(1.0, 0.05 * 2**attempts))
    return found


# ---------------------------------------------------------------------------
# The stack-wide indexed-keys setting
# ---------------------------------------------------------------------------
def validate_indexed_keys(keys: Any) -> List[str]:
    """``keys`` as a sorted, de-duplicated list of valid attribute keys, or raise."""
    if isinstance(keys, str) or not isinstance(keys, (list, tuple, set)):
        raise LookupValueError("indexed keys must be a list of attribute keys")
    problems = []
    clean = set()
    for key in keys:
        problem = key_problem(key)
        if problem:
            problems.append(f"{str(key)[:64]!r}: {problem}")
        else:
            clean.add(key)
    if problems:
        raise LookupValueError("invalid indexed keys: " + "; ".join(problems))
    if len(clean) > MAX_INDEXED_KEYS:
        raise LookupValueError(
            f"at most {MAX_INDEXED_KEYS} attribute keys can be indexed"
        )
    return sorted(clean)


class IndexedKeysStore:
    """The stack-wide list of indexed attribute keys, in the configuration table."""

    def __init__(self, configuration_table: Any):
        self._table = configuration_table

    def get(self) -> List[str]:
        """The indexed keys; empty when none are configured (the default)."""
        response = self._table.get_item(
            Key={"Configuration": SETTINGS_CONFIGURATION_KEY}, ConsistentRead=True
        )
        item = response.get("Item") or {}
        raw = item.get(SETTINGS_KEYS_ATTRIBUTE) or []
        # Read leniently: a hand-edited item with one bad entry must not stop
        # intake. Writes go through put(), which validates.
        return sorted({k for k in raw if isinstance(k, str) and key_problem(k) is None})

    def put(self, keys: Any, *, updated_by: str = "") -> List[str]:
        """Replace the indexed keys. Returns what was stored."""
        clean = validate_indexed_keys(keys)
        self._table.put_item(
            Item={
                "Configuration": SETTINGS_CONFIGURATION_KEY,
                SETTINGS_KEYS_ATTRIBUTE: clean,
                "UpdatedAt": datetime.now(timezone.utc).isoformat(),
                "UpdatedBy": str(updated_by)[:256],
            }
        )
        return clean


def load_indexed_keys(configuration_table_name: Optional[str]) -> List[str]:
    """The indexed keys from the named configuration table; empty when unnamed."""
    if not configuration_table_name:
        return []
    import boto3

    table = boto3.resource("dynamodb").Table(configuration_table_name)  # type: ignore[attr-defined]
    return IndexedKeysStore(table).get()


# ---------------------------------------------------------------------------
# Backfill
# ---------------------------------------------------------------------------
@dataclass
class BackfillResult:
    documents: int = 0
    written: int = 0
    deleted: int = 0
    skipped_values: int = 0


def backfill_lookups(
    tracking_table: Any, indexed_keys: Sequence[str], *, dry_run: bool = False
) -> BackfillResult:
    """Re-sync the lookup items of every document in the tracking table.

    For documents ingested before a key was indexed, or after a key was removed.
    Reads the table with a paginated ``Scan`` of document items that carry
    attributes, plus existing lookup items (so a lookup item whose document no
    longer calls for it is removed too). Each document is re-synced as the scan
    reaches it, so memory holds only the keys seen, never the attribute sets.
    ``dry_run`` counts without writing; ``written`` counts the lookup items a run
    writes (every desired item, which refreshes its TTL) in both modes.
    """
    from boto3.dynamodb.conditions import Attr

    from idp_common.dynamodb.service import convert_decimals_to_native

    result = BackfillResult()
    synced: set = set()
    with_lookups: set = set()

    def _sync(object_key: str, attributes: Any, expires: Any) -> None:
        result.documents += 1
        desired = desired_lookups(attributes, indexed_keys)
        result.skipped_values += len(desired.skipped)
        if dry_run:
            existing = set(existing_lookup_keys(tracking_table, object_key))
            result.written += len(desired.keys)
            result.deleted += len(existing - set(desired.keys))
        elif not indexed_keys:
            result.deleted += delete_document_lookups(tracking_table, object_key)
        else:
            done = sync_document_lookups(
                tracking_table,
                object_key,
                attributes,
                indexed_keys,
                expires_after=expires,
            )
            result.written += done.written
            result.deleted += done.deleted

    kwargs: Dict[str, Any] = {
        "FilterExpression": (
            Attr("SK").eq("none") & Attr("DocumentAttributes").exists()
        )
        | Attr(LOOKUP_KEY_ATTRIBUTE).exists(),
        "ProjectionExpression": "PK, SK, DocumentAttributes, ExpiresAfter",
    }
    # A filtered scan returns pages that may be empty before the end; only the
    # absence of LastEvaluatedKey ends it.
    while True:
        response = tracking_table.scan(**kwargs)
        for item in response.get("Items", []):
            pk = str(item.get("PK", ""))
            if not pk.startswith(DOCUMENT_PK_PREFIX):
                continue
            object_key = pk[len(DOCUMENT_PK_PREFIX) :]
            if item.get("SK") == "none":
                raw = item.get("DocumentAttributes")
                expires = item.get("ExpiresAfter")
                _sync(
                    object_key,
                    convert_decimals_to_native(raw) if isinstance(raw, dict) else None,
                    int(expires) if expires is not None else None,
                )
                synced.add(object_key)
            else:
                with_lookups.add(object_key)
        if "LastEvaluatedKey" not in response:
            break
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    # Lookup items whose document no longer carries attributes (or no longer
    # exists): nothing calls for them, so the sync removes them.
    for object_key in sorted(with_lookups - synced):
        _sync(object_key, None, None)
    return result
