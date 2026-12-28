# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Document deletion utilities for IDP.

This module provides robust document deletion functions that handle:
- S3 input/output file deletion
- DynamoDB tracking record deletion
- List entry cleanup with timestamp-aware shard handling
"""

import fnmatch
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Tuple, TypeVar

from boto3.dynamodb.conditions import Key
from botocore.exceptions import BotoCoreError, ClientError
from botocore.retries.standard import (
    RetryContext,
    ThrottledRetryableChecker,
    TransientRetryableChecker,
)

from idp_common.document_attributes import sidecar_key_for
from idp_common.document_versions import is_own_output, nested_document_keys

logger = logging.getLogger(__name__)

T = TypeVar("T")


# Retrying a throttled delete, and where that retry lives
# -------------------------------------------------------
# Every AWS call on this path takes a caller-supplied resource — a DynamoDB ``Table``
# and an S3 client — so this module CANNOT set ``Config(retries=...)`` on the client
# underneath it. The retry therefore lives here, around each call, which is also the
# reading a new caller cannot bypass: a caller that constructs its resource with retries
# off still gets this ladder, whereas a ``Config`` at one call site protects only that
# call site.
#
# ⚠️ **It is not the only retry layer, and each attempt here is a whole client call.**
# A client built with no ``retries`` override runs botocore's DEFAULT mode, and which
# mode that is depends on the botocore in the process: ``legacy`` before 1.44.0 (the
# Lambda runtime's bundled copy, for a function on the shared layers, may still be one
# of those) and ``standard`` from 1.44.0. Measured through a real client
# (``tests/unit/test_botocore_retry_defaults.py`` pins the ``standard`` figures):
#
# - ``legacy``: DynamoDB's entry in botocore's ``_retry.json`` is ``max_attempts: 10``
#   with exponential backoff from a 0.05 s base, 25.5 s of sleeps inside ONE call to
#   ``table.delete_item``.
# - ``standard``: 4 attempts, with jittered sleeps that measured about 3 s a call and
#   at most about 5.5 s, plus a per-client retry quota, so a long-lived client stops
#   retrying after a run of failed calls (measured: 34 consecutive throttles).
#
# So a bare ``boto3.resource("dynamodb")`` already retries a throttle beneath this
# ladder, and an attempt count here multiplies that. The bound to design against is
# legacy's: four attempts is up to 103 s, which outlives the
# 60 s timeout on the delete resolver and the 29 s on its dispatcher. Two stacked ladders
# is how a retry becomes an outage (the note in ``idp_common.bedrock.client`` records the
# same defect costing 900 s inside a 900 s function), and a ladder that outlives its
# caller reports nothing at all — the opposite of the point of this change.
#
# Hence **two** limits, and the seconds are the one that binds when the client below is
# slow: no further attempt STARTS once ``RETRY_MAX_ELAPSED_SECONDS`` of this ladder's own
# clock is spent, so what this layer adds is that budget **plus at most one more attempt**
# — not a multiple of the client's ladder. The attempt count and backoff shape the
# ordinary case, where a momentary throttle clears in well under a second.
#
# Two consequences worth stating rather than leaving to be inferred. Under *sustained*
# throttling with a bare ``legacy`` client, the first attempt alone spends the client's
# 25.5 s, so this ladder contributes one attempt and no sleeps: the retrying is
# botocore's, and this layer's value there is that it stops rather than multiplies.
# With a ``standard`` client the first attempt spends a few seconds, so this ladder
# adds an attempt or two inside its budget, and once that client's retry quota is
# spent its calls fail at once and every retry left is this ladder's. And the bound is on attempt
# *starts*, so an attempt that runs long after the budget was checked still runs to
# completion — four fast attempts followed by one slow one exceeds 5 s of added time.
#
# No jitter: this is a single-document cleanup path, not a fleet of writers synchronising
# on one clock, and the client-level ladder below it already spreads its own attempts.
# Pure exponential keeps the worst case a number that can be stated rather than sampled.
#: Attempts, not retries — 4 means the first call plus 3 further attempts.
RETRY_MAX_ATTEMPTS = 4
RETRY_INITIAL_BACKOFF_SECONDS = 0.2
RETRY_BACKOFF_GROWTH = 2.0
RETRY_MAX_BACKOFF_SECONDS = 2.0
#: Wall clock this ladder may add on top of the call it is retrying. 5 s leaves the
#: 4-attempt ladder's own 1.4 s of sleeps untouched, and cuts the ladder short when the
#: client underneath is itself spending tens of seconds per attempt.
RETRY_MAX_ELAPSED_SECONDS = 5.0

# Which faults are worth another attempt is botocore's answer, not a list written here.
# ``ThrottledRetryableChecker`` carries the throttling error codes botocore itself
# retries (``ThrottlingException``, ``ProvisionedThroughputExceededException``,
# ``RequestLimitExceeded``, ``SlowDown`` and the rest) and ``TransientRetryableChecker``
# the transient codes, the 5xx status codes and the connection-error classes. A
# hand-written list in this module would be a second, staler copy of both.
_THROTTLED_CHECKER = ThrottledRetryableChecker()
_TRANSIENT_CHECKER = TransientRetryableChecker()


class _HttpStatus:
    """The one attribute ``TransientRetryableChecker`` reads off an HTTP response.

    ``is_retryable`` consults ``context.http_response.status_code`` to recognise a 5xx,
    and a ``ClientError`` carries that status in ``ResponseMetadata`` rather than as a
    response object. Without this the 500-class faults the DynamoDB model declares
    (``InternalServerError``) would be judged non-retryable — measured: with the status
    supplied ``InternalServerError`` is retryable, without it the same error is not.
    """

    __slots__ = ("status_code",)

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


def _is_retryable_fault(exc: BaseException) -> bool:
    """Is ``exc`` a transient AWS fault that another attempt might get past?

    ``True`` for a throttle, a 5xx and a connection failure; ``False`` for anything
    whose answer will not change — ``ValidationException``, ``AccessDeniedException``,
    ``ResourceNotFoundException`` — and for any exception that is not an AWS fault at
    all, since retrying a bug in this module just delays the traceback.
    """
    if isinstance(exc, ClientError):
        response = exc.response or {}
        status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
        context = RetryContext(
            attempt_number=1,
            parsed_response=response,
            http_response=_HttpStatus(status) if isinstance(status, int) else None,
            caught_exception=exc,
        )
    elif isinstance(exc, BotoCoreError):
        context = RetryContext(attempt_number=1, caught_exception=exc)
    else:
        return False
    try:
        return _THROTTLED_CHECKER.is_retryable(
            context
        ) or _TRANSIENT_CHECKER.is_retryable(context)
    except Exception:
        # `RetryContext` is botocore-internal, and the transient check reads an
        # `http_response` attribute off it. If a future botocore reads one more attribute
        # than `_HttpStatus` carries, the service fault would be replaced by an
        # `AttributeError` — the real error reachable only through `__context__`. Degrade
        # to "do not retry" instead: the caller still gets the fault it needs to report.
        logger.debug("Could not classify %r for retry; treating as final", exc)
        return False


def _call_with_retry(description: str, call: Callable[..., T], **kwargs: Any) -> T:
    """Issue one AWS call, retrying a transient fault, and raise once the budget is out.

    The last attempt's exception is raised unchanged — same class, same
    ``response["Error"]["Code"]`` — so a caller that inspects it sees the real fault and
    not a wrapper. Nothing here converts a fault into a value: an exhausted retry is a
    failure, and the point of the ladder is that the failure it reports is a sustained
    one rather than a momentary throttle.

    ⚠️ **The budget is in seconds as well as attempts, because the attempt count alone
    does not bound the wall clock.** Each attempt here is a whole *client* call, and a
    client in botocore's ``legacy`` mode (the default before botocore 1.44.0) spends up
    to 25.5 s of its own retries inside one of them for DynamoDB; ``standard`` (the
    default from 1.44.0) spends a few seconds. With legacy, four attempts is up to 103 s, against a 60 s
    Lambda timeout on the delete resolver and 29 s on the dispatcher in front of it. A
    ladder that runs past the caller's timeout reports nothing at all, which is worse than
    the failure it was trying to avoid. So no further attempt **starts** once
    ``RETRY_MAX_ELAPSED_SECONDS`` is spent. Note precisely what that bounds: the budget
    plus at most one more attempt, since an attempt already under way is not interrupted —
    four fast attempts followed by a slow one can still exceed the budget. The ordinary
    case is untouched: a momentary throttle clears on the first or second attempt.

    Args:
        description: What the call was doing, for the log line on each retry.
        call: The bound AWS call (``table.delete_item``, ``s3.delete_object``, …).
        **kwargs: Passed straight through to ``call``.

    Returns:
        Whatever ``call`` returns.

    Raises:
        Exception: the final attempt's exception, whatever it was.
    """
    backoff = RETRY_INITIAL_BACKOFF_SECONDS
    started = time.monotonic()
    for attempt in range(1, RETRY_MAX_ATTEMPTS + 1):
        try:
            return call(**kwargs)
        except Exception as exc:
            if attempt >= RETRY_MAX_ATTEMPTS or not _is_retryable_fault(exc):
                raise
            elapsed = time.monotonic() - started
            if elapsed + backoff > RETRY_MAX_ELAPSED_SECONDS:
                logger.warning(
                    "%s still faulting after %.1fs of retries (attempt %d/%d); "
                    "giving up rather than outliving the caller: %s",
                    description,
                    elapsed,
                    attempt,
                    RETRY_MAX_ATTEMPTS,
                    exc,
                )
                raise
            logger.warning(
                "%s failed with a transient fault (attempt %d/%d), "
                "retrying in %.2fs: %s",
                description,
                attempt,
                RETRY_MAX_ATTEMPTS,
                backoff,
                exc,
            )
            time.sleep(backoff)
            backoff = min(backoff * RETRY_BACKOFF_GROWTH, RETRY_MAX_BACKOFF_SECONDS)
    # Unreachable: the loop either returns or raises.
    raise AssertionError("retry loop ended without a result")


# Both selectors below feed a delete, so each is written as a named predicate rather
# than inline. A selector in front of an irreversible operation is worth reading on its
# own, and the two answer different questions: a batch is a CONTAINER of documents,
# while a document's outputs include the document's own key.


def _is_in_batch(object_key: str, batch_id: str) -> bool:
    """Is ``object_key`` a document belonging to batch ``batch_id``?

    A batch id is a leading **path segment**, not a substring. Every site that puts a
    batch id into an S3 key writes ``f"{batch_id}/..."`` — the batch processor's copy,
    upload and metadata paths all do — so the delimiter is what the key layout means by
    "in this batch".

    ⚠️ **A substring test, and even a bare ``startswith``, over-match here, and this
    feeds a delete.** ``batch_id in object_key`` also selected ``batch-10/b.pdf`` and
    ``archive/batch-1x/c.pdf`` for ``batch-1``; ``object_key.startswith(batch_id)``
    still selects ``batch-10/b.pdf``, so matching the old docstring's word "prefix"
    literally would not have fixed the reported case. Single-digit batch ids are the
    common case in manual use, which is where the collision is most likely.

    A caller who genuinely wants substring behaviour has ``get_documents_by_pattern``,
    which takes an explicit ``*batch-1*``; narrowing here removes no capability.
    """
    return object_key.startswith(f"{batch_id.rstrip('/')}/")


def _is_document_output(key: str, object_key: str) -> bool:
    """Is ``key`` an output object belonging to the document at ``object_key``?

    Outputs are written **beneath** ``{input_key}/`` — ``sections/``, ``summary/``,
    ``rule_validation/``, ``runs/`` and so on — which is the layout
    ``idp_common.document_versions`` documents and builds its own prefixes from. The
    document's own key is included as well, so nothing is missed if anything is ever
    written at it directly.

    ⚠️ **An S3 ``Prefix`` is a byte prefix, not a path segment**, which is why this is a
    client-side predicate rather than a narrower ``Prefix=``. Purging ``invoice.pdf``
    with a bare prefix also enumerated ``invoice.pdf.bak/...`` and ``invoice.pdf-v2/...``
    — and this path deletes **all object versions and delete markers** it finds, so a
    prefix collision destroyed a sibling document's entire output history rather than
    just its current objects. The listing still passes ``Prefix=object_key`` so the
    server does the coarse narrowing; this decides what is actually deleted.
    """
    if key == object_key:
        return True
    return key.startswith(f"{object_key.rstrip('/')}/")


def _require_selector(name: str, value: object) -> str:
    """Refuse a selector that names nothing, ahead of any table scan.

    Both public selectors return ``List[str]``, and that return type has no room to
    report a failure: ``[]`` is the ordinary, correct answer for "that batch holds no
    documents". So a selector that cannot name anything has to be refused by raising,
    and what the shipped callers do with each outcome is what settles it — a raise
    becomes something the caller can act on (the SDK re-raises it as
    ``IDPProcessingError``; the CLI prints it and exits 1), while ``[]`` becomes a
    reported **success** in both (``BatchDeletionResult(success=True,
    deleted_count=0)``, and "No documents found for batch: …" with exit 0).

    ``None`` is the shape this arrives in — ``batch_id=record.get("id")`` where the id
    is absent — and it used to be raised inside the handler that wrapped the filter
    loop, swallowed there, and returned as an empty selection that the deleter then
    reported as a successful no-op.

    **The empty string is refused too**, because neither reading of it is what a caller
    meant: it selected *every* document in the table before the selectors were narrowed
    (the empty string is a substring of every key) and selects *none* after. A caller
    who wants every document says so explicitly with ``pattern="*"``, where the breadth
    is visible in what they wrote.

    Args:
        name: Parameter name to quote back to the caller.
        value: The selector as given.

    Returns:
        ``value``, once it is known to be a usable selector.

    Raises:
        TypeError: ``value`` is not a ``str``.
        ValueError: ``value`` is the empty string.
    """
    if not isinstance(value, str):
        raise TypeError(
            f"{name} must be a str naming the documents to select, "
            f"got {type(value).__name__}"
        )
    if not value:
        raise ValueError(
            f"{name} must name the documents to select and cannot be empty; "
            'to select every document pass pattern="*"'
        )
    return value


def calculate_shard(timestamp: str) -> Tuple[str, str]:
    """
    Calculate shard information from timestamp.

    Args:
        timestamp: ISO timestamp string (e.g., "2025-09-10T12:03:27.256164+00:00")

    Returns:
        tuple: (date_part, shard_str) where shard_str is 2-digit padded

    Raises:
        ValueError: If timestamp format is invalid
    """
    if not timestamp or not isinstance(timestamp, str):
        raise ValueError(
            f"Invalid timestamp: must be a non-empty string, got {type(timestamp)}"
        )

    if "T" not in timestamp:
        raise ValueError(
            f"Invalid timestamp format: missing 'T' separator, got {timestamp}"
        )

    try:
        date_part = timestamp.split("T")[0]  # e.g., 2025-09-10
        time_part = timestamp.split("T")[1]

        if ":" not in time_part:
            raise ValueError(
                f"Invalid time format: missing ':' separator, got {time_part}"
            )

        hour_part = int(time_part.split(":")[0])  # e.g., 12

        # Validate hour range
        if not 0 <= hour_part <= 23:
            raise ValueError(f"Invalid hour: must be 0-23, got {hour_part}")

        # Calculate shard (6 shards per day = 4 hours each)
        hours_in_shard = 24 / 6
        shard = int(hour_part / hours_in_shard)
        shard_str = f"{shard:02d}"  # Format with leading zero

        return date_part, shard_str

    except (ValueError, IndexError) as e:
        if "Invalid" in str(e):
            raise  # Re-raise our custom validation errors
        raise ValueError(f"Invalid timestamp format: {timestamp}, error: {str(e)}")


def _try_exact_list_deletion(
    tracking_table, list_pk: str, list_sk: str, object_key: str
) -> bool:
    """
    Attempt to delete list entry with exact timestamp match.

    Args:
        tracking_table: DynamoDB table resource
        list_pk: Primary key of list entry
        list_sk: Sort key of list entry
        object_key: Document object key for logging

    Returns:
        bool: True if an entry was deleted, False if there was none to delete.
        ``False`` means absence and nothing else — a fault raises.

    Raises:
        botocore.exceptions.ClientError: the delete was rejected, or was still
            throttled after ``RETRY_MAX_ATTEMPTS`` attempts.
        botocore.exceptions.BotoCoreError: the delete could not be issued at all.
    """
    logger.debug(f"Trying exact deletion - PK={list_pk}, SK={list_sk}")
    result = _call_with_retry(
        f"exact list-entry delete for {object_key}",
        tracking_table.delete_item,
        Key={"PK": list_pk, "SK": list_sk},
        ReturnValues="ALL_OLD",
    )

    if "Attributes" in result:
        logger.info(f"Deleted list entry with exact match: PK={list_pk}")
        return True
    logger.debug(f"No list entry found with exact match: PK={list_pk}, SK={list_sk}")
    return False


def list_entry_names_document(entry: Dict[str, Any], object_key: str) -> bool:
    """Does this shard row belong to the document at ``object_key``?

    Two shapes exist in the table and both have to match, which is why this is an OR.
    The ``ObjectKey`` attribute is the primary route and is what the pipeline's own
    writer sets (``idp_common.dynamodb.service`` puts the queued time in **both**
    halves of the sort key, so its rows carry the document key only as an attribute).
    Some rows instead encode the key in the sort key as
    ``ts#<timestamp>#id#<object_key>``, which is the only route to a row whose
    ``ObjectKey`` attribute was never written. Matching one shape alone leaves the
    other orphaned in the document list.

    ⚠️ **The sort-key arm parses the key out and compares it whole; every looser test
    is wrong here because this feeds a delete.** A substring test
    (``f"#id#{object_key}" in sort_key``) matched a *different* document whose key
    merely starts with this one — deleting ``invoices/report.pdf`` selected the rows
    for ``invoices/report.pdf.bak`` and ``invoices/report.pdf (1).pdf``, both ordinary
    names. Anchoring at the end fixes those two and still matched a document whose own
    key *contains* ``#id#`` and ends with the target, which ``#`` being legal in an S3
    key makes reachable by upload. Every row this returns is deleted by key, so the
    sibling vanished from the document list while its tracking record and its S3 bytes
    survived: the orphan shape that #1238 exists to prevent. It is the same hazard
    ``_is_document_output`` carries a warning about on the S3 side — a prefix is not a
    path segment — arriving through the sort key instead of through an S3 ``Prefix``.

    Splitting on the **first** ``#id#`` and comparing the remainder whole is what this
    repository's own reader of the same sort key already does
    (``list_documents_range_resolver``), so a key containing the delimiter round-trips:
    ``ts#…#id#a#id#b`` yields ``a#id#b``, which equals that document's key and no
    other's.

    ⚠️ **This is a client-side predicate, and it has to be: the sort-key half cannot
    be a ``FilterExpression``.** DynamoDB refuses a key attribute in a ``Query``
    filter — "A ``FilterExpression`` does not allow key attributes. You cannot define
    a filter expression based on a partition key or a sort key" — so
    ``contains(SK, :obj_id)`` made the shard query raise ``ValidationException`` on
    every call, and no list entry was ever found (#1366). Nothing is lost by moving
    it here: a ``FilterExpression`` is applied *after* the items are read and
    consumes no extra read capacity, so the server-side form never saved anything
    but response bytes, and the enclosing query asks for only the three attributes
    this predicate and the delete need.

    Note the asymmetry with ``Scan``, which *does* permit key attributes in a filter
    — so a filtered scan elsewhere in this repository naming ``PK`` or ``SK`` is not
    the same defect.
    """
    if entry.get("ObjectKey") == object_key:
        return True
    sort_key = entry.get("SK")
    if not isinstance(sort_key, str) or "#id#" not in sort_key:
        return False
    return sort_key.split("#id#", 1)[1] == object_key


def _query_shard_for_object_key(
    tracking_table, list_pk: str, object_key: str
) -> List[Dict[str, Any]]:
    """
    Query a shard for any list entries naming the specified object key.

    Args:
        tracking_table: DynamoDB table resource
        list_pk: Primary key of the shard
        object_key: Document object key to search for

    Returns:
        List[Dict]: the matching DynamoDB items, each carrying ``PK``, ``SK`` and
        (where it exists) ``ObjectKey``. An empty list means the shard holds no entry
        for this document, and nothing else.

    Raises:
        botocore.exceptions.ClientError: the query was rejected, or was still throttled
            after ``RETRY_MAX_ATTEMPTS`` attempts.
        botocore.exceptions.BotoCoreError: the query could not be issued at all.

    ⚠️ **``[]`` is the answer for "no entry here", so a failure cannot use it.** This
    list decides which list entries get deleted, and the caller reports "no entry was
    deleted" without an error — so a throttled query that returned ``[]`` was reported
    to the user as a **successful delete** while the row stayed in the document list,
    with nothing anywhere saying so (#1238). A raise is the only outcome the caller can
    tell apart from absence, and it cannot widen the delete: no rows are selected.

    The selection itself is :func:`list_entry_names_document`, evaluated here rather
    than by DynamoDB — see that function for why the sort-key half cannot be a
    ``FilterExpression``. ``ProjectionExpression`` keeps the response to the three
    attributes that are actually read.
    """
    logger.debug(f"Querying shard {list_pk} for ObjectKey: {object_key}")

    matching_items: List[Dict[str, Any]] = []
    exclusive_start_key = None
    while True:
        query_kwargs: Dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(list_pk),
            "ProjectionExpression": "PK, SK, ObjectKey",
        }
        if exclusive_start_key:
            query_kwargs["ExclusiveStartKey"] = exclusive_start_key
        response = _call_with_retry(
            f"list shard query {list_pk} for {object_key}",
            tracking_table.query,
            **query_kwargs,
        )
        matching_items.extend(
            item
            for item in response.get("Items", [])
            if list_entry_names_document(item, object_key)
        )
        # ⚠️ Membership, not ``.get()``, and the reason is the test doubles rather than
        # DynamoDB: ``MagicMock().get("LastEvaluatedKey")`` auto-creates a **truthy**
        # attribute, so a paginating loop written the other way never terminates against
        # a bare mock — measured: `bool(mock.get(...))` is `True`, `"x" in mock` is
        # `False`. An unbounded delete loop is an expensive way to find that out.
        if "LastEvaluatedKey" not in response:
            break
        exclusive_start_key = response["LastEvaluatedKey"]

    logger.debug(f"Found {len(matching_items)} matching entries in shard {list_pk}")
    return matching_items


def _get_adjacent_shards(date_part: str, shard_str: str) -> List[str]:
    """
    Get adjacent shard identifiers for edge case handling.

    Args:
        date_part: Date string (e.g., "2025-09-10")
        shard_str: Shard string (e.g., "03")

    Returns:
        List[str]: List of adjacent shard PKs
    """
    try:
        current_shard = int(shard_str)
        adjacent_shards = []

        # Previous shard
        if current_shard > 0:
            prev_shard = f"{current_shard - 1:02d}"
            adjacent_shards.append(f"list#{date_part}#s#{prev_shard}")

        # Next shard
        if current_shard < 5:  # Max shard is 05
            next_shard = f"{current_shard + 1:02d}"
            adjacent_shards.append(f"list#{date_part}#s#{next_shard}")

        return adjacent_shards

    except Exception as e:
        logger.error(f"Error calculating adjacent shards: {str(e)}")
        return []


def _is_key(entry: Dict[str, Any], key: Optional[Dict[str, str]]) -> bool:
    """Is ``entry`` the item at ``key``? ``False`` for ``None``, which names no item."""
    if key is None:
        return False
    return entry.get("PK") == key["PK"] and entry.get("SK") == key["SK"]


def _delete_found_list_entry(
    tracking_table, entry: Dict[str, Any], object_key: str
) -> bool:
    """Delete one list entry a shard query found, and say whether it was really there.

    ``ReturnValues="ALL_OLD"`` is what distinguishes a delete from a no-op: DynamoDB's
    ``DeleteItem`` succeeds on a key that does not exist, so without the returned
    attributes a delete of an entry another pass already removed would read as a
    deletion.

    Raises:
        botocore.exceptions.ClientError: the delete was rejected, or was still throttled
            after ``RETRY_MAX_ATTEMPTS`` attempts.
        botocore.exceptions.BotoCoreError: the delete could not be issued at all.
    """
    result = _call_with_retry(
        f"list-entry delete for {object_key}",
        tracking_table.delete_item,
        Key={"PK": entry["PK"], "SK": entry["SK"]},
        ReturnValues="ALL_OLD",
    )
    return "Attributes" in result


def delete_list_entries_robust(
    tracking_table, object_key: str, document_metadata: Optional[Dict[str, Any]]
) -> bool:
    """
    Robustly delete list entries for the given object key.
    Uses multiple strategies: exact match, shard query, adjacent shard search.

    Args:
        tracking_table: DynamoDB table resource
        object_key: Document object key
        document_metadata: Optional document metadata containing timestamp info

    Returns:
        bool: True if any entries were deleted. ``False`` means there was no entry to
        delete — a failure raises rather than returning ``False``.

    Raises:
        botocore.exceptions.ClientError: a query or delete was rejected, or was still
            throttled after ``RETRY_MAX_ATTEMPTS`` attempts.
        botocore.exceptions.BotoCoreError: a call could not be issued at all.

    ⚠️ **Nothing in the three strategies is swallowed except a malformed timestamp**,
    and the narrowing is the whole point rather than tidying. ``False`` is what the
    caller records as ``list_entries: False`` **with no error**, so any handler in here
    that logged a fault and carried on reported an orphaned list row as a completed
    delete. That made fixing the query alone inert — its raise landed in the handler one
    frame up and came back out as the same wrong answer (#1238). The one exception is
    ``ValueError`` from :func:`calculate_shard`: an unparseable ``QueuedTime`` is a
    property of the record rather than a fault, it cannot be got past by retrying, and
    aborting the surrounding document delete over it would leave more behind than it
    cleaned up.

    A fault in **strategy 1** is held rather than raised on the spot, and the fallbacks
    still run. The exact delete is a guess at one key, the fallbacks look for the row
    wherever it actually is, and the row being gone is the outcome that matters — so a
    fault on the guess is only worth reporting if nothing else found the entry. Raising
    immediately would have made a single ``TransactionConflictException`` on the exact key
    skip the two strategies that exist precisely because the exact key can miss.
    """
    deleted_any = False
    strategy_one_fault: Optional[BaseException] = None
    faulted_key: Optional[Dict[str, str]] = None
    faulted_key_removed = False

    # Strategy 1: Try exact timestamp match if we have document metadata
    if document_metadata:
        event_time = None
        if "QueuedTime" in document_metadata and document_metadata["QueuedTime"]:
            event_time = document_metadata["QueuedTime"]
        elif (
            "InitialEventTime" in document_metadata
            and document_metadata["InitialEventTime"]
        ):
            event_time = document_metadata["InitialEventTime"]

        if event_time:
            try:
                date_part, shard_str = calculate_shard(event_time)
            except ValueError as e:
                logger.error(f"Error in exact timestamp deletion: {str(e)}")
            else:
                list_pk = f"list#{date_part}#s#{shard_str}"
                list_sk = f"ts#{event_time}#id#{object_key}"

                try:
                    if _try_exact_list_deletion(
                        tracking_table, list_pk, list_sk, object_key
                    ):
                        return True  # Success, no need for fallback
                except (ClientError, BotoCoreError) as e:
                    # Held, not raised: the fallbacks below look for the row wherever it
                    # is, and if one of them removes THIS key the fault changed nothing.
                    # The key is held with it — see the discard condition at the end.
                    strategy_one_fault = e
                    faulted_key = {"PK": list_pk, "SK": list_sk}
                    logger.warning(
                        "Exact list-entry delete for %s faulted (%s); "
                        "falling back to the shard queries",
                        object_key,
                        e,
                    )

    # Strategy 2: Query calculated shard for any entries with matching ObjectKey
    if document_metadata:
        event_time = document_metadata.get("QueuedTime") or document_metadata.get(
            "InitialEventTime"
        )
        if event_time:
            try:
                date_part, shard_str = calculate_shard(event_time)
            except ValueError as e:
                # Unreachable with a strategy-1 fault held: strategy 1 gates on the same
                # `event_time` and calls the same `calculate_shard`, so if it got as far as
                # issuing a delete this cannot raise.
                logger.error(f"Error in shard query strategies: {str(e)}")
                return deleted_any

            list_pk = f"list#{date_part}#s#{shard_str}"
            for entry in _query_shard_for_object_key(
                tracking_table, list_pk, object_key
            ):
                if _delete_found_list_entry(tracking_table, entry, object_key):
                    deleted_any = True
                    if _is_key(entry, faulted_key):
                        faulted_key_removed = True

            # Strategy 3: Check adjacent shards for edge cases
            if not deleted_any:
                for adj_pk in _get_adjacent_shards(date_part, shard_str):
                    for entry in _query_shard_for_object_key(
                        tracking_table, adj_pk, object_key
                    ):
                        if _delete_found_list_entry(tracking_table, entry, object_key):
                            deleted_any = True
                            if _is_key(entry, faulted_key):
                                faulted_key_removed = True

    if strategy_one_fault is not None and not faulted_key_removed:
        # ⚠️ The witness is **that key**, not `deleted_any`. Strategy 2's filter matches
        # every list row for the document, and a document re-uploaded under a fresh
        # `QueuedTime` can hold more than one — so a fallback removing a *different* row
        # says nothing about the row strategy 1 failed on, and discarding the fault on that
        # basis reports a possibly-orphaned row as a completed delete: #1238's own shape,
        # re-created inside the fix for it.
        raise strategy_one_fault
    return deleted_any


def _delete_run_records(tracking_table, object_key: str) -> int:
    """Delete all document version (run) items (``SK=run#<run_id>``) for a document."""
    return _delete_partition_records(tracking_table, object_key, "run#", "run")


def _delete_history_records(tracking_table, object_key: str) -> int:
    """Delete all document history items (``SK=hist#…``, IDP-0015) for a document."""
    return _delete_partition_records(tracking_table, object_key, "hist#", "history")


def _delete_partition_records(
    tracking_table, object_key: str, prefix: str, what: str
) -> int:
    """
    Delete every item of a document's partition whose sort key starts ``prefix``.

    The items are keyed PK=doc#<key>, SK=<prefix>…; ``what`` names them in logs.
    Returns the number of items deleted. Idempotent — safe on documents with none,
    and safe to run again over a document whose items a previous pass already
    removed.

    Raises:
        botocore.exceptions.ClientError: the query, or a run item's delete, was rejected
            or was still throttled after ``RETRY_MAX_ATTEMPTS`` attempts.
        botocore.exceptions.BotoCoreError: a call could not be issued at all.

    ⚠️ **An AWS fault propagates; any other exception from one item's delete is logged
    and the remaining items are still attempted.** The two directions have different
    costs. These items are numerous and independent, so abandoning the rest of them over
    one unexpected error leaves more behind than it cleans up — but a fault is a fault
    for the next item too, and the count this returns is the only thing the caller
    records, so swallowing a throttle reports a partial cleanup as a complete one.
    """
    doc_pk = f"doc#{object_key}"
    deleted = 0
    exclusive_start_key = None
    while True:
        query_kwargs: Dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(doc_pk)
            & Key("SK").begins_with(prefix),
            "ProjectionExpression": "PK, SK",
        }
        if exclusive_start_key:
            query_kwargs["ExclusiveStartKey"] = exclusive_start_key
        response = _call_with_retry(
            f"{what}-record query for {object_key}",
            tracking_table.query,
            **query_kwargs,
        )
        for item in response.get("Items", []):
            try:
                _call_with_retry(
                    f"{what}-record delete for {object_key}",
                    tracking_table.delete_item,
                    Key={"PK": item["PK"], "SK": item["SK"]},
                )
                deleted += 1
            except (ClientError, BotoCoreError):
                raise
            except Exception as e:
                logger.error(f"Error deleting {what} item {item.get('SK')}: {str(e)}")
        # Membership rather than ``.get()``, for the reason given in
        # ``_query_shard_for_object_key``: against a bare mock the other form never ends.
        if "LastEvaluatedKey" not in response:
            break
        exclusive_start_key = response["LastEvaluatedKey"]
    if deleted:
        logger.info(f"Deleted {deleted} {what} records for {object_key}")
    return deleted


class _PurgeTally:
    """What a version purge has done so far, owned by the caller.

    Held outside ``_purge_object_versions`` rather than returned from it, so a caller
    catching a fault part-way still knows how many versions the batches before it
    deleted and every refusal seen so far. A return value is lost when a later batch
    raises, which reported a purge that had deleted 999 versions as having deleted 0.
    """

    def __init__(self) -> None:
        self.deleted = 0
        self.failures: List[Dict[str, Any]] = []


def _purge_object_versions(
    s3_client,
    bucket: str,
    prefix: str,
    belongs: Callable[[str], bool],
    description: str,
    tally: _PurgeTally,
) -> None:
    """Delete every object version and delete marker under ``prefix`` that ``belongs``.

    Progress accumulates in ``tally`` (see ``_PurgeTally``). The listing passes ``Prefix=prefix`` so the server does the coarse narrowing,
    and ``belongs`` decides what is actually deleted — an S3 ``Prefix`` is a byte
    prefix, so it alone would reach ``invoice.pdf.bak``.
    """
    # ⚠️ **List everything first, then delete.** Deleting each page as it arrived made
    # the next page's ``VersionIdMarker`` name a version that no longer existed, and
    # moto then ended the listing there — measured: 1,003 versions of one key, 1,000
    # deleted, success reported, 3 left. Whether S3 resumes from a deleted marker is
    # not something this module should depend on, and the listing for one document is
    # small enough to hold.
    paginator = s3_client.get_paginator("list_object_versions")
    objects: List[Dict[str, str]] = []
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        entries = page.get("Versions", []) + page.get("DeleteMarkers", [])
        objects += [
            {"Key": e["Key"], "VersionId": e["VersionId"]}
            for e in entries
            if e.get("VersionId") and belongs(e["Key"])
        ]
    # delete_objects accepts up to 1000 keys per call
    for i in range(0, len(objects), 1000):
        batch = objects[i : i + 1000]
        response = _call_with_retry(
            description,
            s3_client.delete_objects,
            Bucket=bucket,
            Delete={"Objects": batch, "Quiet": True},
        )
        # ⚠️ **``DeleteObjects`` answers 200 even when every key in the batch
        # was refused.** Per-key outcomes come back in ``Errors``, and the S3
        # service model declares *no* exception for them — so nothing raises
        # and ``_call_with_retry`` returns normally. Counting ``len(batch)``
        # here reported a wholly denied purge as a completed one, which is how
        # a missing ``s3:DeleteObjectVersion`` (SAM's ``S3CrudPolicy`` grants
        # ``s3:DeleteObject`` and not the versioned form) could delist a
        # document while leaving every byte of its output in the bucket, and
        # report success (#1366).
        # Membership rather than ``.get()``, the same way the pagination loops
        # in this module read ``LastEvaluatedKey`` and for the same reason:
        # ``MagicMock().get("Errors")`` auto-creates a **truthy** value, so the
        # other form reports a refusal against every bare test double and
        # ``len()`` of it is meaningless. S3 omits ``Errors`` when nothing was
        # refused, so absence is the ordinary case.
        refused = response["Errors"] if "Errors" in response else []
        # Counted by key identity rather than by length. ``len(batch) - len(
        # refused)`` reported a **negative** count when the ``Errors`` array
        # did not correspond one-to-one with the batch — a malformed or
        # duplicated entry is enough — and a negative number of deleted objects
        # is a report nobody can act on.
        refused_keys = {(f.get("Key"), f.get("VersionId")) for f in refused}
        tally.deleted += sum(
            1 for obj in batch if (obj["Key"], obj["VersionId"]) not in refused_keys
        )
        # ⚠️ **Accumulated, not raised here.** Raising inside the loop abandoned
        # every version after the refused batch — measured: one refused key in
        # the first 1000-key batch of 1,510 versions left 510 never attempted,
        # where the previous code purged all of them. The refusal is almost
        # always a missing permission, which is identical for every remaining
        # key, so stopping reclaims less and reports no more. Purge everything
        # purgeable, then report, which is what ``document_versions.py`` does
        # for the same operation.
        tally.failures.extend(refused)


def _refusal_summary(tally: _PurgeTally) -> str:
    failures = tally.failures
    codes = ", ".join(sorted({f.get("Code") or "?" for f in failures}))
    sample = ", ".join(
        f"{f.get('Key') or '?'}({f.get('Code') or '?'})" for f in failures[:5]
    )
    return (
        f"{len(failures)} object version(s) were refused ({codes}); "
        f"{tally.deleted} were deleted. Sample: {sample}"
    )


def _already_refused(tally: _PurgeTally) -> str:
    failures = tally.failures
    if not failures:
        return ""
    codes = ", ".join(sorted({f.get("Code") or "?" for f in failures}))
    return f" ({len(failures)} version(s) already refused: {codes})"


def delete_single_document(
    object_key: str,
    tracking_table,
    s3_client,
    input_bucket: str,
    output_bucket: str,
    dry_run: bool = False,
    review_store: Any = None,
    section_vector_index_arn: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Delete a single document and all its associated data.

    Args:
        object_key: Document object key (S3 path)
        tracking_table: DynamoDB table resource
        s3_client: boto3 S3 client
        input_bucket: Input S3 bucket name
        output_bucket: Output S3 bucket name
        dry_run: If True, only report what would be deleted
        review_store: Optional ``idp_common.review_queues.store.ReviewStore``;
            when given, the document's review item, drafts and history are purged
            (a claimed owner's claim slot is released first)
        section_vector_index_arn: The stack's section vector index (#2176). The
            ``SECTION_VECTOR_INDEX_ARN`` environment variable when not given; with
            neither, no vector store is touched. The document's vectors are
            deleted and counted in ``deleted["section_vectors"]`` when there were
            any.

    Returns:
        Dict with deletion results:
        - success: bool
        - object_key: str
        - deleted: Dict with counts of deleted items
        - errors: List of error messages

    Every step records its own failure and the rest still run, so ``success`` is
    ``len(errors) == 0`` rather than "the function returned". One ordering rule is load
    bearing: **the document record is kept when list-entry cleanup failed**, because
    every list-entry strategy is reached only through that record's timestamp. Deleting
    it after a failed cleanup left the orphaned list row unreachable, so the retry the
    reported failure asks for found no metadata, ran no strategy, and reported
    ``success=True`` with the row still in the list.
    """
    result = {
        "success": True,
        "object_key": object_key,
        "deleted": {
            "input_file": False,
            "input_versions": 0,
            "output_files": 0,
            "list_entries": False,
            "document_record": False,
            "run_records": 0,
            "history_records": 0,
            "review_items": 0,
        },
        "errors": [],
    }

    # Get document metadata first
    doc_pk = f"doc#{object_key}"
    document_metadata = None
    try:
        response = _call_with_retry(
            f"document metadata read for {object_key}",
            tracking_table.get_item,
            Key={"PK": doc_pk, "SK": "none"},
        )
        if "Item" in response:
            document_metadata = response["Item"]
            logger.debug(f"Found document metadata for {object_key}")
        else:
            logger.warning(f"Document metadata not found for {object_key}")
    except Exception as e:
        error_msg = f"Error getting document metadata: {str(e)}"
        logger.error(error_msg)
        result["errors"].append(error_msg)

    if dry_run:
        logger.info(f"[DRY RUN] Would delete document: {object_key}")
        return result

    # Documents stored beneath this one (``foo/bar.pdf`` under ``foo``) keep their
    # outputs under ``foo/`` as well, so the output purge below must skip them. They
    # are listed from the input bucket BEFORE anything is deleted: without the
    # answer the output purge cannot run, and deleting the upload and the records
    # anyway would leave the outputs with nothing left to retry the delete from.
    try:
        nested = _call_with_retry(
            f"nested document listing for {object_key}",
            nested_document_keys,
            s3_client=s3_client,
            input_bucket=input_bucket,
            input_key=object_key,
        )
    except Exception as e:
        error_msg = (
            "Error listing the documents stored beneath this key, so nothing was "
            f"deleted: {str(e)}"
        )
        logger.error(error_msg)
        result["errors"].append(error_msg)
        result["success"] = False
        return result

    # Delete from input bucket. The input bucket is versioning-enabled too, so a
    # versionless ``delete_object`` only adds a delete marker and the uploaded bytes
    # stay as a noncurrent version until the lifecycle rule expires them
    # (``DataRetentionInDays``, default 365). Nothing reads an input noncurrent version,
    # and the documents describing deletion — the PII extension's *redact copy and
    # stop* mode above all — promise the upload is gone, so every version and delete
    # marker of the **exact** key is purged (#2166). Exact, not prefix: the document's
    # outputs never live in this bucket, and ``a.pdf`` must not reach ``a.pdf.bak``.
    #
    # The document's attributes sidecar goes with it (#1851), and only that one: the
    # key is derived from the document's own key (``sidecar_key_for``), the same rule
    # intake uses to decide which sidecar a document may read, and never taken from
    # the ``idp-attributes-uri`` metadata, which names whatever the uploader wrote. It
    # sits under the same listing prefix, so this costs no extra call, and its
    # versions are counted in ``input_versions``.
    sidecar_key = sidecar_key_for(object_key)
    input_tally = _PurgeTally()
    try:
        logger.debug(f"Purging from input bucket: {input_bucket}/{object_key}")
        _purge_object_versions(
            s3_client,
            input_bucket,
            object_key,
            lambda key: key == object_key or key == sidecar_key,
            f"input version purge for {object_key}",
            input_tally,
        )
        if input_tally.failures:
            raise RuntimeError(_refusal_summary(input_tally))
        result["deleted"]["input_file"] = True
        logger.debug(f"Deleted {input_tally.deleted} input object versions")
    except Exception as e:
        error_msg = (
            f"Error deleting from input bucket: {str(e)}{_already_refused(input_tally)}"
        )
        logger.error(error_msg)
        result["errors"].append(error_msg)
        # ⚠️ **Fall back to the versionless delete, and still report the failure.** A
        # caller holding s3:DeleteObject but not the versioned actions — a CLI user
        # with a policy written for the old behaviour — had the purge refused, which
        # left the upload as the *current*, readable object while the steps below
        # delisted the document. The versionless delete is what every caller could do
        # before, so it is the floor: the upload is at least no longer current, and
        # the error above says its versions were not purged.
        try:
            _call_with_retry(
                f"input object delete for {object_key}",
                s3_client.delete_object,
                Bucket=input_bucket,
                Key=object_key,
            )
        except Exception as fallback:
            fallback_msg = (
                f"Error deleting from input bucket (versionless fallback): "
                f"{str(fallback)}"
            )
            logger.error(fallback_msg)
            result["errors"].append(fallback_msg)
        # The same floor for the attributes sidecar, which holds caller data. Only
        # when it exists: a versionless delete of an absent key in a versioned bucket
        # still writes a delete marker, so every document without a sidecar would
        # gain one. Its versions stay, as the document's do, and the error above
        # already reports that the purge was refused.
        try:
            _call_with_retry(
                f"attributes sidecar check for {object_key}",
                s3_client.head_object,
                Bucket=input_bucket,
                Key=sidecar_key,
            )
        except ClientError as missing:
            if missing.response.get("Error", {}).get("Code") not in (
                "404",
                "NoSuchKey",
            ):
                logger.error(
                    "Could not check for the attributes sidecar of %s (%s)",
                    object_key,
                    type(missing).__name__,
                )
                result["errors"].append(
                    f"Error checking the attributes sidecar: {str(missing)}"
                )
        except Exception as check:
            result["errors"].append(f"Error checking the attributes sidecar: {check}")
        else:
            try:
                _call_with_retry(
                    f"attributes sidecar delete for {object_key}",
                    s3_client.delete_object,
                    Bucket=input_bucket,
                    Key=sidecar_key,
                )
            except Exception as sidecar_error:
                sidecar_msg = (
                    f"Error deleting the attributes sidecar (versionless fallback): "
                    f"{str(sidecar_error)}"
                )
                logger.error(sidecar_msg)
                result["errors"].append(sidecar_msg)
    finally:
        result["deleted"]["input_versions"] = input_tally.deleted

    # Delete from output bucket. The output bucket is versioning-enabled, and
    # document version history pins prior runs' output bytes as noncurrent
    # object versions. A versionless delete_object would only add delete markers
    # and leak those pinned bytes forever, so on a full document delete we purge
    # ALL versions (and any delete markers) under the prefix to reclaim storage.
    # Objects of the documents listed in ``nested`` above are skipped.
    output_tally = _PurgeTally()
    try:
        _purge_object_versions(
            s3_client,
            output_bucket,
            object_key,
            lambda key: (
                _is_document_output(key, object_key)
                and is_own_output(key, object_key, nested)
            ),
            f"output version purge for {object_key}",
            output_tally,
        )
        if output_tally.failures:
            raise RuntimeError(_refusal_summary(output_tally))
        logger.debug(f"Deleted {output_tally.deleted} output object versions")
    except Exception as e:
        # ⚠️ **Carry the refusals accrued so far into the message.** Anything can fail
        # after a batch was partly refused — the next listing page most obviously — and
        # reporting only that last fault discards the refusal entirely: the user is told
        # the listing broke and never learns that some versions were denied. The
        # immediate-raise form this replaced could not lose them because it never got
        # that far; accumulating is what makes losing them possible.
        error_msg = (
            f"Error deleting from output bucket: {str(e)}"
            f"{_already_refused(output_tally)}"
        )
        logger.error(error_msg)
        result["errors"].append(error_msg)
    finally:
        # Recorded whatever happened: a purge that failed part-way still deleted the
        # batches before it, and the caller's report should say how many.
        result["deleted"]["output_files"] = output_tally.deleted

    # The document's stored section embeddings (#2176). Its own step, so a refusal
    # here holds nothing else back and is reported like any other step's.
    try:
        from idp_common import section_vectors

        vectors_deleted = section_vectors.delete_document_vectors(
            object_key, arn=section_vector_index_arn or section_vectors.index_arn()
        )
        # Reported only when there were any, as attribute lookups are.
        if vectors_deleted:
            result["deleted"]["section_vectors"] = vectors_deleted
    except Exception as e:
        error_msg = f"Error deleting section vectors: {type(e).__name__}: {e}"
        logger.error(error_msg)
        result["errors"].append(error_msg)

    # Purge the review-queue partition of the document (item, drafts, history).
    if review_store is not None:
        try:
            from datetime import datetime, timezone

            result["deleted"]["review_items"] = review_store.purge_document(
                object_key, now_iso=datetime.now(timezone.utc).isoformat()
            )
        except Exception as e:
            error_msg = f"Error purging review queue items: {str(e)}"
            logger.error(error_msg)
            result["errors"].append(error_msg)

    # Delete list entries
    list_entries_failed = False
    try:
        deletion_success = delete_list_entries_robust(
            tracking_table, object_key, document_metadata
        )
        result["deleted"]["list_entries"] = deletion_success
    except Exception as e:
        list_entries_failed = True
        error_msg = f"Error in list entry deletion: {str(e)}"
        logger.error(error_msg)
        result["errors"].append(error_msg)

    # Delete document version (run) records. The pinned output object versions
    # and run manifests they reference were already purged above (the
    # all-versions prefix delete covers the runs/ prefix too), so only the run
    # tracking items remain.
    try:
        run_count = _delete_run_records(tracking_table, object_key)
        result["deleted"]["run_records"] = run_count
    except Exception as e:
        error_msg = f"Error deleting run records: {str(e)}"
        logger.error(error_msg)
        result["errors"].append(error_msg)

    # Delete the document's history entries (IDP-0015), which share its partition.
    # Here rather than through review_store, so every delete path removes them.
    try:
        result["deleted"]["history_records"] = _delete_history_records(
            tracking_table, object_key
        )
    except Exception as e:
        error_msg = f"Error deleting history records: {type(e).__name__}"
        logger.error(error_msg)
        result["errors"].append(error_msg)

    # Delete the document's attribute lookup items (#1851), which share its
    # partition. Always attempted, whatever the index is configured to hold now:
    # items written while a key was indexed outlive the key being removed.
    try:
        from idp_common.attribute_lookup import delete_document_lookups

        lookups_deleted = delete_document_lookups(tracking_table, object_key)
        # Reported only when there were any, so the result for a document that
        # never had an indexed attribute is the one it always was.
        if lookups_deleted:
            result["deleted"]["attribute_lookups"] = lookups_deleted
    except Exception as e:
        error_msg = f"Error deleting attribute lookup items: {type(e).__name__}"
        logger.error(error_msg)
        result["errors"].append(error_msg)

    # Delete document record. Kept when list-entry cleanup FAILED: this record's
    # QueuedTime is the only route to the shard the orphaned list row sits in, so
    # deleting it here is what made the retry the reported failure asks for unable to
    # finish the job — and that retry then reported success with the row still listed.
    # An S3 failure does not hold it back, only a list-entry failure does.
    if document_metadata and not list_entries_failed:
        try:
            _call_with_retry(
                f"document record delete for {object_key}",
                tracking_table.delete_item,
                Key={"PK": doc_pk, "SK": "none"},
            )
            result["deleted"]["document_record"] = True
            logger.debug(f"Deleted document record for {object_key}")
        except Exception as e:
            error_msg = f"Error deleting document record: {str(e)}"
            logger.error(error_msg)
            result["errors"].append(error_msg)
    elif document_metadata:
        logger.warning(
            "Keeping the document record for %s: list-entry cleanup failed, and the "
            "record is what a retry needs to locate the remaining list entry",
            object_key,
        )

    result["success"] = len(result["errors"]) == 0
    return result


def delete_documents(
    object_keys: List[str],
    tracking_table,
    s3_client,
    input_bucket: str,
    output_bucket: str,
    dry_run: bool = False,
    continue_on_error: bool = True,
    review_store: Any = None,
    section_vector_index_arn: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Delete multiple documents and all their associated data.

    Args:
        object_keys: List of document object keys (S3 paths)
        tracking_table: DynamoDB table resource
        s3_client: boto3 S3 client
        input_bucket: Input S3 bucket name
        output_bucket: Output S3 bucket name
        dry_run: If True, only report what would be deleted
        continue_on_error: If True, continue deleting other documents on error

    Returns:
        Dict with deletion results:
        - success: bool (True if all deleted successfully)
        - deleted_count: int
        - failed_count: int
        - results: List[Dict] with per-document results
    """
    results = []
    deleted_count = 0
    failed_count = 0

    for object_key in object_keys:
        try:
            result = delete_single_document(
                object_key=object_key,
                tracking_table=tracking_table,
                s3_client=s3_client,
                input_bucket=input_bucket,
                output_bucket=output_bucket,
                dry_run=dry_run,
                review_store=review_store,
                section_vector_index_arn=section_vector_index_arn,
            )
            results.append(result)

            if result["success"]:
                deleted_count += 1
            else:
                failed_count += 1
                if not continue_on_error:
                    break

        except Exception as e:
            logger.error(f"Error deleting document {object_key}: {str(e)}")
            results.append(
                {"success": False, "object_key": object_key, "errors": [str(e)]}
            )
            failed_count += 1
            if not continue_on_error:
                break

    return {
        "success": failed_count == 0,
        "deleted_count": deleted_count,
        "failed_count": failed_count,
        "total_count": len(object_keys),
        "results": results,
        "dry_run": dry_run,
    }


def _scan_all_document_keys(
    tracking_table, status_filter: Optional[str] = None
) -> List[Dict[str, Any]]:
    """
    Scan all document items from the tracking table.

    Args:
        tracking_table: DynamoDB table resource
        status_filter: Optional status to match against each document record's
            ``ObjectStatus`` ('COMPLETED', 'FAILED', 'QUEUED', etc.)

    Returns:
        List of DynamoDB items with PK starting with 'doc#'

    Raises:
        ValueError: ``status_filter`` is not a status a document record can carry.
            The scan would match nothing, and an empty selection reads as
            "nothing to delete" rather than as a wrong argument.
    """
    from boto3.dynamodb.conditions import Attr

    from idp_common.models import DOCUMENT_STATUS_VALUES

    if status_filter and status_filter not in DOCUMENT_STATUS_VALUES:
        raise ValueError(
            f"Unknown status_filter {status_filter!r}: a document's status is one "
            f"of {', '.join(DOCUMENT_STATUS_VALUES)}. A document still being "
            "processed carries the name of its current step (e.g. OCR, "
            "EXTRACTING), not PROCESSING"
        )

    items: List[Dict[str, Any]] = []
    filter_expr = Attr("PK").begins_with("doc#")
    if status_filter:
        # A document record stores its status as ``ObjectStatus`` (written by
        # ``DocumentDynamoDBService``); no tracking record carries ``Status``, so
        # filtering on that name selected nothing (#2189). Run records carry no
        # status, so only the ``SK = "none"`` document record can match.
        filter_expr = filter_expr & Attr("ObjectStatus").eq(status_filter)

    scan_kwargs: Dict[str, Any] = {"FilterExpression": filter_expr}

    while True:
        # A throttled scan raises rather than returning a short selection (#1187), so
        # the same ladder applies here: a momentary throttle should not become a failed
        # delete for the whole batch.
        response = _call_with_retry("document scan", tracking_table.scan, **scan_kwargs)
        items.extend(response.get("Items", []))
        if "LastEvaluatedKey" not in response:
            break
        scan_kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    return items


_DOC_PK_PREFIX = "doc#"


def _document_keys(
    items: List[Dict[str, Any]], selects: Callable[[str], bool]
) -> List[str]:
    """The distinct document keys ``selects`` accepts among scanned records, in order.

    The key is read from the record's partition key, ``PK = "doc#<key>"``, not from
    its ``ObjectKey`` attribute. ``PK`` is the table's hash key and is declared as a
    string, so DynamoDB guarantees every record has one of that type, and it is the
    identity the deleter addresses (``delete_single_document`` rebuilds
    ``doc#<key>``). ``ObjectKey`` is an ordinary attribute with no type guarantee: a
    record written by hand or by an older tool can hold a number (read back as a
    ``Decimal``), a ``NULL``, or nothing at all.

    ⚠️ **Skipping such a record would make the selection partial, and raising on it
    made one record fail the whole delete** (#2165). Reading ``PK`` does neither: the
    record is selected or not on the same terms as every other, and a warning counts
    the *selected* records whose ``ObjectKey`` could not be read, because that
    attribute is still wrong and other readers of the table use it. ``ObjectKey`` is
    the fallback only for a record whose ``PK`` is not a string, which DynamoDB never
    returns for this table. A string ``PK`` without the ``doc#`` prefix (which the scan
    filter ``begins_with(PK, "doc#")`` excludes), or a record with no usable key at
    all, raises ``TypeError``: its membership is unknown and this list feeds a delete.

    Keys are de-duplicated because one document owns several records under the same
    ``PK``: the ``SK = "none"`` document record plus one ``run#<id>`` record per
    output-version run, each carrying ``ObjectKey``. Selecting per record would hand
    the deleter the same document once per run and inflate its counts.
    """
    keys: List[str] = []
    seen: set = set()
    unreadable: List[str] = []
    for item in items:
        pk = item.get("PK")
        object_key = item.get("ObjectKey")
        if isinstance(pk, str) and pk.startswith(_DOC_PK_PREFIX):
            key = pk[len(_DOC_PK_PREFIX) :]
            readable = isinstance(object_key, str)
        elif not isinstance(pk, str) and isinstance(object_key, str):
            key, readable = object_key, True
        else:
            raise TypeError(
                "tracking record has neither a 'doc#' partition key nor a string "
                f"ObjectKey (PK={pk!r}, ObjectKey={object_key!r}); its membership "
                "in the selection is unknown"
            )
        if key in seen or not selects(key):
            continue
        seen.add(key)
        keys.append(key)
        if not readable:
            unreadable.append(pk)
    if unreadable:
        logger.warning(
            f"{len(unreadable)} selected tracking record(s) have a missing or "
            "non-string ObjectKey and were selected by their partition key instead: "
            f"{', '.join(unreadable[:10])}" + (" ..." if len(unreadable) > 10 else "")
        )
    return keys


# ⚠️ Neither selector below catches anything, and that is a decision per exception
# class rather than a missing handler. Both used to wrap the scan and the filter loop in
# `except Exception: log; return object_keys`, and every class that can arise in there
# is one whose answer must not be an empty selection:
#
# * Everything the scan can fail with. The DynamoDB service model declares five error
#   shapes for `Scan` — `ProvisionedThroughputExceededException`, `ThrottlingException`,
#   `RequestLimitExceeded`, `ResourceNotFoundException`, `InternalServerError` — and
#   with the generic ones (`AccessDeniedException`, `ValidationException`) they are all
#   `ClientError`; the client-side family (`EndpointConnectionError` and its siblings)
#   is `BotoCoreError`. Returning `[]` for any of them hands the caller a result it
#   cannot tell apart from "that batch is empty", and both shipped callers turn that
#   into a reported success. A throttled scan therefore read as a completed delete.
# * `TypeError` / `ValueError` / `AttributeError` from a selector the caller should not
#   have passed. Those are the caller's own bug, they are refused by
#   `_require_selector` ahead of the scan, and the handler is what used to hide them.
#
# Two shapes of the old behaviour were worse than a single wrong answer. A fault
# *mid-pagination* discarded every page already collected and returned `[]`. A fault
# *mid-loop* returned the keys matched so far, so a **partial** selection went to the
# deleter and was reported as a complete delete.
#
# Propagating cannot widen a delete — a raise selects nothing, so the safe direction
# the handler existed for is kept. What changes is that the caller hears about it.


def get_documents_by_batch(
    tracking_table, batch_id: str, status_filter: Optional[str] = None
) -> List[str]:
    """
    Get all document object keys for a batch.

    Args:
        tracking_table: DynamoDB table resource
        batch_id: Batch ID. Matched as a leading path segment, so ``batch-1``
            selects ``batch-1/a.pdf`` and does **not** select ``batch-10/b.pdf``.
            For substring or wildcard selection use
            :func:`get_documents_by_pattern`.
        status_filter: Optional status the document record's ``ObjectStatus`` must equal
            ('COMPLETED', 'FAILED', 'QUEUED', etc.)

    Returns:
        List of object keys. An empty list means the batch holds no matching
        documents, and nothing else: a failure raises rather than returning ``[]``.

    Raises:
        TypeError: ``batch_id`` is not a string.
        ValueError: ``batch_id`` is empty.
        botocore.exceptions.ClientError: the table scan was rejected or throttled.
        botocore.exceptions.BotoCoreError: the scan could not be issued at all.
        TypeError: a scanned record has neither a ``doc#`` partition key nor a
            string ``ObjectKey``, so its membership is unknown. DynamoDB cannot
            return such a record from this table (see :func:`_document_keys`).
    """
    batch_id = _require_selector("batch_id", batch_id)

    return _document_keys(
        _scan_all_document_keys(tracking_table, status_filter),
        lambda key: _is_in_batch(key, batch_id),
    )


def get_documents_by_pattern(
    tracking_table, pattern: str, status_filter: Optional[str] = None
) -> List[str]:
    """
    Get all document object keys matching a wildcard pattern.

    Uses fnmatch-style patterns (*, ?, [seq], [!seq]).

    Examples:
        - ``"batch-123/*"`` — all docs in batch-123
        - ``"*/invoice*.pdf"`` — any invoice PDF in any batch
        - ``"*2025*"`` — any doc with 2025 in the key

    Args:
        tracking_table: DynamoDB table resource
        pattern: Wildcard pattern to match against object keys. ``"*"`` is the
            explicit way to select every document.
        status_filter: Optional status the document record's ``ObjectStatus`` must equal
            ('COMPLETED', 'FAILED', 'QUEUED', etc.)

    Returns:
        List of matching object keys. An empty list means nothing matched, and
        nothing else: a failure raises rather than returning ``[]``.

    Raises:
        TypeError: ``pattern`` is not a string, or a scanned record has neither
            a ``doc#`` partition key nor a string ``ObjectKey`` (see
            :func:`_document_keys`); read the message to tell them apart.
        ValueError: ``pattern`` is empty.
        botocore.exceptions.ClientError: the table scan was rejected or throttled.
        botocore.exceptions.BotoCoreError: the scan could not be issued at all.
    """
    pattern = _require_selector("pattern", pattern)

    return _document_keys(
        _scan_all_document_keys(tracking_table, status_filter),
        lambda key: fnmatch.fnmatch(key, pattern),
    )
