# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Which Configuration Profile a document processes under, decided by where it lands.

An admin may declare **config prefix mappings**: an S3 key prefix in the Input bucket
→ a Configuration Profile, optionally a pinned revision. A document arriving under a
mapped prefix is assigned that configuration, so the *destination* decides the
configuration rather than every producer having to stamp
``x-amz-meta-config-version``. Producers are frequently things an admin does not
control — an S3 replication rule, a partner's ``aws s3 cp``, a scanner appliance — so
"just set the metadata" is not available to them, and without mappings every such
document silently processes under the one globally active profile.

This module is in ``idp_common`` for the reason ``config_scope`` is: the rule runs in
four separate deploy artifacts (``queue_sender``, the reprocess resolver, the upload
resolver, the configuration resolver's dry run), and a resolution rule that drifts
between call sites is exactly the defect that module's docstring was written about.

Two halves, deliberately separate:

* :class:`PrefixMappingStore` is the DynamoDB half.
* :func:`resolve_config_assignment` is the decision, and it takes **no** boto3 client
  and reads **no** environment. Its only seams are three injected callables
  (``active_profile``, ``published_revision``, ``profile_exists``), and every
  caller must supply all three — see
  ``scripts/tests/test_prefix_mapping_call_sites.py`` for what a caller that
  omits one gets wrong. That is
  what makes the whole precedence matrix testable as a table with no AWS, which is
  the only way a precedence rule of this shape stays verifiable.

Storage
-------

One item in the existing ``ConfigurationTable``, keyed
``Configuration = "ConfigPrefixMap#__index"``, holding ``Mappings`` (a list of entries)
and ``IndexSeq`` (an optimistic-concurrency counter). Three properties of that choice
are load-bearing:

* **The key prefix does not match ``begins_with(Configuration, "Config#")``.** That
  expression is what the scope-filtered profile listing and ``queue_sender``'s
  fallback scan use, so a mapping item cannot appear as a phantom profile — the same
  argument :mod:`idp_common.config.revisions` makes for ``ConfigRevIndex#``.
* **One item, read with one ``GetItem``.** The mapping set is consulted for *every
  document queued*. This repository has twice shipped a filtered ``Scan`` on that
  path; the comment in ``src/lambda/queue_sender/index.py`` is the write-up of issue
  #599, where a scan that missed its target silently processed documents under the
  wrong configuration. A single-item read has no such failure mode.
* **``ConsistentRead=True``, and no in-container cache.** A cache produces the worst
  admin experience available: a mapping that looks saved but does not apply, for an
  interval nothing in the UI explains. Without the consistent read, "takes effect
  immediately" is simply not true.

  What that costs is worth stating rather than waving at, because it scales with the
  mapping count and the common case is not the cap. A handful of mappings is well
  under 4 KB, so one strongly-consistent read is ~1 RCU per document. At
  ``MAX_MAPPINGS`` the arithmetic beside the constants puts the item near 368 KB,
  which is ~92 RCU per document, on one partition key — cost and single-partition
  heat rather than throttling, since the table is ``PAY_PER_REQUEST``, but it is not
  "one small item" at that end of the range. A deployment running hundreds of
  documents a second against hundreds of mappings is the case to revisit, and the
  mitigation to reach for is a short TTL on the *ingest* path only: the dry run and
  the admin page are where "takes effect immediately" is a promise to a person
  watching, and ingest is where the volume is. Do not add a cache on all four
  callers without arguing against this paragraph.

Change history
--------------

Every write also appends one **history record** — who, when, and each changed entry
before and after — and the record is written in the **same transaction** as the
aggregate item, so a mapping change and its record land together or not at all. A
mapping decides which profile, and so which users, a document belongs to, so "who
changed this prefix, and from what" must survive the next edit; ``createdBy`` and
``updatedBy`` on the entry only ever hold the latest values.

* **One item per change, not a list on the aggregate.** The aggregate is read for
  every document queued and its size is budgeted against ``MAX_MAPPINGS``, so
  history on it would grow the ingest read and eventually break the 400 KB bound.
  A separate item per change is bounded by two entries' worth of fields, and the
  number of them is **uncapped**: storage grows by a few KB per admin edit, which is
  not a quantity worth discarding audit evidence to save.
* **Keyed by a sequence held on its own head item**,
  ``ConfigPrefixMapHistory#__head``, rather than by the aggregate's ``IndexSeq``.
  The head is never rewritten except to advance it, so deleting or recreating the
  aggregate item by hand cannot make a later record collide with an earlier one.
  Records are ``ConfigPrefixMapHistory#<12-digit seq>``, which makes the log
  enumerable newest-first by ``BatchGetItem`` with no ``Scan``. Neither key matches
  ``begins_with(Configuration, "Config#")``.
* **Append-only by construction in code, not by IAM.** Each record is written with
  ``attribute_not_exists`` and nothing in this repository updates or deletes one. A
  principal with write access to the table can still alter them, as it can alter the
  mappings themselves; the table's point-in-time recovery is the control for that.
* A write made directly to the table (rather than through :class:`PrefixMappingStore`)
  records nothing. Every writer in this repository goes through the store.

``MAX_MAPPINGS`` is enforced at write time rather than left to DynamoDB.
``revisions.py`` needs no such guard because ``DEFAULT_REVISION_CAP`` bounds its list;
nothing bounds this one, and a ``ValidationException`` at entry 201 would be an
**ingest-path outage**, because the aggregate item is what ingest reads.

The count alone does not establish that bound, so every per-entry field has a
length limit too — ``prefix``, ``configProfile``, ``description`` and the two
actor strings — and the constants carry the arithmetic. **Every one of them is in
UTF-8 bytes**, because the arithmetic is, and UTF-8 runs to four bytes per
character: a 500-*character* CJK description is 1500 bytes, and 200 of those would
put the aggregate item over 400 KB while every individual bound read as satisfied.

What going over costs is an opaque ``ValidationException`` on the *admin write*
(DynamoDB refuses an oversized ``update_item``, so the item never becomes
unreadable and ingest is unaffected), which is why **the three fields an admin
types** — ``prefix``, ``configProfile`` and ``description`` — are each refused with
a message naming the field and its limit, rather than left to surface as "Failed
to save mapping". The two **actor** strings are the exception and are *truncated*:
they are claims from the caller's token rather than something they typed, so
refusing a write over the length of an identity the caller did not choose would be
unactionable. Both behaviours are deliberate; neither field is unbounded.

Matching
--------

Every rule below is a decision, not an accident, and each is pinned by a test:

1. **Matching is case-sensitive**, because S3 keys are. ``Invoices/`` and
   ``invoices/`` are distinct keys and only one of them can be mapped.
2. **The trailing slash is the mode selector, and nothing is normalized onto it.** An
   entry ending in ``/`` is a prefix match; an entry without one matches that one
   exact key. The two are mutually exclusive, so a UI must not helpfully append a
   slash — doing so makes exact-key mode unexpressible. The segment-boundary
   behaviour that stops ``acme/inv`` capturing ``acme/invoices/`` comes from the admin
   writing ``acme/inv/``.
3. **An exact-key entry outranks every prefix entry**, however long.
4. **Most specific wins** = the longest ``prefix`` by character length. ``prefix`` is
   the entry's identity, so two entries cannot tie.
5. **The root is refused** at the API. A catch-all would change every unmapped upload
   in the deployment, and the active profile already means that.
6. **A disabled entry never matches** but is retained, so a mapping can be turned off
   without a delete/recreate audit gap.
7. **Keys are canonicalized before matching**, and callers must apply
   :func:`canonical_key` to any caller-supplied prefix before building a key from it.
   ``s3://bucket//finance/x.pdf`` is a legal, *distinct* key that no mapping on
   ``finance/`` matches, so without this a leading slash is a one-character bypass of
   ``reject`` mode.

Precedence, and why an agreeing tag is not a conflict
-----------------------------------------------------

See :func:`resolve_config_assignment`. The case worth calling out here is that
metadata which *agrees* with the mapping is not recorded as a conflict — otherwise
``reject`` mode would fail every document the SDK stamped correctly, and the conflict
metric would fire constantly on the harmless case.

⚠️ **When the resolved profile differs from the one the metadata named,
``config_revision`` is cleared** unless the mapping pins one of its own. Revision
numbers are per profile, so carrying the metadata's ``r7`` onto a different profile
reads a configuration that corresponds to nothing anybody asked for — and
``queue_processor`` will not correct it, because its backfill only fires when the
revision is absent.

Internal producers are exempt, and only by name
-----------------------------------------------

An object whose ``x-amz-meta-submission-source`` is one of
:data:`INTERNAL_SUBMISSION_SOURCES` is exempt from mappings entirely. That set is the
exact values this repository's own producers write, and nothing else: **any other
value, however it is spelled, is an ordinary upload** and is mapped and adjudicated
like one. Before the set existed any truthy value exempted the object, so any
principal able to set one metadata key could pick any profile under any mapping,
including another team's under ``reject``.

What keeps a *user* upload from carrying one of those values is not this module. The
web upload is a presigned POST whose policy names every form field it accepts, and S3
refuses a POST carrying a field its policy does not list, so a browser cannot add the
key at all; the sample-upload path is a server-side copy whose metadata is either
replaced with ``config-version``/``config-revision`` or, with no profile chosen,
copied from the bundled sample in the deployment's own configuration bucket. A principal holding ``s3:PutObject`` on the
Input bucket directly can still set it, and is trusted by construction: it already
chooses the key, and so the mapping, it writes under.

Two of this repository's own components write into the Input bucket with a
deliberately chosen configuration, and for both an override is not a preference but
a defect:

- **Test Studio runs** (``submission-source: test-studio``) carry the profile and
  revision the run is defined by. Overriding it would not fail the run; it would
  produce accuracy and confidence numbers describing a configuration other than the
  one recorded.
- **PII-redacted copies** (``submission-source: pii-anonymizer``) carry a companion
  profile that has no preprocessing hook, which is what stops a redacted document
  being redacted again.

The **Jobs/batch API** is deliberately *not* exempt: it stamps metadata only when its
caller chose a profile, so a job with a choice is adjudicated like any other upload
and a job without one is mapped. That is the intended behaviour, not an oversight.

Failing open, which is a departure worth defending
--------------------------------------------------

If the mapping index cannot be read, resolution falls through to today's behaviour and
the caller emits ``PrefixMappingLookupFailed``. :mod:`idp_common.config_scope` argues
that "cannot evaluate" must never read as "allow" on a visibility boundary, and that
argument does apply here — failing open means a transient DynamoDB error bypasses every
``reject`` mapping in the deployment. It is still the right call, because the
alternative is halting document ingest for the whole deployment when a *routing* table
is unreadable, and every one of those objects processes under the active profile today.
The metric is alarmed so the window is visible rather than silent, and ``queue_sender``
also records a warning-severity processing issue (``config_prefix_mapping_lookup_failed``)
on each document processed in that window, so the document itself says that no mapping
was consulted for it. This is the one place this module knowingly departs from the
repository's fail-closed posture.

A mapping that names a profile which **does not exist** is the opposite case and is
refused: the document is failed with a reason naming the mapping, rather than
processed under the upload's own profile or the active one. The mapping store was
read successfully there, so the routing policy is known, and it says this prefix
belongs to a profile that cannot run — processing the document under any other
profile is exactly the silent re-routing a mapping exists to prevent.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from botocore.exceptions import ClientError

from idp_common.config_scope import scope_allows
from idp_common.ddb_numbers import coerce_int

logger = logging.getLogger(__name__)

# DynamoDB key for the single aggregate item. Chosen so it does NOT match
# begins_with(Configuration, "Config#") — see the module docstring.
PREFIX_MAP_INDEX_PREFIX = "ConfigPrefixMap"
PREFIX_MAP_INDEX_KEY = f"{PREFIX_MAP_INDEX_PREFIX}#__index"

# The attribute holding the entry list, and the concurrency counter beside it.
MAPPINGS_ATTRIBUTE = "Mappings"
SEQ_ATTRIBUTE = "IndexSeq"

# The change log. See "Change history" in the module docstring.
HISTORY_KEY_PREFIX = f"{PREFIX_MAP_INDEX_PREFIX}History#"
HISTORY_HEAD_KEY = f"{HISTORY_KEY_PREFIX}__head"
HISTORY_SEQ_ATTRIBUTE = "LastSeq"
HISTORY_ACTION_CREATE = "create"
HISTORY_ACTION_UPDATE = "update"
HISTORY_ACTION_DELETE = "delete"
# Bounds on one history read: the page the caller asked for, and how many records a
# single call may examine while filtering for one prefix. The second is what keeps a
# filtered read of a long log a bounded amount of work; the caller pages on with
# ``before``.
DEFAULT_HISTORY_PAGE = 50
MAX_HISTORY_PAGE = 100
MAX_HISTORY_EXAMINED = 1000
_BATCH_GET_LIMIT = 100

# Hard ceiling on the number of mappings, enforced at write time. See the module
# docstring: the aggregate item is on the ingest path, so overflowing DynamoDB's
# 400 KB item limit would be an ingest outage rather than a failed admin write.
MAX_MAPPINGS = 200

_MAX_DESCRIPTION_LEN = 500

# Length bounds, so that MAX_MAPPINGS together with them actually closes the
# arithmetic against DynamoDB's 400 KB item limit. A count alone does not, and
# neither do these three alone: the per-entry worst case is
#
#   prefix 512 + profile 128 + description 500 + 2 timestamps (54)
#   + 2 actor strings (2 x 256) + ~114 bytes of attribute names  ~= 1.8 KB
#
# which at MAX_MAPPINGS is ~368 KB — inside the limit with room, where a 1024-byte
# prefix and unbounded actor strings put it at ~480 KB, i.e. over.
# `test_the_cap_and_the_length_bounds_together_hold_the_item_limit` measures the
# real serialization rather than trusting this sum.
#
# ⚠️ Every number above is UTF-8 BYTES, and so is every bound that enforces one —
# `len(value.encode("utf-8"))` where the field is refused, `_truncate_bytes` where
# it is shortened. Counting characters instead would leave the sum above claiming a
# closure it does not have: UTF-8 runs to four bytes per character, so 500
# characters of CJK or emoji is up to 2000 bytes and the per-entry worst case
# approaches 4.7 KB, i.e. ~940 KB at MAX_MAPPINGS. Measured by
# `test_multibyte_fields_do_not_escape_the_item_arithmetic`.
#
# What going over would actually cost: DynamoDB refuses an `update_item` that
# would exceed 400 KB, so the item never becomes unreadable and ingest is not
# affected. The consequence is that an admin near the ceiling gets `put`'s generic
# "Failed to save mapping" wrapping an opaque ValidationException, with no
# indication that a length is the problem — which is why the three fields an admin
# types are each refused with a message naming the field and its limit.
#
# Refusing a long prefix costs nothing real: a prefix longer than any key it could
# match is already inert, and 512 bytes of S3 key prefix is far past any real
# layout. The actor bound is well past the longest email address RFC 5321 permits
# (320).
_MAX_PREFIX_LEN = 512
_MAX_PROFILE_LEN = 128
_MAX_ACTOR_LEN = 256

# What a mapping does when the object also carries conflicting upload metadata.
#
# Named for *metadata* rather than for "tags": the value being adjudicated is S3 user
# metadata, read back via ``head_object()["Metadata"]``. This repository never calls
# GetObjectTagging, and an S3 object tag is a different thing with a different API, so
# calling this "tagPrecedence" would send every later reader to the wrong place.
PRECEDENCE_MAPPING = "mapping"
PRECEDENCE_METADATA = "metadata"
PRECEDENCE_REJECT = "reject"
PRECEDENCE_VALUES = (PRECEDENCE_MAPPING, PRECEDENCE_METADATA, PRECEDENCE_REJECT)
DEFAULT_PRECEDENCE = PRECEDENCE_MAPPING

MATCH_PREFIX = "prefix"
MATCH_EXACT = "exact"

# Where a document's configuration came from. Recorded on the document so that "why
# did this process under lending r7?" is answerable from the tracking row rather than
# from log archaeology across two Lambdas. There were already three sources before
# mappings existed and the document recorded none of them.
SOURCE_METADATA = "metadata"
SOURCE_PREFIX_MAPPING = "prefix-mapping"
SOURCE_ACTIVE_PROFILE = "active-profile"
SOURCE_DOCUMENT_PIN = "document-pin"
SOURCE_EXPLICIT_REQUEST = "explicit-request"
SOURCE_INTERNAL_PRODUCER = "internal-producer"
# The profile was claimed by a configuration attribute mapping (#1851): see
# idp_common.config.attribute_mappings for how that claim is weighed.
SOURCE_ATTRIBUTE_MAPPING = "attribute-mapping"
SOURCE_REJECTED = "rejected"
# A routing rule's run_from action named the profile, and the document runs again
# under it (idp_common.run_plan.routing_rerun).
SOURCE_ROUTING_RULE = "routing-rule"

# The exact ``submission-source`` values this repository's own producers write. Only
# these exempt an object from mappings: see "Internal producers are exempt" above.
# Every writer is named so that adding one is a deliberate edit here rather than a
# new value that silently stops being exempt (or, before this set, any value at all
# that silently was).
SUBMISSION_SOURCE_TEST_STUDIO = "test-studio"  # src/lambda/test_file_copier
SUBMISSION_SOURCE_PII_ANONYMIZER = "pii-anonymizer"  # feature-platform/pii-anonymizer
INTERNAL_SUBMISSION_SOURCES = frozenset(
    {SUBMISSION_SOURCE_TEST_STUDIO, SUBMISSION_SOURCE_PII_ANONYMIZER}
)


def is_internal_producer(submission_source: Optional[str]) -> bool:
    """Whether ``submission_source`` names one of this deployment's own producers.

    Exact and case-sensitive: S3 lowercases metadata *keys* but preserves values,
    and the producers write these values verbatim, so a near-miss such as
    ``Test-Studio`` is not a spelling of an internal producer but an upload that
    set the key itself.
    """
    return submission_source in INTERNAL_SUBMISSION_SOURCES


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def history_key(seq: int) -> Dict[str, str]:
    """The key of history record ``seq``. Zero-padded so the keys sort as numbers."""
    return {"Configuration": f"{HISTORY_KEY_PREFIX}{int(seq):012d}"}


def describe_changes(
    before: Sequence[Mapping[str, Any]],
    after: Sequence[Mapping[str, Any]],
    *,
    identity: Callable[[Mapping[str, Any]], str] = lambda e: e["prefix"],
) -> List[Dict[str, Any]]:
    """Every entry that differs between two normalized entry lists, by identity.

    One element per changed entry (its identity under ``prefix``, the prefix for a
    prefix mapping), with ``action`` and the entry ``before`` and ``after``
    (``None`` for the side on which it does not exist). Derived from the two lists
    rather than told by the caller, so a mutation cannot record one thing and write
    another. ``identity`` is the entry's key: the prefix here, and the attribute key
    and value for ``attribute_mappings``.
    """
    old = {identity(e): dict(e) for e in before}
    new = {identity(e): dict(e) for e in after}
    changes = []
    for prefix in sorted(set(old) | set(new)):
        was, now = old.get(prefix), new.get(prefix)
        if was == now:
            continue
        action = (
            HISTORY_ACTION_CREATE
            if was is None
            else HISTORY_ACTION_DELETE
            if now is None
            else HISTORY_ACTION_UPDATE
        )
        changes.append(
            {"prefix": prefix, "action": action, "before": was, "after": now}
        )
    return changes


def normalize_history_record(
    item: Mapping[str, Any],
    normalize: Optional[Callable[[Mapping[str, Any]], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """One stored history record at its declared types (``Decimal`` → ``int``)."""
    normalize_entry_ = normalize or normalize_entry
    return {
        "seq": coerce_int(item.get("Seq")),
        "timestamp": item.get("Timestamp"),
        "actor": item.get("Actor"),
        "changes": [
            {
                "prefix": str(c.get("prefix") or ""),
                "action": str(c.get("action") or ""),
                "before": normalize_entry_(c["before"]) if c.get("before") else None,
                "after": normalize_entry_(c["after"]) if c.get("after") else None,
            }
            for c in item.get("Changes") or []
        ],
    }


# Cancellation reasons that mean another writer got there first.
_RACE_CANCELLATION_CODES = ("ConditionalCheckFailed", "TransactionConflict")


class PrefixMappingHistoryCorrupt(RuntimeError):
    """The change log's head item is behind its records, so no change can be saved."""


class PrefixMappingConflict(RuntimeError):
    """A concurrent write won the aggregate item and the caller's write did not land.

    Raised rather than returned because the alternative — the ``False`` that
    ``ConfigRevisionStore._rewrite_index`` returns on the same condition — is
    trivially mistaken for success by a resolver that only logs it. A mapping the
    admin believes they created, which does not exist, is the worst outcome available
    here.
    """


# ---------------------------------------------------------------------------
# Key and prefix canonicalization
# ---------------------------------------------------------------------------


def canonical_key(key: str) -> str:
    """The form of ``key`` that matching is defined against.

    S3 treats ``finance/x.pdf``, ``/finance/x.pdf``, ``finance//x.pdf`` and
    ``finance/./x.pdf`` as four *distinct* keys, and a mapping written as
    ``finance/`` or ``finance/x.pdf`` matches only the first. Each of the other three
    is therefore a one-character route around a ``reject`` mapping, which is the
    whole point of normalising here rather than matching the key as typed:

    * leading and repeated slashes are collapsed;
    * ``.`` segments are dropped, because they name the same object S3 serves for the
      key without them and ``prefix_rejection_reason`` already refuses them in a
      *mapping*, so accepting them in a *key* is the asymmetry a client exploits;
    * ``..`` segments are **left alone**, deliberately. S3 keys are opaque strings
      with no parent directory, so ``a/b/../c`` is a real, distinct object and
      resolving it the way a filesystem would would make this function claim a key
      that S3 would serve from somewhere else. Refusing them in a mapping and
      matching them literally in a key is consistent: such an object simply has no
      mapping unless one names it literally.

    Trailing slashes are preserved, because they are the prefix/exact mode selector.
    """
    if not key:
        return ""
    trailing = key.endswith("/")
    segments = [segment for segment in key.split("/") if segment and segment != "."]
    canonical = "/".join(segments)
    if trailing and canonical:
        canonical += "/"
    return canonical


def prefix_rejection_reason(prefix: str) -> Optional[str]:
    """Why ``prefix`` is not a usable mapping prefix, or ``None`` if it is.

    Returns prose intended to reach the admin verbatim. A mapping that can never
    match, or one whose stored form differs from what was typed, is worse than a
    refusal: it reads as configured and does nothing.
    """
    if prefix is None or not prefix.strip():
        return "A mapping prefix is required."
    if prefix != prefix.strip():
        return (
            "A mapping prefix cannot begin or end with whitespace — S3 keys preserve "
            "it, so the mapping would never match."
        )
    if prefix in ("/", "//"):
        return (
            "A root mapping is not allowed: it would change the configuration of "
            "every unmapped upload in this deployment. The active Configuration "
            "Profile already serves that purpose."
        )
    if prefix.startswith("/"):
        return (
            "A mapping prefix must not start with '/'. S3 keys do not, so the "
            "mapping would never match."
        )
    if "//" in prefix:
        return "A mapping prefix must not contain '//'."
    if len(prefix.encode("utf-8")) > _MAX_PREFIX_LEN:
        return (
            f"A mapping prefix may be at most {_MAX_PREFIX_LEN} bytes. S3 keys do "
            f"not exceed that, so a longer prefix could never match anything."
        )
    segments = prefix.split("/")
    if any(segment in (".", "..") for segment in segments):
        return "A mapping prefix must not contain '.' or '..' path segments."
    if canonical_key(prefix) == "":
        return (
            "A root mapping is not allowed: it would change the configuration of "
            "every unmapped upload in this deployment."
        )
    return None


def _truncate_bytes(value: str, limit: int) -> str:
    """``value`` shortened to at most ``limit`` UTF-8 bytes, on a character boundary.

    Byte-counted, not character-counted, because the item-size arithmetic beside
    the constants is in bytes — see the ⚠️ note there. Slicing the encoded form can
    land mid-character, so the tail is decoded with ``errors="ignore"``, which drops
    the partial character rather than producing an invalid string DynamoDB would
    refuse for a different reason.
    """
    encoded = value.encode("utf-8")
    if len(encoded) <= limit:
        return value
    return encoded[:limit].decode("utf-8", "ignore")


def description_rejection_reason(description: Any) -> Optional[str]:
    """Why ``description`` cannot be stored, or ``None``.

    Refused rather than truncated, unlike the actor strings: the description is
    something the admin typed, so silently storing a shortened copy would report
    ``success: true`` for a mapping whose stored form is not what was entered. The
    same argument ``prefix_rejection_reason`` makes.
    """
    if description is None:
        return None
    size = len(str(description).encode("utf-8"))
    if size > _MAX_DESCRIPTION_LEN:
        return (
            f"A mapping description may be at most {_MAX_DESCRIPTION_LEN} bytes; "
            f"this one is {size}. The limit is in bytes rather than characters "
            f"because it is one of the per-entry bounds that keeps the mapping "
            f"table inside DynamoDB's item-size limit, and non-Latin characters "
            f"take more than one byte each."
        )
    return None


def match_kind(prefix: str) -> str:
    """``MATCH_PREFIX`` when ``prefix`` ends in ``/``, else ``MATCH_EXACT``.

    The trailing slash *is* the selector and nothing normalizes it in either
    direction. Appending one for the admin would make exact-key mappings
    unexpressible; stripping one would make every mapping an exact key.
    """
    return MATCH_PREFIX if prefix.endswith("/") else MATCH_EXACT


def normalize_entry(entry: Mapping[str, Any]) -> Dict[str, Any]:
    """One stored mapping entry, with every field at its declared type.

    Applied on read as well as on write, because DynamoDB returns numbers as
    ``Decimal`` and a revision compared against an ``int`` elsewhere would silently
    never be equal.
    """
    prefix = str(entry.get("prefix") or "")
    revision = entry.get("configRevision")
    precedence = str(entry.get("metadataPrecedence") or DEFAULT_PRECEDENCE)
    return {
        "prefix": prefix,
        "matchKind": match_kind(prefix),
        "configProfile": str(entry.get("configProfile") or ""),
        "configRevision": coerce_int(revision) if revision is not None else None,
        "metadataPrecedence": (
            precedence if precedence in PRECEDENCE_VALUES else DEFAULT_PRECEDENCE
        ),
        "enabled": bool(entry.get("enabled", True)),
        # Truncated here even though the API refuses an over-length description
        # (`description_rejection_reason`), because `normalize_entry` also runs on
        # READ and so over entries written before that refusal existed or by a
        # direct table write. The refusal is what an admin sees; this is what keeps
        # the item-size arithmetic true regardless of how an entry got there.
        "description": _truncate_bytes(
            str(entry.get("description") or ""), _MAX_DESCRIPTION_LEN
        )
        or None,
        "createdAt": entry.get("createdAt"),
        # Truncated, not refused: an actor string is a claim from the caller's
        # token rather than something they typed, so refusing their write over its
        # length would be unactionable. It is bounded because it is the one
        # per-entry field with no other limit, and MAX_MAPPINGS' item-size
        # arithmetic depends on every field having one.
        "createdBy": (str(entry.get("createdBy") or "") or None)
        and _truncate_bytes(str(entry["createdBy"]), _MAX_ACTOR_LEN),
        "updatedAt": entry.get("updatedAt"),
        "updatedBy": (str(entry.get("updatedBy") or "") or None)
        and _truncate_bytes(str(entry["updatedBy"]), _MAX_ACTOR_LEN),
    }


def sort_key(entry: Mapping[str, Any]):
    """Order entries most-specific-first — the order resolution uses.

    Exact-key entries sort ahead of every prefix entry, then longer prefixes ahead of
    shorter. Returned as a sort key rather than applied inline so the admin UI can
    present the table in the same order the decision procedure evaluates it; a
    longest-prefix rule shown in an arbitrary order is very hard to read.
    """
    prefix = str(entry.get("prefix") or "")
    return (0 if match_kind(prefix) == MATCH_EXACT else 1, -len(prefix), prefix)


def sort_entries(entries: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """``entries`` normalized and ordered most-specific-first."""
    return sorted((normalize_entry(e) for e in entries), key=sort_key)


def find_match(
    object_key: str, entries: Sequence[Mapping[str, Any]]
) -> Optional[Dict[str, Any]]:
    """The one mapping that governs ``object_key``, or ``None``.

    ``entries`` need not be sorted; this sorts defensively rather than trusting a
    caller to have done it, because the cost is trivial beside a wrong answer.
    """
    key = canonical_key(object_key)
    if not key:
        return None
    for entry in sort_entries(entries):
        if not entry["enabled"] or not entry["configProfile"]:
            continue
        prefix = entry["prefix"]
        if not prefix:
            continue
        if entry["matchKind"] == MATCH_EXACT:
            if key == canonical_key(prefix):
                return entry
        elif key.startswith(canonical_key(prefix)):
            return entry
    return None


# ---------------------------------------------------------------------------
# The decision
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConfigAssignment:
    """The configuration a document will process under, and why.

    ``reason`` is one sentence written for a human: it reaches the ingest log, the
    rejected document's tracking row, and the upload panel's warning, so it must read
    as an explanation on its own rather than as a log fragment.
    """

    profile: Optional[str] = None
    revision: Optional[int] = None
    source: str = SOURCE_ACTIVE_PROFILE
    mapping_prefix: Optional[str] = None
    conflict: bool = False
    rejected: bool = False
    scope_denied: bool = False
    unresolvable: bool = False
    reason: str = ""
    #: The attribute key whose mapping claimed the profile, when one did.
    mapping_attribute: Optional[str] = None


def _resolve_revision(
    profile: Optional[str],
    revision: Optional[int],
    published_revision: Optional[Callable[[str], Optional[int]]],
) -> Optional[int]:
    """``revision`` if pinned, else the profile's published revision.

    An unpinned mapping therefore behaves exactly like "process under profile X": the
    published revision is what the active profile runs, so promoting a revision moves
    every unpinned mapping through the existing publish/rollback control rather than
    through a second mechanism.
    """
    if revision is not None:
        return coerce_int(revision)
    if not profile or published_revision is None:
        return None
    try:
        resolved = published_revision(profile)
    except Exception as e:  # noqa: BLE001 - a routing lookup must not strand ingest
        logger.warning(f"Could not resolve the published revision of {profile!r}: {e}")
        return None
    return coerce_int(resolved) if resolved is not None else None


def resolve_config_assignment(
    object_key: str,
    *,
    metadata_profile: Optional[str] = None,
    metadata_revision: Optional[int] = None,
    submission_source: Optional[str] = None,
    mappings: Optional[Sequence[Mapping[str, Any]]] = None,
    active_profile: Optional[Callable[[], Optional[str]]] = None,
    published_revision: Optional[Callable[[str], Optional[int]]] = None,
    profile_exists: Optional[Callable[[str], bool]] = None,
    allowed_profiles: Optional[Sequence[str]] = None,
    attributes: Optional[Mapping[str, Any]] = None,
    attribute_mappings: Optional[Sequence[Mapping[str, Any]]] = None,
) -> ConfigAssignment:
    """Decide the Configuration Profile and revision for one object.

    Takes no boto3 client and reads no environment. ``active_profile``,
    ``published_revision`` and ``profile_exists`` are injected callables — the
    deliberate seams — and the two lookups are *lazy* because each costs a DynamoDB
    read on a per-document path and most documents need neither.

    The order, which is the whole contract:

    1. ``submission_source`` is one of :data:`INTERNAL_SUBMISSION_SOURCES` →
       **mappings are not consulted at all**. These are this deployment's own
       producers and their routing is already decided; for both an override is a
       defect rather than a preference (see the module docstring). Any other value
       is treated as though it were absent.
    2. No mapping matches → the metadata's profile if it named one, else the active
       profile. The **profile** is what a deployment with no mappings always
       resolved; the one difference is that an unnamed profile's revision is now
       resolved here rather than backfilled at dequeue by ``queue_processor``, so a
       queue spanning a promotion no longer splits across two revisions. ``_active``
       carries the argument for that; it applies with zero mappings configured, so
       it is not a mapping-only change and must not be described as one.
    3. A mapping matches and there is no metadata → the mapping.
    4. Both, and they agree → the mapping, and **not** flagged as a conflict.
    5. Both, and they disagree → ``metadataPrecedence`` decides: ``mapping`` (the
       default) ignores the metadata, ``metadata`` honours it, ``reject`` fails the
       document rather than guessing.

    ``attributes`` and ``attribute_mappings`` are the document's caller-supplied
    attributes and the configuration attribute mappings (#1851). When the metadata
    names no profile, the attribute mappings the attributes match make the claim
    the metadata would have made, and rules 2-5 then apply to it unchanged: see
    :mod:`idp_common.config.attribute_mappings`. With either one absent, nothing
    here changes.

    A matched mapping whose profile ``profile_exists`` says is absent **refuses the
    document** (``rejected`` and ``unresolvable`` both set), whatever the metadata
    says: see "Failing open" in the module docstring for why that is not the
    fall-through a failed *read* gets.

    ``allowed_profiles`` is the caller's configuration scope, and is only meaningful
    where a caller exists. Pass ``None`` from ``queue_sender``, which handles an S3
    event and has no caller to scope. Where it is passed, a resolved profile outside
    it sets ``scope_denied`` — the resolver reports, the caller refuses, because what
    a refusal should look like differs between a presigned POST and a reprocess.
    """
    assignment = _decide(
        object_key,
        metadata_profile=metadata_profile,
        metadata_revision=metadata_revision,
        submission_source=submission_source,
        mappings=mappings,
        active_profile=active_profile,
        published_revision=published_revision,
        profile_exists=profile_exists,
        attributes=attributes,
        attribute_mappings=attribute_mappings,
    )

    # Scope is applied in exactly one place, over whatever was decided. Checking it
    # per branch is how the metadata route — a caller naming a profile directly, with
    # no mapping involved — ends up unchecked, which is the pre-existing gap on
    # uploadDocument that this control closes.
    #
    # ⚠️ The test is on the MAPPED profile as well as the resolved one, and that is
    # not belt-and-braces. Two outcomes name a profile the caller may not be
    # entitled to while `assignment.profile` is something else entirely:
    #
    # * a **rejection** sets `profile=None`, so a guard predicated on
    #   `assignment.profile` skips it — and `reason` names the mapped profile and
    #   its pinned revision, which is the whole secret;
    # * **metadata precedence** resolves to the caller's OWN profile, which is in
    #   scope by construction, while `reason` explains that it beat the mapping's —
    #   naming it.
    #
    # Either one hands a scoped caller the name of a profile outside their scope,
    # one key at a time, through an operation Author and Viewer can both call. That
    # is the oracle `getConfigVersions` is scope-filtered to prevent, so the
    # subject of the check is "any profile this answer would disclose", not "the
    # profile this answer selected".
    # Computed inside this branch, not above it. Only a scope-bearing caller reads
    # the result, and `find_match` sorts up to MAX_MAPPINGS entries through
    # `normalize_entry`; the ingest path passes no scope, so hoisting it would pay
    # that cost once per document and discard it every time.
    #
    # Not computed for an internal producer either: `_decide` does not consult
    # mappings at all on that branch (rule 1), so a mapping that does not govern the
    # document must not be able to deny it. Unreachable today -- the only caller
    # passing `submission_source` passes no scope -- but a fifth passing both would
    # get an internal submission refused by a mapping it had explicitly bypassed,
    # which contradicts this module's own precedence contract.
    if allowed_profiles is not None:
        internal = is_internal_producer(submission_source)
        matched = None if internal else find_match(object_key, mappings or [])
        # Three profiles, not one, and the third is the one easiest to miss.
        #
        # `assignment.profile` is what this request resolves to, and the matched
        # mapping's profile is what the answer would otherwise disclose. But a
        # caller-supplied `metadata_profile` that a mapping OVERRODE never reaches
        # `assignment.profile`, so checking only those two never asks about it --
        # while the upload resolver deliberately leaves the requested value
        # unrewritten, so it is still stamped on the object as
        # `x-amz-meta-config-version`.
        #
        # ⚠️ That stamp is live. If the mapping read then fails OPEN at ingest --
        # the documented `PrefixMappingLookupFailed` path -- rule 2 applies the
        # metadata, and the document is processed under a profile this caller's
        # scope was never checked against: the escalation this control exists to
        # prevent, reached through a transient failure rather than through a
        # missing check. A scope-restricted caller therefore may not NAME a profile
        # outside their scope even where a mapping would have won, which is the
        # fail-closed reading and costs a legitimate caller nothing: they are
        # naming a configuration they are not entitled to either way.
        requested = None if internal else metadata_profile
        # Every profile an attribute mapping would claim for this document, for the
        # same reason as `requested`: it is a claim this answer could disclose, or
        # that a fail-open ingest could apply.
        claimed = (
            []
            if internal or metadata_profile
            else [
                m["configProfile"]
                for m in _attribute_matches(attributes, attribute_mappings)
            ]
        )
        checked = [
            p
            for p in (
                assignment.profile,
                matched["configProfile"] if matched else None,
                requested,
                *claimed,
            )
            if p
        ]
        if any(not scope_allows(allowed_profiles, p) for p in checked):
            return ConfigAssignment(
                # ⚠️ **Every field is left at its default, and that is the whole
                # point of returning a fresh object rather than editing a copy.**
                # Not the profile, not the revision (a pinned number is an attribute
                # of a profile the caller cannot see), not `reason`, not
                # `mapping_prefix`, and not the three status flags.
                #
                # The flags are the non-obvious half, because none of them names a
                # profile and all three disclose one governs: `source` is
                # ``"rejected"`` exactly when a `reject`-mode mapping matched,
                # `conflict` is true only when a mapping disagreed with the caller's
                # own metadata, and `unresolvable` is true only when a mapping named
                # a profile that does not exist. Any one of them lets an
                # out-of-scope caller tell "no mapping here" from "a mapping here",
                # one probe at a time, which is the routing policy
                # `listConfigPrefixMappings` is Admin-only to protect.
                #
                # `rejected` is dropped on the same grounds: a destination that is
                # BOTH out of scope and in `reject` mode is reported as a scope
                # denial only, because the caller is not entitled to know a mapping
                # governs that prefix and "you may not write here" is the complete
                # answer either way.
                #
                # `handle_resolve_prefix_mapping` nulls these fields again on its
                # way out. That stays, as defence in depth -- but it must not be the
                # only control, or a caller added later inherits the disclosure by
                # doing nothing wrong.
                #
                # The prefix looks like the caller's own input and is not. The caller
                # supplied a KEY; the prefix is the mapping that governs it, so
                # returning it for `a/b/c/d/x.pdf` discloses that the boundary sits
                # at `a/b/` — a refinement of the input. The caller still learns the
                # actionable part, which is that the destination is not theirs.
                scope_denied=True,
                reason=(
                    "That destination is governed by a Configuration Profile "
                    "outside your allowed configuration scope."
                ),
            )
    return assignment


def _attribute_matches(
    attributes: Optional[Mapping[str, Any]],
    attribute_mappings: Optional[Sequence[Mapping[str, Any]]],
) -> List[Dict[str, Any]]:
    """The attribute mappings a document's attributes match (none without both)."""
    if not attributes or not attribute_mappings:
        return []
    from idp_common.config.attribute_mappings import find_matches

    return find_matches(attributes, attribute_mappings)


def _decide(
    object_key: str,
    *,
    metadata_profile: Optional[str],
    metadata_revision: Optional[int],
    submission_source: Optional[str],
    mappings: Optional[Sequence[Mapping[str, Any]]],
    active_profile: Optional[Callable[[], Optional[str]]],
    published_revision: Optional[Callable[[str], Optional[int]]],
    profile_exists: Optional[Callable[[str], bool]],
    attributes: Optional[Mapping[str, Any]] = None,
    attribute_mappings: Optional[Sequence[Mapping[str, Any]]] = None,
) -> ConfigAssignment:
    """The precedence rules, with no scope applied. See the caller."""
    entries = list(mappings or [])

    def _active() -> ConfigAssignment:
        # The revision IS resolved here, unlike `_from_metadata` below, and the
        # asymmetry is the intended one rather than an oversight. A mapping-assigned
        # or active-profile document had no revision chosen for it by anybody, so
        # taking the published one at ingest is what makes the whole queue agree
        # about which body it ran under -- leaving it to `queue_processor` means a
        # promotion between ingest and processing silently splits a batch across two
        # configurations. A document whose uploader named a profile is the opposite
        # case: resolving its revision at ingest would pin a choice the uploader did
        # not make, so that path deliberately passes the revision through as given.
        profile = None
        if active_profile is not None:
            try:
                profile = active_profile()
            except Exception as e:  # noqa: BLE001
                logger.warning(f"Could not resolve the active profile: {e}")
        return ConfigAssignment(
            profile=profile,
            revision=_resolve_revision(profile, None, published_revision),
            source=SOURCE_ACTIVE_PROFILE,
            reason=(
                f"No prefix mapping matched and the upload named no profile, so the "
                f"active profile {profile!r} was used."
                if profile
                else "No prefix mapping matched, the upload named no profile, and no "
                "profile is active, so the default configuration was used."
            ),
        )

    def _from_metadata(reason: str) -> ConfigAssignment:
        # The revision is passed through as given rather than resolved to the
        # published one, because that is today's behaviour: an absent revision is
        # backfilled later by queue_processor, which is the only place that pin has
        # ever been made.
        return ConfigAssignment(
            profile=metadata_profile,
            revision=coerce_int(metadata_revision)
            if metadata_revision is not None
            else None,
            source=SOURCE_ATTRIBUTE_MAPPING if claim_attribute else SOURCE_METADATA,
            mapping_attribute=claim_attribute,
            reason=reason,
        )

    # Set below when an attribute mapping, not the upload metadata, makes the claim.
    claim_attribute: Optional[str] = None

    # (1) This deployment's own producers route themselves -- named ones only. An
    # unrecognised value is an upload that set the key itself, so it is mapped.
    if is_internal_producer(submission_source):
        if metadata_profile:
            return ConfigAssignment(
                profile=metadata_profile,
                revision=coerce_int(metadata_revision)
                if metadata_revision is not None
                else None,
                source=SOURCE_INTERNAL_PRODUCER,
                reason=(
                    f"Submitted by {submission_source!r}, which pins its own "
                    f"configuration ({metadata_profile!r}); prefix mappings do not "
                    f"apply to internal submissions."
                ),
            )
        # An internal producer that named no profile still gets the active one --
        # but NOT `_active()`'s reason, which says "no prefix mapping matched".
        # Mappings were never consulted on this branch, so for a Test Studio or
        # PII-anonymizer document landing under a mapped prefix that sentence
        # asserts something false, and it is exactly what an operator reads when
        # asking why the mapping did not apply.
        fallback = _active()
        return ConfigAssignment(
            profile=fallback.profile,
            revision=fallback.revision,
            source=fallback.source,
            reason=(
                f"Submitted by {submission_source!r}, which named no profile. "
                f"Prefix mappings do not apply to internal submissions, so the "
                + (
                    f"active profile {fallback.profile!r} was used."
                    if fallback.profile
                    else "default configuration was used."
                )
            ),
        )

    # Attribute mappings (#1851) make the producer's claim when the upload metadata
    # names no profile. From here on the claim is weighed exactly as metadata is.
    if not metadata_profile and attribute_mappings:
        attribute_matches = _attribute_matches(attributes, attribute_mappings)
        if attribute_matches:
            keys = ", ".join(
                sorted({repr(m["attributeKey"]) for m in attribute_matches})
            )
            # By profile alone: an attribute mapping never pins a revision.
            if len({m["configProfile"] for m in attribute_matches}) > 1:
                return ConfigAssignment(
                    source=SOURCE_REJECTED,
                    rejected=True,
                    conflict=True,
                    reason=(
                        f"Refused: this document's attributes ({keys}) match "
                        f"configuration attribute mappings that name different "
                        f"profiles, so none of them can be chosen. Change the "
                        f"mappings so that a document matches one profile, then "
                        f"submit the document again."
                    ),
                )
            chosen = attribute_matches[0]
            if profile_exists is not None:
                try:
                    claimed_exists = profile_exists(chosen["configProfile"])
                except Exception as e:  # noqa: BLE001
                    logger.warning(
                        f"Could not confirm profile {chosen['configProfile']!r} "
                        f"exists: {e}"
                    )
                    claimed_exists = True
                if not claimed_exists:
                    return ConfigAssignment(
                        source=SOURCE_REJECTED,
                        rejected=True,
                        unresolvable=True,
                        mapping_attribute=chosen["attributeKey"],
                        reason=(
                            f"Refused: this document's attribute "
                            f"{chosen['attributeKey']!r} matches an attribute "
                            f"mapping to Configuration Profile "
                            f"{chosen['configProfile']!r}, but that profile does "
                            f"not exist. Recreate the profile, or change or delete "
                            f"the mapping, then submit the document again."
                        ),
                    )
            metadata_profile = chosen["configProfile"]
            # The published revision, resolved as for upload metadata naming only
            # a profile: an attribute mapping does not pin one.
            metadata_revision = None
            claim_attribute = chosen["attributeKey"]

    claimant = (
        f"the attribute mapping on {claim_attribute!r}"
        if claim_attribute
        else "the upload"
    )

    match = find_match(object_key, entries)

    # (2) Nothing matched — today's behaviour, unchanged.
    if match is None:
        if metadata_profile:
            return _from_metadata(
                f"No prefix mapping matched; {claimant} named profile "
                f"{metadata_profile!r}."
            )
        return _active()

    prefix = match["prefix"]
    mapped_profile = match["configProfile"]
    precedence = match["metadataPrecedence"]

    # A mapping naming a profile that does not exist REFUSES the document. It used to
    # fall through to the metadata or the active profile, flagged and counted, which
    # processed every document at that prefix under a configuration the mapping says
    # it must not run under -- the silent re-routing a mapping exists to prevent. A
    # profile-existence lookup that *fails* still reads as "exists": that is a read
    # failure, handled like the mapping read, not knowledge that the profile is gone.
    if profile_exists is not None:
        try:
            exists = profile_exists(mapped_profile)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Could not confirm profile {mapped_profile!r} exists: {e}")
            exists = True
        if not exists:
            return ConfigAssignment(
                source=SOURCE_REJECTED,
                mapping_prefix=prefix,
                rejected=True,
                unresolvable=True,
                reason=(
                    f"Refused: this object was uploaded to {prefix!r}, which is "
                    f"mapped to Configuration Profile {mapped_profile!r}, but that "
                    f"profile does not exist. Recreate the profile, or change or "
                    f"delete the mapping, then submit the document again."
                ),
            )

    mapped_revision = _resolve_revision(
        mapped_profile, match["configRevision"], published_revision
    )

    def _from_mapping(conflict: bool, reason: str) -> ConfigAssignment:
        return ConfigAssignment(
            profile=mapped_profile,
            # Note the revision never comes from the metadata here. Revision numbers
            # are per profile, so the metadata's r7 means nothing against a different
            # profile, and queue_processor will not correct it because its backfill
            # only fires when the revision is absent.
            revision=mapped_revision,
            source=SOURCE_PREFIX_MAPPING,
            mapping_prefix=prefix,
            conflict=conflict,
            reason=reason,
        )

    # (3) A mapping matched and the upload asked for nothing.
    if not metadata_profile:
        assignment = _from_mapping(
            False,
            f"Prefix mapping {prefix!r} assigned profile {mapped_profile!r}"
            + (f" r{mapped_revision}." if mapped_revision is not None else "."),
        )
    else:
        metadata_effective_revision = _resolve_revision(
            metadata_profile, metadata_revision, published_revision
        )
        agrees = (
            metadata_profile == mapped_profile
            and metadata_effective_revision == mapped_revision
        )
        if agrees:
            # (4) Agreement is not a conflict. Without this, `reject` would fail every
            # document the SDK stamped correctly and the conflict metric would fire
            # constantly on the harmless case. Agreement is judged on the EFFECTIVE
            # revision on both sides, so an upload naming only a profile agrees with
            # an unpinned mapping on that profile -- and conflicts with one pinned to
            # anything other than what is published, which is the intended reading:
            # that upload asked for the published body and the mapping says otherwise.
            assignment = _from_mapping(
                False,
                f"Prefix mapping {prefix!r} and {claimant} both specify profile "
                f"{mapped_profile!r}"
                + (f" r{mapped_revision}." if mapped_revision is not None else "."),
            )
        elif precedence == PRECEDENCE_REJECT:
            # (5) reject
            return ConfigAssignment(
                source=SOURCE_REJECTED,
                mapping_prefix=prefix,
                conflict=True,
                rejected=True,
                reason=(
                    f"Refused: this object was uploaded to {prefix!r}, which is "
                    f"mapped to Configuration Profile {mapped_profile!r}"
                    + (f" r{mapped_revision}" if mapped_revision is not None else "")
                    + (
                        f", but {claimant} names "
                        if claim_attribute
                        else ", but it carries conflicting upload metadata naming "
                    )
                    + f"{metadata_profile!r}"
                    # The EFFECTIVE revision, not the raw one. Agreement above is
                    # judged on the effective revision, so when the profiles match
                    # the revisions must be what differ -- and interpolating a raw
                    # `None` would print the same profile on both sides of a
                    # conflict message with nothing to distinguish them.
                    + (
                        f" r{metadata_effective_revision}"
                        if metadata_effective_revision is not None
                        else ""
                    )
                    + ". That mapping is configured to refuse conflicting "
                    "submissions rather than choose between them."
                ),
            )
        elif precedence == PRECEDENCE_METADATA:
            assignment = ConfigAssignment(
                profile=metadata_profile,
                # The RAW revision, not the effective one. The effective value
                # exists for the agreement comparison above and must not escape
                # into the assignment: this branch resolves to the upload's own
                # profile, and `_from_metadata` passes an absent revision through
                # unpinned for the reason `_active` states -- pinning one the
                # uploader did not name is choosing for them. Using the effective
                # value here would mean the same request (a profile, no revision)
                # got pinned or not depending on whether a mapping it BEAT happened
                # to cover the prefix, which is visible on the tracking row and in
                # the dry run.
                revision=coerce_int(metadata_revision)
                if metadata_revision is not None
                else None,
                source=SOURCE_ATTRIBUTE_MAPPING if claim_attribute else SOURCE_METADATA,
                mapping_attribute=claim_attribute,
                # The prefix is recorded even though the mapping lost, because "a
                # mapping was consulted and deferred" is a different fact from "no
                # mapping matched", and only the first explains a surprising profile.
                mapping_prefix=prefix,
                conflict=True,
                reason=(
                    f"Prefix mapping {prefix!r} assigns profile {mapped_profile!r}, "
                    f"but it is configured to defer to upload metadata, so the "
                    + (
                        f"profile {metadata_profile!r} named by {claimant} was used."
                        if claim_attribute
                        else f"upload's profile {metadata_profile!r} was used."
                    )
                ),
            )
        else:
            assignment = _from_mapping(
                True,
                f"Prefix mapping {prefix!r} assigned profile {mapped_profile!r}"
                + (f" r{mapped_revision}" if mapped_revision is not None else "")
                + (
                    f"; the profile {metadata_profile!r} named by {claimant} was "
                    if claim_attribute
                    else f"; the upload's own profile {metadata_profile!r} was "
                )
                + "ignored because the mapping takes precedence.",
            )

    return assignment


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


class PrefixMappingStore:
    """Reads and writes the single aggregate mapping item.

    ``table`` is a ``boto3.resource("dynamodb").Table``. Pass the region through when
    building that resource outside Lambda: a region-less client resolves a table *by
    name* in whatever region the ambient credentials land in, which writes another
    stack's routing table and reports success.
    """

    #: Where the store lives in the Configuration table, and what it holds. A
    #: subclass (``attribute_mappings.AttributeMappingStore``) overrides these to
    #: keep a second kind of mapping in an item and a change log of its own, with
    #: the same concurrency, history and bounds.
    INDEX_KEY = PREFIX_MAP_INDEX_KEY
    ENTRIES_ATTRIBUTE = MAPPINGS_ATTRIBUTE
    HISTORY_HEAD = HISTORY_HEAD_KEY
    HISTORY_PREFIX = HISTORY_KEY_PREFIX
    MAX_ENTRIES = MAX_MAPPINGS
    KIND = "configuration prefix mappings"

    def __init__(self, table: Any):
        self.table = table

    # ----- what an entry is (overridden by a subclass) ----------------------

    @staticmethod
    def _normalize(entry: Mapping[str, Any]) -> Dict[str, Any]:
        return normalize_entry(entry)

    @staticmethod
    def _sort(entries: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        return sort_entries(entries)

    @staticmethod
    def _identity(entry: Mapping[str, Any]) -> str:
        return entry["prefix"]

    def _history_key(self, seq: int) -> Dict[str, str]:
        return {"Configuration": f"{self.HISTORY_PREFIX}{int(seq):012d}"}

    # ----- plumbing --------------------------------------------------------

    @classmethod
    def index_key(cls) -> Dict[str, str]:
        return {"Configuration": cls.INDEX_KEY}

    def _read_item(self, *, consistent: bool) -> Dict[str, Any]:
        """The aggregate item, or ``{}`` when it has never been written.

        ⚠️ A ``ClientError`` **propagates**, deliberately, and this is the one place
        where this store must not copy ``ConfigRevisionStore._read_index_item`` — that
        one logs and returns ``{}``. There it is harmless, because every mutation it
        feeds returns ``None`` when its target revision is absent, so nothing is
        written. Here a ``put`` appends unconditionally, so swallowing a throttle or a
        transient 5xx would turn one admin's write into "the mapping list is now
        exactly this one entry", silently deleting every other mapping, and report
        success. Read failures are handled by the *caller*, which knows whether it is
        on the ingest path (fall open, emit a metric) or the admin path (refuse).
        """
        response = self.table.get_item(Key=self.index_key(), ConsistentRead=consistent)
        return response.get("Item") or {}

    # ----- reads -----------------------------------------------------------

    def list(self, *, consistent: bool = True) -> List[Dict[str, Any]]:
        """Every mapping, normalized and ordered most-specific-first.

        Consistent by default: the ingest path must see an admin's change
        immediately, and an admin reading back their own write must see it. Raises on
        a read failure — see :meth:`_read_item`.
        """
        item = self._read_item(consistent=consistent)
        return self._sort(item.get(self.ENTRIES_ATTRIBUTE) or [])

    def get(self, prefix: str) -> Optional[Dict[str, Any]]:
        """One mapping by its prefix, which is its identity."""
        for entry in self.list():
            if entry["prefix"] == prefix:
                return entry
        return None

    # ----- writes ----------------------------------------------------------

    def _rewrite(
        self,
        mutate: Callable[[List[Dict[str, Any]]], Any],
        *,
        actor: Optional[str] = None,
    ) -> None:
        """Read-modify-write the entry list, guarded by ``IndexSeq`` with one retry.

        ``mutate(entries)`` returns the new list, or ``None`` to abort without
        writing. Raises :class:`PrefixMappingConflict` when a concurrent write wins
        twice, rather than returning a boolean a caller might only log.

        The aggregate update, the history head's advance and the history record are
        one ``TransactWriteItems``, so the change and its record cannot diverge: if
        the record cannot be written, neither is the mapping. Both condition checks
        -- the aggregate's ``IndexSeq`` and the head's ``LastSeq`` -- are what a
        concurrent writer trips, and either one means "re-read and retry".
        """
        for attempt in (1, 2):
            item = self._read_item(consistent=True)
            entries = [
                self._normalize(e) for e in item.get(self.ENTRIES_ATTRIBUTE) or []
            ]
            seq = coerce_int(item.get(SEQ_ATTRIBUTE))
            updated = mutate(entries)
            if updated is None:
                return
            if len(updated) > self.MAX_ENTRIES:
                raise ValueError(
                    f"This deployment allows at most {self.MAX_ENTRIES} {self.KIND} "
                    f"and this change would make {len(updated)}. "
                    f"Delete one before adding another."
                )
            head = (
                self.table.get_item(
                    Key={"Configuration": self.HISTORY_HEAD}, ConsistentRead=True
                ).get("Item")
                or {}
            )
            last = coerce_int(head.get(HISTORY_SEQ_ATTRIBUTE))
            now = _now()
            record = {
                **self._history_key(last + 1),
                "Seq": last + 1,
                "Timestamp": now,
                "Actor": _truncate_bytes(actor or "system", _MAX_ACTOR_LEN),
                "Changes": describe_changes(
                    entries,
                    [self._normalize(e) for e in updated],
                    identity=self._identity,
                ),
            }
            table_name = self.table.name
            try:
                self.table.meta.client.transact_write_items(
                    TransactItems=[
                        {
                            "Update": {
                                "TableName": table_name,
                                "Key": self.index_key(),
                                "UpdateExpression": (
                                    f"SET {self.ENTRIES_ATTRIBUTE} = :m, UpdatedAt = :ts, "
                                    f"{SEQ_ATTRIBUTE} = :next"
                                ),
                                "ConditionExpression": (
                                    f"attribute_not_exists({SEQ_ATTRIBUTE}) OR "
                                    f"{SEQ_ATTRIBUTE} = :seq"
                                ),
                                "ExpressionAttributeValues": {
                                    ":m": updated,
                                    ":ts": now,
                                    ":seq": seq,
                                    ":next": seq + 1,
                                },
                            }
                        },
                        {
                            "Update": {
                                "TableName": table_name,
                                "Key": {"Configuration": self.HISTORY_HEAD},
                                "UpdateExpression": f"SET {HISTORY_SEQ_ATTRIBUTE} = :n",
                                "ConditionExpression": (
                                    f"attribute_not_exists({HISTORY_SEQ_ATTRIBUTE}) OR "
                                    f"{HISTORY_SEQ_ATTRIBUTE} = :last"
                                ),
                                "ExpressionAttributeValues": {
                                    ":n": last + 1,
                                    ":last": last,
                                },
                            }
                        },
                        {
                            "Put": {
                                "TableName": table_name,
                                "Item": record,
                                # Append-only: a record is never overwritten.
                                "ConditionExpression": (
                                    "attribute_not_exists(Configuration)"
                                ),
                            }
                        },
                    ]
                )
                return
            except ClientError as e:
                if (
                    e.response.get("Error", {}).get("Code")
                    != "TransactionCanceledException"
                ):
                    raise
                reasons = [
                    (r or {}).get("Code")
                    for r in e.response.get("CancellationReasons") or []
                ]
                # Only a race is worth retrying: a lost condition, or DynamoDB's
                # own TransactionConflict when two transactions overlap on the
                # same item. Anything else -- a validation failure, a throttle --
                # is raised as it is rather than reported as a concurrent edit.
                if reasons and any(
                    code not in (None, "None", *_RACE_CANCELLATION_CODES)
                    for code in reasons
                ):
                    raise
                # The aggregate and the head both held and only the record's
                # append-only condition failed: a record already exists at the
                # sequence the head says is next, so the head is behind the log
                # (it was deleted or rewound by hand). Retrying cannot fix that,
                # and calling it a concurrent edit would send the admin the wrong
                # way.
                if (
                    len(reasons) == 3
                    and reasons[2] == "ConditionalCheckFailed"
                    and all(code in (None, "None") for code in reasons[:2])
                ):
                    raise PrefixMappingHistoryCorrupt(
                        f"The configuration prefix mapping change log already holds "
                        f"record {last + 1}, which its head item says is the next "
                        f"one to write, so the head item "
                        f"({self.HISTORY_HEAD}) has been altered outside this "
                        f"solution. No change was saved. Restore the head's "
                        f"{HISTORY_SEQ_ATTRIBUTE} to the highest record number."
                    ) from e
                logger.info(
                    "The configuration prefix mapping index changed underneath us "
                    f"(attempt {attempt}); retrying"
                )
        raise PrefixMappingConflict(
            "Another administrator changed the configuration prefix mappings while "
            "this change was being saved. Reload and try again."
        )

    def history(
        self,
        prefix: Optional[str] = None,
        *,
        limit: int = DEFAULT_HISTORY_PAGE,
        before: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Change records, newest first, optionally only those touching ``prefix``.

        Returns ``{"entries": [...], "nextBefore": <seq or None>}``. Each entry is
        one changed mapping: ``seq``, ``timestamp``, ``actor``, ``prefix``,
        ``action`` and the entry ``before`` and ``after``. ``nextBefore`` is the
        cursor for the next page and ``None`` when the log is exhausted.

        At most ``MAX_HISTORY_EXAMINED`` records are read per call, so a filtered
        read of a long log returns a short (possibly empty) page with a cursor
        rather than reading the whole log. Raises on a read failure, like every
        other read here.
        """
        limit = max(1, min(int(limit or DEFAULT_HISTORY_PAGE), MAX_HISTORY_PAGE))
        head = (
            self.table.get_item(
                Key={"Configuration": self.HISTORY_HEAD}, ConsistentRead=True
            ).get("Item")
            or {}
        )
        top = coerce_int(head.get(HISTORY_SEQ_ATTRIBUTE))
        if before is not None:
            top = min(top, int(before) - 1)
        entries: List[Dict[str, Any]] = []
        cursor = top
        examined = 0
        client = self.table.meta.client
        table_name = self.table.name
        while cursor >= 1 and len(entries) < limit and examined < MAX_HISTORY_EXAMINED:
            low = max(1, cursor - _BATCH_GET_LIMIT + 1)
            keys = [self._history_key(n) for n in range(cursor, low - 1, -1)]
            found: List[Dict[str, Any]] = []
            request: Dict[str, Any] = {
                table_name: {"Keys": keys, "ConsistentRead": True}
            }
            for _ in range(5):
                response = client.batch_get_item(RequestItems=request)
                found.extend(response.get("Responses", {}).get(table_name, []))
                request = response.get("UnprocessedKeys") or {}
                if not request:
                    break
            if request:
                raise RuntimeError(
                    "Could not read the configuration prefix mapping history: "
                    "DynamoDB left keys unprocessed after retrying"
                )
            records = sorted(
                (normalize_history_record(r, self._normalize) for r in found),
                key=lambda r: r["seq"],
                reverse=True,
            )
            for record in records:
                for change in record["changes"]:
                    if prefix is not None and change["prefix"] != prefix:
                        continue
                    entries.append(
                        {
                            "seq": record["seq"],
                            "timestamp": record["timestamp"],
                            "actor": record["actor"],
                            **change,
                        }
                    )
                if len(entries) >= limit:
                    cursor = record["seq"] - 1
                    break
            else:
                cursor = low - 1
            examined += len(keys)
        return {"entries": entries, "nextBefore": cursor + 1 if cursor >= 1 else None}

    def put(
        self,
        prefix: str,
        config_profile: str,
        *,
        config_revision: Optional[int] = None,
        metadata_precedence: str = DEFAULT_PRECEDENCE,
        enabled: bool = True,
        description: Optional[str] = None,
        actor: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create or replace the mapping for ``prefix``. Returns the stored entry.

        ``prefix`` is stored exactly as given — see :func:`match_kind`; the trailing
        slash is the prefix/exact mode selector, so normalizing it would silently
        change what the admin asked for. Validate with
        :func:`prefix_rejection_reason` first.
        """
        rejection = prefix_rejection_reason(prefix)
        if rejection:
            raise ValueError(rejection)
        if not config_profile:
            raise ValueError("A Configuration Profile is required.")
        if len(config_profile.encode("utf-8")) > _MAX_PROFILE_LEN:
            raise ValueError(
                f"A Configuration Profile name may be at most {_MAX_PROFILE_LEN} bytes."
            )
        if metadata_precedence not in PRECEDENCE_VALUES:
            raise ValueError(
                f"Unknown conflict mode {metadata_precedence!r}; expected one of "
                f"{', '.join(PRECEDENCE_VALUES)}."
            )

        stored: Dict[str, Any] = {}

        def mutate(entries: List[Dict[str, Any]]):
            previous = next((e for e in entries if e["prefix"] == prefix), None)
            entry = normalize_entry(
                {
                    "prefix": prefix,
                    "configProfile": config_profile,
                    "configRevision": config_revision,
                    "metadataPrecedence": metadata_precedence,
                    "enabled": enabled,
                    "description": description,
                    # Creation provenance survives an edit; an audit trail that an
                    # update overwrites is not one.
                    "createdAt": (previous or {}).get("createdAt") or _now(),
                    "createdBy": (previous or {}).get("createdBy") or actor or "system",
                    "updatedAt": _now(),
                    "updatedBy": actor or "system",
                }
            )
            stored.update(entry)
            remaining = [e for e in entries if e["prefix"] != prefix]
            return sort_entries([*remaining, entry])

        self._rewrite(mutate, actor=actor)
        logger.info(
            f"Configuration prefix mapping {prefix!r} -> {config_profile!r}"
            + (
                f" r{config_revision}"
                if config_revision is not None
                else " (published)"
            )
            + f", conflict mode {metadata_precedence!r}, by {actor or 'system'}"
        )
        return stored

    def delete(self, prefix: str, *, actor: Optional[str] = None) -> bool:
        """Remove the mapping for ``prefix``. Returns whether one was there.

        ⚠️ The answer is **"no such mapping remains"**, not "this call removed it".
        ``_rewrite`` may make several passes under optimistic concurrency, and a
        concurrent delete of the same prefix can win in between; the flag is taken
        from the LAST pass for that reason, so a losing race reports ``False``
        rather than claiming a removal it did not perform. The caller's remedy is
        the same either way -- ``handle_delete_prefix_mapping`` turns ``False`` into
        "no configuration prefix mapping for '<prefix>'", which is true.

        Deliberately does **not** unpin a revision this mapping pinned. A test run may
        have pinned the same revision, and nothing records which referent set the
        flag, so unpinning here could delete a configuration another feature still
        needs. Unpinning is an admin's explicit ``deleteConfigProfileRevision``.
        """
        found = {"value": False}

        def mutate(entries: List[Dict[str, Any]]):
            remaining = [e for e in entries if e["prefix"] != prefix]
            if len(remaining) == len(entries):
                # Re-set, not left latched from an earlier pass: the entry is gone
                # as of the pass that won, which is the state this returns.
                found["value"] = False
                return None
            found["value"] = True
            return remaining

        self._rewrite(mutate, actor=actor)
        if found["value"]:
            logger.info(f"Deleted configuration prefix mapping {prefix!r}")
        return found["value"]

    def profiles_in_use(self) -> List[str]:
        """Every profile some mapping names, for the delete-a-profile guard.

        Deleting a profile drops all of its revision bodies regardless of whether a
        mapping pinned one, so a mapping must not be allowed to outlive its profile:
        it would point at something ``ConfigurationManager`` cannot resolve and the
        documents would silently run under the default configuration.
        """
        return sorted({e["configProfile"] for e in self.list() if e["configProfile"]})
