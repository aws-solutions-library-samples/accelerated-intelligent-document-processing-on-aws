# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Which S3 bucket and key an API resolver may act on.

Several UI operations take an S3 location from the request: a read path that proxies
an object's bytes, and two write paths that mint a presigned upload or copy a bundled
sample. In each case the resolver's execution role is broader than any one request
needs — it holds read or write on every bucket the deployment uses — so the argument
has to be constrained by the resolver, and the constraint has to be the same one
everywhere. Two controls, deliberately separate because they answer different
questions:

**The bucket allow-list** bounds *which* bucket. Without it any of these operations
is a generic S3 gadget for whatever its role can reach, including a bucket in another
deployment that a cross-account policy happens to permit. An empty allow-list fails
CLOSED: the resolver code and the environment variables that configure it are one
CloudFormation resource, deployed together, so an empty set is a template fault, and
reading a template fault as "allow every bucket this role can reach" turns the fault
into the gadget the list exists to prevent.

**The write-once key rule** bounds *where in* the bucket a write may land, and applies
to write paths only. Some prefixes hold objects whose integrity comes from the key
rather than from anything checked at read time: the object at a given key is written
exactly once, and every later reader treats it as the record of what happened. A write
that could land on one of those keys could rewrite history that is not re-derivable,
which is a different failure from writing somewhere merely inconvenient. Reads of
those prefixes are legitimate and are not restricted — the configuration UI reads
revision bodies, the version viewer reads run manifests — so only the write paths
consult this.

``WRITE_ONCE_KEY_RULES`` is the class, not a list of instances: add an entry when a new
store's integrity depends on its keys never being rewritten, and cite where that
property is documented so the entry can be checked rather than trusted.
"""

from __future__ import annotations

import os
import re
from typing import Iterable, Mapping, Optional, Set


class ResourceAccessDenied(PermissionError):
    """A refusal by a per-object control rather than by the caller's group.

    Declared here rather than imported from :mod:`idp_common.api_adapter`, which
    holds the canonical class, and the reason is this module's vendoring: it is
    copied **byte-identically** into resolver packages that carry no ``idp_common``
    layer (``scripts/tests/test_s3_targets_vendored.py`` enforces the copy is
    identical), so an import that resolves inside the package would fail inside the
    copy, and a conditional import would make the two declarations differ.

    Declaring it twice is sound rather than merely tolerable, because the consumer
    is across a process boundary: the dispatcher recognises this refusal by its
    class **NAME**, since a resolver reached through ``lambda:Invoke`` surfaces its
    exception as the ``errorType`` string and the class object never crosses that
    boundary. ``ResourceNotFound`` and ``AuthorizationError`` are already declared
    this way elsewhere in the tree for the same reason.

    It must stay a ``PermissionError`` subclass and its messages must keep the
    ``Unauthorized`` prefix — those are what map the refusal to 403 rather than 500
    on the two in-process mappings and on a dispatcher that predates the class. See
    :class:`idp_common.api_adapter.ResourceAccessDenied` for what the label means
    and why an unattributed refusal is read strictly.
    """


# Environment variables that name a bucket this deployment owns. A name that is
# unset simply contributes nothing — the set is the intersection of what the code
# knows about and what the template wired.
BUCKET_ENV_NAMES = frozenset(
    {
        "INPUT_BUCKET",
        "OUTPUT_BUCKET",
        "CONFIGURATION_BUCKET",
        "EVALUATION_BASELINE_BUCKET",
        "REPORTING_BUCKET",
        "TEST_SET_BUCKET",
        "DISCOVERY_BUCKET",
        "WORKING_BUCKET",
    }
)


def resolve_allowed_buckets(
    env: Optional[Mapping[str, str]] = None,
    names: Iterable[str] = BUCKET_ENV_NAMES,
) -> Set[str]:
    """The bucket names this deployment wired, as a set.

    Blank values are dropped, whitespace included: a variable set to ``""`` or to
    ``"   "`` is not a wired bucket. Without the strip, a whitespace-only value makes
    the set non-empty, so the fail-closed branch does not fire and the log line claims
    a configured allow-list — no real bucket would match it, but the operator is told
    the wrong thing about why.
    """
    source = os.environ if env is None else env
    return {source[name].strip() for name in names if (source.get(name) or "").strip()}


def assert_bucket_allowed(
    bucket: str,
    allowed: Set[str],
    *,
    logger=None,
) -> None:
    """Refuse ``bucket`` unless it is one this deployment owns.

    Raises a ``PermissionError``, which ``http_api_dispatcher`` maps to **HTTP 403**
    with ``errorType: "Unauthorized"`` — the marker the UI keys on. It must be a
    ``PermissionError`` and its message must keep the ``Unauthorized`` prefix: the
    dispatcher chooses a status from the exception's class name, falling back to an
    anchored message prefix, and a refusal that loses both arrives as a 500. Neither
    message names the bucket, the allow-list, or whether the bucket exists, so
    fixing a status code does not build an enumeration oracle; the allow-list goes to
    the log for whoever triages the 403.

    ⚠️ The two refusals are deliberately **different classes**, and the split is
    "is this a decision about the object the caller named?":

    * a bucket outside the allow-list is a **per-object** refusal — the caller's
      groups were fine and this bucket is not theirs to reach — so it raises
      :class:`~idp_common.api_adapter.ResourceAccessDenied`, which the dispatcher
      labels ``authzControl: "resource"``. That label is what lets the live RBAC
      matrix tell this apart from a group refusal instead of reporting the
      allow-list working as a group-check failure (issue #1308);
    * an **empty** allow-list is a deployment fault rather than a decision about
      anything the caller sent, so it stays a bare ``PermissionError``. The
      dispatcher cannot attribute that, labels it ``"resolver"``, and every
      consumer reads an unattributed refusal as the strict verdict — which is the
      right outcome for a template fault: it stays visible.

    Both are 403 with ``errorType: "Unauthorized"`` and the messages are unchanged,
    so nothing a client sees differs.
    """
    if not allowed:
        if logger is not None:
            # ERROR, not WARNING: an empty allow-list is a build fault rather than a
            # policy decision, the same reasoning as authz.py's DENY_ALL_MARKER.
            logger.error(
                "No bucket allow-list configured (none of %s are set); refusing "
                "every request. This is a deployment fault — the template must set "
                "the bucket environment variables.",
                sorted(BUCKET_ENV_NAMES),
            )
        raise PermissionError(
            "Unauthorized: S3 access is not configured for this deployment."
        )
    if bucket not in allowed:
        if logger is not None:
            logger.warning(
                "Rejecting request for bucket %r (not in allow-list %s).",
                bucket,
                sorted(allowed),
            )
        raise ResourceAccessDenied(
            "Unauthorized: requested bucket is not accessible from this deployment."
        )


# Keys whose integrity comes from the key itself: written once, then read as the
# record of what happened. Each entry cites where that property is documented, so a
# reviewer can check the claim rather than take the pattern on trust.
#
#   config_revisions/<profile>/<nnnnnn>.json.gz
#       "Because the revision number is part of the key, each object is write-once —
#       immutability comes from the key" (idp_common/config/revisions.py).
#
#   <document-key>/runs/<run_id>/manifest.json
#       One manifest per completed processing run, pinning the S3 object versions
#       that run produced; `run_id` is unique per execution
#       (idp_common/document_versions.py). It is what the version viewer and the
#       version comparison read to say what a past run produced. The pattern allows
#       any depth between `runs/` and the manifest because `list_run_ids` does: it
#       takes everything between the two as the run id, so a rule that insisted on one
#       segment would leave a deeper key writable AND readable back as a run.
#
#   <test_set_id>/versions/<n>/baseline/**
#       The labels a published test-set version was scored against, snapshotted so
#       that "the version number now refers to bytes" rather than to a DynamoDB row
#       (test_set_resolver/index.py). test_file_copier prefers this snapshot over the
#       live baseline whenever it exists, so a run stamped with that version is scored
#       against it. Not re-derivable: the live baseline moves on as annotation
#       continues. Guarded at DIRECTORY scope, because unlike the two above it holds
#       many objects under arbitrary sub-keys.
WRITE_ONCE_KEY_RULES = (
    (
        re.compile(r"^config_revisions/"),
        "configuration revision bodies",
    ),
    (
        re.compile(r"(^|/)runs/.+/manifest\.json$"),
        "document processing-run manifests",
    ),
    (
        re.compile(r"^[^/]+/versions/[0-9]+/baseline/"),
        "published test-set version baselines",
    ),
)

# Why the run rule names the manifest object and not the whole `runs/<run_id>/`
# directory: `manifest.json` is the only object written there, and a document key can
# legitimately contain `runs` as a path segment (`2026/runs/january/report.pdf`).
# Widening to the directory would refuse those uploads to protect keys that nothing
# writes — a control whose false positives are the live path it is meant to guard. If
# a second object is ever written under a run prefix, widen this and say so here.


# A requested key is not always what S3 ends up accepting: for some key forms the
# signed policy permits a range of keys rather than the one named. So a rule applied
# to the key AS WRITTEN can be applied to something other than what the write can
# reach, and the rules below have to see the resolved form instead.
_FILENAME_VARIABLE = "${filename}"


def effective_key(key: str):
    """What S3 will accept for ``key``: ``("exact", k)`` or ``("prefix", p)``.

    Derived from S3's own handling rather than from a pattern match on the written
    key, so a new key form is resolved here rather than needing a rule of its own.
    """
    if _FILENAME_VARIABLE in key:
        return "prefix", key.split(_FILENAME_VARIABLE, 1)[0]
    return "exact", key


def write_once_reason(key: str) -> Optional[str]:
    """What write-once store ``key`` belongs to, or ``None`` if it belongs to none."""
    for pattern, what in WRITE_ONCE_KEY_RULES:
        if pattern.search(key):
            return what
    return None


def assert_key_writable(key: str, *, logger=None) -> None:
    """Refuse a write that would land on a write-once key.

    Write paths only. Reads of these prefixes are legitimate — the configuration UI
    reads revision bodies and the version viewer reads run manifests — so the read
    path deliberately does not call this.
    """
    kind, value = effective_key(key)
    if kind != "exact":
        # The request asks for a grant over a prefix rather than for one object, so
        # there is no definite key to evaluate the rules against and every key under
        # `value` would be permitted. Every caller of these operations names a
        # concrete object, so this is refused rather than analysed: supporting it would
        # mean deciding, for each rule, whether the requested prefix can reach it.
        if logger is not None:
            logger.warning(
                "Rejecting a write that would grant a whole prefix rather than one "
                "object (effective prefix %r)",
                value,
            )
        raise PermissionError("Unauthorized: an upload must name a single object.")
    what = write_once_reason(value)
    if what is None:
        return
    if logger is not None:
        logger.warning("Rejecting upload to a write-once key (%s): %r", what, value)
    # Per-object, by the same rule as the allow-list refusal above: the decision is
    # about the key the caller named, not about their groups. The refusal one line
    # up — "an upload must name a single object" — is argument shape rather than a
    # decision about an object, so it keeps the unattributed class.
    raise ResourceAccessDenied(
        "Unauthorized: that location is reserved and cannot be written to."
    )


# ---------------------------------------------------------------------------
# Key shape, shared by every operation that builds or accepts an object key from
# request arguments: the object-read path, the presigned-upload paths and the
# test-set zip extractor. One rule rather than one per call site, because a key
# shape one path refuses and another accepts is a route around the stricter one.
# ---------------------------------------------------------------------------

# Segments that make a key non-canonical: an empty one (from a leading `/`, a
# trailing `/` or an internal `//`), or a relative-path segment. Each of these
# names, to a human or to a normalising intermediary, a different key from the
# one a prefix rule was evaluated against.
NON_CANONICAL_SEGMENTS = frozenset({"", ".", ".."})

# C0 control characters and DEL. None of them is a character a browser, the SDK
# or the CLI puts in a file name, and a key carrying one renders differently in a
# log line, a console and a listing from the bytes S3 stores.
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


def non_canonical_segment(key: str) -> bool:
    """Whether ``key`` has an empty, ``.`` or ``..`` path segment."""
    return any(segment in NON_CANONICAL_SEGMENTS for segment in key.split("/"))


def assert_object_name(name: str, *, what: str = "fileName") -> None:
    """Refuse a file name that is not a single, plain key segment.

    For an argument that is meant to name one object inside a destination the
    resolver chose: a path separator in it is a request to choose the destination
    as well, which is the decision the argument exists to leave to the resolver.
    Raises ``ValueError`` (HTTP 400): the argument is malformed, and saying so
    discloses nothing about what exists.
    """
    if not isinstance(name, str) or not name:
        raise ValueError(f"{what} is required")
    if "/" in name or "\\" in name:
        raise ValueError(f"{what} must be a file name, not a path")
    if name in NON_CANONICAL_SEGMENTS or _CONTROL_CHARACTERS.search(name):
        raise ValueError(f"{what} is not a valid file name")


def assert_relative_key(key: str, *, what: str = "key") -> None:
    """Refuse a key that is not a canonical relative path.

    Every segment non-empty and none of them ``.`` or ``..``; no backslash and no
    control character anywhere. For keys a write path builds from request
    arguments, and for paths taken from an archive. Raises ``ValueError``.
    """
    if not isinstance(key, str) or not key:
        raise ValueError(f"{what} is required")
    if non_canonical_segment(key) or "\\" in key or _CONTROL_CHARACTERS.search(key):
        raise ValueError(f"{what} is not a canonical relative path")


# `type/subtype`, optionally followed by `;` parameters. Each half is drawn from a
# subset of the RFC 9110 token characters; a type outside it parses as `None`, which
# both consumers treat as unknown (served as a download, or refused on upload).
_MEDIA_TYPE_PART = r"[A-Za-z0-9!#$&^_.+-]+"
_MEDIA_TYPE = re.compile(rf"^({_MEDIA_TYPE_PART})/({_MEDIA_TYPE_PART})$")


def media_type(content_type: Optional[str]) -> Optional[str]:
    """The lowercased ``type/subtype`` of ``content_type``, or ``None``.

    ``None`` for anything that does not parse as one media type: a missing value,
    trailing junk (``text/html,``), a list, whitespace inside the type. A caller
    deciding how a browser will treat the bytes must treat ``None`` as "unknown",
    never as "not one of the dangerous types": a browser sniffs a value it cannot
    parse, so a near-miss of a blocked type is as dangerous as the type itself.
    """
    if not isinstance(content_type, str):
        return None
    match = _MEDIA_TYPE.match(content_type.split(";", 1)[0].strip())
    if not match:
        return None
    return f"{match.group(1)}/{match.group(2)}".lower()


# How a browser may be handed a stored object. An ALLOW-list, because the property
# that matters is "rendering this cannot run script", and a list of types that CAN
# is never complete: `text/xml`, `application/xml`, `image/svg+xml`, `text/xsl`,
# `application/xhtml+xml`, `application/xslt+xml` and every `+xml` suffix all render
# as active documents, and a new spelling would be served inline the day it appeared.
#
#   INLINE_SAFE_MEDIA_TYPES   rendered in-page by the document viewer: a PDF, a
#                             raster image, plain or tabular text, JSON. None of
#                             these executes anything when a browser displays it.
#   DOWNLOAD_MEDIA_TYPES      document formats the pipeline accepts that a browser
#                             does not render (Office files) plus the generic binary
#                             type. Stored and served as they are, always as a
#                             download.
#
# Anything else is stored as `application/octet-stream` by the upload paths and
# served as an attachment by the read paths.
INLINE_SAFE_MEDIA_TYPES = frozenset(
    {
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "image/bmp",
        "image/tiff",
        "text/plain",
        "text/csv",
        "text/markdown",
        "application/json",
    }
)
DOWNLOAD_MEDIA_TYPES = frozenset(
    {
        "application/octet-stream",
        "application/msword",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/zip",
    }
)
GENERIC_BINARY_TYPE = "application/octet-stream"

# The one parameter kept on a stored or served type. Any other parameter is dropped,
# because a browser does not read a Content-Type the way `media_type` does: a value
# such as `text/plain;x,text/html` is read as `text/html`.
_CHARSET_PARAMETER = re.compile(r"^\s*charset=([A-Za-z0-9._-]+)\s*$", re.IGNORECASE)


def is_inline_safe(content_type: Optional[str]) -> bool:
    """Whether a browser may be told to render ``content_type`` in-page."""
    return media_type(content_type) in INLINE_SAFE_MEDIA_TYPES


def safe_content_type(content_type: Optional[str]) -> str:
    """The Content-Type to store or serve for an object declared as ``content_type``.

    The declared type, reduced to ``type/subtype`` plus at most a ``charset``, when it
    is one of :data:`INLINE_SAFE_MEDIA_TYPES` or :data:`DOWNLOAD_MEDIA_TYPES`;
    :data:`GENERIC_BINARY_TYPE` for anything else, including a value that does not
    parse. Both write paths store this rather than what the request named, and the
    read path serves it, so no stored object reaches a browser labelled as a type
    that runs script.
    """
    parsed = media_type(content_type)
    if parsed not in INLINE_SAFE_MEDIA_TYPES and parsed not in DOWNLOAD_MEDIA_TYPES:
        return GENERIC_BINARY_TYPE
    _, _, parameters = str(content_type).partition(";")
    charset = _CHARSET_PARAMETER.match(parameters) if parameters else None
    if charset and parsed.startswith("text/"):
        return f"{parsed}; charset={charset.group(1).lower()}"
    return parsed


def response_content_disposition(content_type: Optional[str]) -> str:
    """``inline`` for an inline-safe type, ``attachment`` for everything else.

    Always one or the other: with no disposition the browser decides from the
    Content-Type alone, so declining to say ``inline`` is not saying ``attachment``.
    """
    return "inline" if is_inline_safe(content_type) else "attachment"


def assert_destination_bucket(
    bucket: str,
    destination_names: Iterable[str],
    env: Optional[Mapping[str, str]] = None,
    *,
    logger=None,
) -> None:
    """Refuse ``bucket`` unless it is one of the buckets this operation writes.

    ``destination_names`` are environment-variable names from
    :data:`BUCKET_ENV_NAMES`. The deployment allow-list answers "is this bucket
    ours"; this answers "is it one this operation is for". The difference matters
    for a role that holds write on every bucket: without it, an upload operation
    meant for documents can place objects in the Configuration bucket's library
    and sample key spaces, or in a test set, which no operation is meant to write
    from a browser.
    """
    permitted = resolve_allowed_buckets(env, names=destination_names)
    if bucket in permitted:
        return
    if logger is not None:
        logger.warning(
            "Rejecting a write to bucket %r: not a destination of this operation (%s).",
            bucket,
            sorted(destination_names),
        )
    raise ResourceAccessDenied(
        "Unauthorized: that location is reserved and cannot be written to."
    )


def assert_write_target_allowed(
    bucket: str,
    key: str,
    allowed: Set[str],
    *,
    logger=None,
) -> None:
    """Both controls, in the order a write path wants them.

    One call so a write path cannot acquire the bucket check and forget the key rule.
    """
    assert_bucket_allowed(bucket, allowed, logger=logger)
    assert_key_writable(key, logger=logger)
