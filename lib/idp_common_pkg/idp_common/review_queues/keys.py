# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Key layout of ``HITLTable`` and its sealed list cursors.

Base table (``PK`` / ``SK``):

* ``DOC#<docKey>`` / ``ITEM``: the queue item of a document's current cycle.
* ``DOC#<docKey>`` / ``DRAFT#<cycleId>#<sectionId>``: a section draft.
* ``DOC#<docKey>`` / ``H#<cycleId>#<ms>#<hex4>``: a history entry.
* ``DOC#<docKey>`` / ``ANSWERS#<cycleId>``: the questionnaire answers saved for
  the cycle's item (a draft). Not under ``DRAFT#``: that prefix lists section drafts.
* ``DOC#<docKey>`` / ``RESULT#<cycleId>``: the item's submitted result, written
  once. Kept when the document is reprocessed or the item is replaced; deleted with
  the document (``purge_document``).
* ``CASE#<caseId>#<stepId>`` / ``ITEM``: a case item, the review of a workflow
  case's step. Its key is its partition and its API ``objectKey``
  (``case_item_key``), so its ``ANSWERS#``, ``RESULT#`` and ``H#`` items sit beside
  it as a document item's do. Only that full shape is a case item's
  (``is_case_key``): a document whose key merely starts with ``CASE#``, such as
  ``CASE#1234.pdf``, is a document like any other, under ``DOC#CASE#1234.pdf``.
* ``CASE#<caseId>#<stepId>`` / ``CONTENT#<cycleId>``: the content parts the cycle's
  item shows (``parts``), written with it.
* ``R#<reviewerKey>`` / ``COUNTER``: the reviewer's open-claim counter.
* ``QDEF`` / ``Q#<queueId>``: a queue definition. Queues are system-wide: any
  configuration profile routes to one by id.
* ``QDEFGONE`` / ``Q#<queueId>``: the last ``Version`` of a deleted queue
  definition, so a queue re-created under the same id continues from it.
* ``QNR#<queueId>`` / ``V#<version:06d>``: one saved version of a queue's
  questionnaire, written once and kept when the queue is deleted, so every result
  stays readable and a re-created queue continues the numbering. Not under
  ``QDEF``, whose every row is read as a queue definition.
* ``QREG`` / ``Q#<queueId>``: the queue registry (with a member snapshot).
* ``QUEUE#<queueId>`` / ``ANNOUNCE``: the "items waiting" debounce.
* ``QPROF#<queueId>`` / ``P#<profile>``: a configuration profile that has had an item
  in the queue (OPEN or CLAIMED), written with that item. A scoped read lists them
  to find the profiles its scope admits, then reads ``QueueProfileIndex`` for each.
  Never deleted, so a profile with no item left costs one empty read.
* ``QPINDEX`` / ``BACKFILL``: where the sweeper's pass that gives items written
  before ``QueueProfileIndex`` existed their ``QueueProfilePK`` stopped.
  ``QPINDEX`` / ``Q#<queueId>``: ``ReadyAt``, once a whole read of that queue found no
  item without the key and DynamoDB answered a query of the index. Until a queue has
  it, a scoped read of that queue uses the bounded queue read.
* ``BRJOB#<jobId>`` / ``META``: a bulk Skip All Reviews job; ``K#<seq>`` its
  selected-mode key chunks; ``R#<sha256(objectKey)[:32]>`` its per-document results.
* ``BRJOBS#U#<reviewerKey>`` and ``BRJOBS#ALL`` / ``<createdAt>#<jobId>``: the
  requester's and the all-jobs (Admin) job lists. ``BRJOB#ACTIVE`` / ``LOCK``: the
  one-running-job lock. ``BRJOB#REQ#<sha256(reviewerKey|clientRequestId)[:32]>`` /
  ``REQ``: the job a request id created. None of these rows carries a GSI key.
* ``TSDOC#<testSetId>`` / ``D#<objectKey>``: a Test Studio document's summary
  (labels, alerts, classes) and assignment; its content stays in S3. Each section
  draft is a top-level ``Draft#<sectionId>`` map on it (``Revision``, ``S3Key``,
  ``UpdatedAt``, ``UpdatedBy``); the draft itself is in S3.

Sparse GSIs, present only in the states named:

* ``QueueIndex``: ``QueuePK = Q#<queueId>``, ``QueueSK`` (OPEN, CLAIMED)
* ``OpenIndex``: ``OpenPK = Q#<queueId>``, ``QueueSK`` (OPEN)
* ``QueueProfileIndex``: ``QueueProfilePK = QP#<queueId>#<profile>``, ``QueueSK``
  (OPEN, CLAIMED, and only an item with a profile): a queue's items of one
  configuration profile, so a caller limited to some profiles reads only theirs,
  however many items of other profiles are ahead of them
* ``OwnerIndex``: ``OwnerPK = R#<reviewerKey>``, ``OwnerSK`` (CLAIMED = assigned);
  ``OwnerPK = RT#<reviewerKey>`` for assigned Test Studio documents
* ``SweepIndex``: ``SweepPK = S#<0-3>``, ``SweepSK`` (HOLDING, CLAIMED, FINALIZING);
  ``SweepPK = TS`` for Test Studio assignment reminders

Every sort key is ``{ms:013d}#{h16}``, where ``h16`` is the first 16 hex digits
of the SHA-256 of the document key: S3 keys reach 1024 bytes and GSI sort keys
are limited to 1024, so the document key itself never goes into one.
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
from typing import Any, Mapping, Optional

from idp_common import page_tokens

from ..workflows.ids import CASE_ID_PATTERN, ID_PATTERN
from .exceptions import ReviewValidationError

logger = logging.getLogger(__name__)

ITEM_SK = "ITEM"
CASE_PK_PREFIX = "CASE#"
#: A case id or step id, as a case item's key and its result's S3 key hold it: no
#: ``#`` or ``/``.
CASE_PART_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$"
COUNTER_SK = "COUNTER"
QDEF_PK = "QDEF"
QDEF_RETIRED_PK = "QDEFGONE"
QUESTIONNAIRE_PK_PREFIX = "QNR#"
QUESTIONNAIRE_SK_PREFIX = "V#"
ANSWERS_SK_PREFIX = "ANSWERS#"
RESULT_SK_PREFIX = "RESULT#"
CONTENT_SK_PREFIX = "CONTENT#"
REGISTRY_PK = "QREG"
QUEUE_PROFILES_PREFIX = "QPROF#"
QUEUE_PROFILE_SK_PREFIX = "P#"
PROFILE_INDEX_PK = "QPINDEX"
PROFILE_INDEX_BACKFILL_SK = "BACKFILL"
TSDOC_OWNER_PREFIX = "RT#"
TSDOC_SWEEP_PK = "TS"
ANNOUNCE_SK = "ANNOUNCE"
SWEEP_SHARDS = 4

QUEUE_INDEX = "QueueIndex"
OPEN_INDEX = "OpenIndex"
QUEUE_PROFILE_INDEX = "QueueProfileIndex"
OWNER_INDEX = "OwnerIndex"
SWEEP_INDEX = "SweepIndex"

CYCLE_ID_RE = re.compile(r"^[0-9a-f]{21}$")
#: A review sort key, ``{ms:013d}#{h16}``: the only position a cursor carries.
SORT_KEY_RE = re.compile(r"^\d{13}#[0-9a-f]{16}$")


def h16(doc_key: str) -> str:
    """First 16 hex digits of the SHA-256 of ``doc_key``."""
    return hashlib.sha256(doc_key.encode("utf-8")).hexdigest()[:16]


def case_item_key(case_id: str, step_id: str) -> str:
    """A case item's key, ``CASE#<caseId>#<stepId>``: its partition and API key."""
    return f"{CASE_PK_PREFIX}{case_id}#{step_id}"


#: A case item's whole key: ``CASE#`` + a case id (``workflows.ids.CASE_ID_PATTERN``)
#: + ``#`` + a step id (a definition id, ``workflows.ids.ID_PATTERN``).
CASE_KEY_RE = re.compile(
    rf"^{re.escape(CASE_PK_PREFIX)}{CASE_ID_PATTERN.strip('^$')}#"
    rf"{ID_PATTERN.strip('^$')}$"
)


def is_case_key(key: str) -> bool:
    """Whether ``key`` names a case item rather than a document.

    Decided by the whole shape, ``CASE#<caseId>#<stepId>``, never by the prefix: a
    document's S3 key may start with ``CASE#`` too (``CASE#1234.pdf``), and such a
    document is reviewed under ``DOC#<key>`` as it always was. The one place every
    such decision is made: the UI follows the ``subject`` the API derives from it.
    """
    return CASE_KEY_RE.fullmatch(key) is not None


def doc_pk(doc_key: str) -> str:
    """An item's partition: ``DOC#<docKey>``, or a case item's key as it is."""
    return doc_key if is_case_key(doc_key) else f"DOC#{doc_key}"


def item_key(doc_key: str) -> dict[str, str]:
    return {"PK": doc_pk(doc_key), "SK": ITEM_SK}


def draft_prefix(cycle_id: str) -> str:
    return f"DRAFT#{cycle_id}#"


def draft_sk(cycle_id: str, section_id: str) -> str:
    return f"{draft_prefix(cycle_id)}{section_id}"


def history_prefix(cycle_id: str) -> str:
    return f"H#{cycle_id}#"


def history_sk(cycle_id: str, ms: int, hex4: Optional[str] = None) -> str:
    return f"{history_prefix(cycle_id)}{ms:013d}#{hex4 or secrets.token_hex(2)}"


def history_ttl(record: Any) -> Optional[int]:
    """The TTL of a history entry of ``record``'s cycle.

    The tracking row's ``ExpiresAfter`` captured on the item
    (``HistoryExpiresAfter``), so the history is kept for the document's
    retention; the item's own TTL only for an item that has none (one written
    before it was captured). A HOLDING item's own TTL is a provisional 2 days.
    """
    return record.history_expires_after or record.expires_after


def answers_key(doc_key: str, cycle_id: str) -> dict[str, str]:
    return {"PK": doc_pk(doc_key), "SK": f"{ANSWERS_SK_PREFIX}{cycle_id}"}


def result_key(doc_key: str, cycle_id: str) -> dict[str, str]:
    return {"PK": doc_pk(doc_key), "SK": f"{RESULT_SK_PREFIX}{cycle_id}"}


def content_key(doc_key: str, cycle_id: str) -> dict[str, str]:
    return {"PK": doc_pk(doc_key), "SK": f"{CONTENT_SK_PREFIX}{cycle_id}"}


def questionnaire_pk(queue: str) -> str:
    return f"{QUESTIONNAIRE_PK_PREFIX}{queue}"


def questionnaire_key(queue: str, version: int) -> dict[str, str]:
    return {
        "PK": questionnaire_pk(queue),
        "SK": f"{QUESTIONNAIRE_SK_PREFIX}{int(version):06d}",
    }


def owner_pk(reviewer_key: str) -> str:
    return f"R#{reviewer_key}"


def counter_key(reviewer_key: str) -> dict[str, str]:
    return {"PK": owner_pk(reviewer_key), "SK": COUNTER_SK}


def queue_partition(queue: str) -> str:
    return f"Q#{queue}"


def qdef_key(queue: str) -> dict[str, str]:
    return {"PK": QDEF_PK, "SK": queue_partition(queue)}


def qdef_retired_key(queue: str) -> dict[str, str]:
    return {"PK": QDEF_RETIRED_PK, "SK": queue_partition(queue)}


def registry_key(queue: str) -> dict[str, str]:
    return {"PK": REGISTRY_PK, "SK": queue_partition(queue)}


def queue_profile_pk(queue: str, profile: str) -> str:
    """``QueueProfileIndex``'s partition: one queue's items of one profile.

    A queue id has no ``#`` (``QUEUE_REF_PATTERN``), so the profile after the second
    ``#`` is read back unambiguously whatever it holds.
    """
    return f"QP#{queue}#{profile}"


def queue_profiles_pk(queue: str) -> str:
    return f"{QUEUE_PROFILES_PREFIX}{queue}"


def queue_profile_key(queue: str, profile: str) -> dict[str, str]:
    return {"PK": queue_profiles_pk(queue), "SK": f"{QUEUE_PROFILE_SK_PREFIX}{profile}"}


def profile_index_backfill_key() -> dict[str, str]:
    return {"PK": PROFILE_INDEX_PK, "SK": PROFILE_INDEX_BACKFILL_SK}


def profile_index_queue_key(queue: str) -> dict[str, str]:
    return {"PK": PROFILE_INDEX_PK, "SK": queue_partition(queue)}


def announce_key(queue: str) -> dict[str, str]:
    return {"PK": f"QUEUE#{queue}", "SK": ANNOUNCE_SK}


def tsdoc_pk(test_set_id: str) -> str:
    return f"TSDOC#{test_set_id}"


def tsdoc_key(test_set_id: str, object_key: str) -> dict[str, str]:
    return {"PK": tsdoc_pk(test_set_id), "SK": f"D#{object_key}"}


#: Prefix of a Test Studio document's per-section draft attributes.
TSDOC_DRAFT_ATTR_PREFIX = "Draft#"


def tsdoc_draft_attr(section_id: str) -> str:
    """The ``Draft#<sectionId>`` attribute of a Test Studio document item."""
    return f"{TSDOC_DRAFT_ATTR_PREFIX}{section_id}"


def tsdoc_draft_entries(item: Optional[dict]) -> list[dict[str, Any]]:
    """The section drafts a Test Studio document item records, ordered by section id.

    Plain dicts (``section_id``, ``revision``, ``s3_key``, ``updated_at``,
    ``updated_by``); an attribute that is not a well-formed draft map is skipped.
    """
    entries = []
    for attr, value in (item or {}).items():
        if not str(attr).startswith(TSDOC_DRAFT_ATTR_PREFIX) or not isinstance(
            value, dict
        ):
            continue
        if not value.get("S3Key") or value.get("Revision") is None:
            continue
        entries.append(
            {
                "section_id": str(attr)[len(TSDOC_DRAFT_ATTR_PREFIX) :],
                "revision": int(value["Revision"]),
                "s3_key": str(value["S3Key"]),
                "updated_at": str(value.get("UpdatedAt") or ""),
                "updated_by": str(value.get("UpdatedBy") or ""),
            }
        )
    return sorted(entries, key=lambda e: (len(e["section_id"]), e["section_id"]))


def tsdoc_owner_pk(reviewer_key: str) -> str:
    return f"{TSDOC_OWNER_PREFIX}{reviewer_key}"


def _time_sk(ms: int, doc_key: str) -> str:
    return f"{int(ms):013d}#{h16(doc_key)}"


def queue_sk(enqueued_ms: int, doc_key: str) -> str:
    return _time_sk(enqueued_ms, doc_key)


def owner_sk(claimed_ms: int, doc_key: str) -> str:
    return _time_sk(claimed_ms, doc_key)


def sweep_shard(doc_key: str) -> int:
    return int(h16(doc_key), 16) % SWEEP_SHARDS


def sweep_pk(shard: int) -> str:
    return f"S#{shard}"


def sweep_sk(sweep_at_ms: int, doc_key: str) -> str:
    return _time_sk(sweep_at_ms, doc_key)


def sweep_until(until_ms: int) -> str:
    """Upper bound for ``SweepSK <= :until`` covering every key due by ``until_ms``."""
    return f"{int(until_ms):013d}#~"


def sweep_keys(sweep_at_ms: int, doc_key: str) -> dict[str, str]:
    return {
        "SweepPK": sweep_pk(sweep_shard(doc_key)),
        "SweepSK": sweep_sk(sweep_at_ms, doc_key),
    }


def new_cycle_id(now_ms: int, rand_hex8: Optional[str] = None) -> str:
    """A cycle id: 13 decimal digits of milliseconds and 8 hex digits (21 in all)."""
    return f"{int(now_ms):013d}{rand_hex8 or secrets.token_hex(4)}"


def _bad_cursor() -> ReviewValidationError:
    return ReviewValidationError("BAD_CURSOR", "nextToken is not valid")


def encode_cursor(
    position: dict[str, Any],
    *,
    operation: str,
    principal: str,
    listing: Optional[dict[str, Any]] = None,
) -> str:
    """A sealed ``nextToken`` for ``position`` (see :mod:`idp_common.page_tokens`).

    The token is encrypted and bound to the operation, the caller and the
    arguments that select the listing, so it names nothing the caller was not
    returned and is refused anywhere else.
    """
    return page_tokens.seal(
        position, operation=operation, principal=principal, listing=listing
    )


def decode_cursor(
    token: str,
    *,
    operation: str,
    principal: str,
    listing: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """The position sealed in ``token``; any refusal raises ``BAD_CURSOR``.

    A token that cannot be opened, was altered, has expired, or was issued for
    another caller, operation or listing is a bad argument, never a restart.
    """
    try:
        return page_tokens.unseal(
            token, operation=operation, principal=principal, listing=listing
        )
    except page_tokens.PageTokenRefused:
        raise _bad_cursor() from None


def position_value(
    position: Mapping[str, Any], field: str, pattern: re.Pattern, *, operation: str
) -> str:
    """``position[field]`` when it is a string matching ``pattern``, else ``BAD_CURSOR``."""
    value = position.get(field)
    if not isinstance(value, str) or not pattern.match(value):
        logger.warning(
            "Rejecting page token: operation=%s reason=unreadable", operation
        )
        raise _bad_cursor()
    return value


# ------------------------------------------------------------- bulk review jobs

BULK_META_SK = "META"
BULK_REQUEST_SK = "REQ"
BULK_LOCK_KEY = {"PK": "BRJOB#ACTIVE", "SK": "LOCK"}
BULK_ALL_INDEX_PK = "BRJOBS#ALL"
BULK_JOB_ID_RE = re.compile(r"^brj-[0-9a-f]{24}$")


def bulk_job_pk(job_id: str) -> str:
    return f"BRJOB#{job_id}"


def bulk_job_key(job_id: str) -> dict[str, str]:
    return {"PK": bulk_job_pk(job_id), "SK": BULK_META_SK}


def bulk_chunk_sk(seq: int) -> str:
    return f"K#{seq:05d}"


def bulk_result_sk(object_key: str) -> str:
    return "R#" + hashlib.sha256(object_key.encode("utf-8")).hexdigest()[:32]


def bulk_user_index_pk(reviewer_key: str) -> str:
    return f"BRJOBS#U#{reviewer_key}"


def bulk_index_sk(created_at: str, job_id: str) -> str:
    return f"{created_at}#{job_id}"


def new_bulk_job_id() -> str:
    """``brj-<24 hex>``, random for every submission.

    Never derived from the request: a job's rows are keyed by its id, so an id that
    a later submission could reproduce would let that submission find rows left by
    an earlier job of the same id. Idempotent submission goes through
    :func:`bulk_request_key` instead."""
    return "brj-" + secrets.token_hex(12)


def bulk_request_key(reviewer_key: str, client_request_id: str) -> dict[str, str]:
    """The row recording which job a requester's ``clientRequestId`` created, so
    the same request sent again returns that job rather than starting another."""
    digest = hashlib.sha256(
        f"{reviewer_key}|{client_request_id}".encode("utf-8")
    ).hexdigest()
    return {"PK": f"BRJOB#REQ#{digest[:32]}", "SK": BULK_REQUEST_SK}
