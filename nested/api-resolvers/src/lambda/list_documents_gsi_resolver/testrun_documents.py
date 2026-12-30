# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Which documents a Test Studio run submitted, and who may read them.

A Test Studio run copies its test set's inputs into the pipeline under a
``<test_run_id>/`` prefix, and each copy is processed and tracked like any other
document. Those documents, their evaluation reports and the ground truth staged for
them in the Evaluation Baseline bucket are Test Studio data: the roles that do not
have Test Studio (in ``docs/rbac.md``, a Viewer or a Reviewer who holds none of the
groups in :data:`TEST_STUDIO_GROUPS`) are not shown them in a listing and are refused
them on a read, with the refusal an out-of-scope document gets.

**How a test-run document is recognised.** Three signals, the first two from the
document's own tracking row and the third from its key:

* ``TestSetId`` is set. The test runner and the labelling workflow write it.
* ``SubmissionSource`` is :data:`SUBMISSION_SOURCE_TEST_STUDIO`.
* The key's first folder names a test run with a ``testrun#<id>`` record in the
  tracking table. Only the test runner writes that record, so a customer folder that
  happens to look like a run id is not mistaken for one. This is what recognises a
  document stored before the row's markers were recorded.

The module depends on nothing but the standard library and
``idp_common.cognito_groups``, because the two document-list resolvers and the
object-read resolver carry no ``idp_common`` and vendor it verbatim, with a
byte-identical copy of ``cognito_groups.py`` beside it. A test in each of those
directories fails if its copy drifts from this file, and
``scripts/tests/test_cognito_groups_vendored.py`` fails if a copy of the parser
drifts or is missing.
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Mapping, Optional

# The one parser for the group claim, cognito_groups.py beside this file: in the
# library that is idp_common.cognito_groups, and a resolver that vendors this module
# (it carries no idp_common) vendors a byte-identical cognito_groups.py beside it,
# where the relative import has no package and the plain one finds the copy.
try:
    from .cognito_groups import groups_from_claim
except ImportError:  # pragma: no cover - only where the module is vendored
    from cognito_groups import groups_from_claim

#: ``SubmissionSource`` on a document the Test Studio copier submitted. The same
#: value as ``idp_common.config.prefix_mappings.SUBMISSION_SOURCE_TEST_STUDIO``,
#: restated so this module imports nothing.
SUBMISSION_SOURCE_TEST_STUDIO = "test-studio"

#: The groups that have Test Studio. An Admin or Author runs test sets; an Annotator
#: labels test-set documents, whose review copies carry ``TestSetId``. A caller in
#: none of them is not shown test-run documents and cannot read one.
TEST_STUDIO_GROUPS = ("Admin", "Author", "Annotator")

#: The tracking-table record the test runner writes for each run.
TEST_RUN_PK_PREFIX = "testrun#"
TEST_RUN_SK = "metadata"

#: The tracking-row attributes :func:`has_test_run_marker` reads, for a caller that
#: projects its read.
MARKER_ATTRIBUTES = ("TestSetId", "SubmissionSource")


def groups_from_claims(claims: Optional[Mapping[str, Any]]) -> list:
    """``cognito:groups`` from a claim set, in any form a transport sends.

    Read with ``idp_common.cognito_groups.groups_from_claim``: a list, the REST
    API's comma-joined string and the HTTP API's ``"[Admin Reviewer]"`` all read
    as the host's adapter reads them, and a malformed claim reads as no groups.
    """
    return groups_from_claim((claims or {}).get("cognito:groups"))


def may_read_test_run_documents(groups: Iterable[str]) -> bool:
    """Whether a caller in ``groups`` may list and read test-run documents."""
    return any(group in TEST_STUDIO_GROUPS for group in groups or ())


def has_test_run_marker(item: Optional[Mapping[str, Any]]) -> bool:
    """Whether a tracking row says, by its own attributes, that a run submitted it."""
    if not item:
        return False
    if item.get("TestSetId"):
        return True
    return item.get("SubmissionSource") == SUBMISSION_SOURCE_TEST_STUDIO


def candidate_run_id(object_key: Optional[str]) -> Optional[str]:
    """The test run ``object_key`` would belong to: its first folder, or ``None``.

    A key with no folder cannot be under a run's prefix. The answer is only a
    candidate; :func:`is_test_run_document` asks the tracking table whether that run
    exists.
    """
    run_id, separator, rest = (object_key or "").partition("/")
    if not separator or not run_id or not rest:
        return None
    return run_id


def run_record_key(run_id: str) -> dict:
    """The tracking-table key of the ``testrun#<id>`` record for ``run_id``."""
    return {"PK": f"{TEST_RUN_PK_PREFIX}{run_id}", "SK": TEST_RUN_SK}


def is_test_run_document(
    object_key: Optional[str],
    item: Optional[Mapping[str, Any]],
    run_exists: Callable[[str], bool],
) -> bool:
    """Whether the document tracked under ``object_key`` was submitted by a test run.

    ``item`` is its tracking row, or a projection of it holding
    :data:`MARKER_ATTRIBUTES`, or ``None`` when the caller has no row. ``run_exists``
    answers whether a ``testrun#<id>`` record exists; :class:`RunRecordLookup` is the
    memoised form. It is consulted only when the row's markers do not decide.
    """
    if has_test_run_marker(item):
        return True
    run_id = candidate_run_id(object_key)
    if run_id is None:
        return False
    return bool(run_exists(run_id))


class RunRecordLookup:
    """Answers "does this test run exist", one read per run id per instance.

    One instance per request, so a listing whose rows share a folder reads the run
    record once. ``table`` is a boto3 ``Table`` or a zero-argument callable returning
    one, so a request that never needs the read does not build a client. A read
    failure propagates: the caller's error handling turns it into a refusal or a
    server error, and reading a failure as "no such run" would be an allow.
    """

    def __init__(self, table: Any):
        self._table = table
        self._seen: dict = {}

    def __call__(self, run_id: str) -> bool:
        if run_id not in self._seen:
            # A table is recognised by what it does rather than by being callable,
            # since a test double for one is callable too.
            table = self._table if hasattr(self._table, "get_item") else self._table()
            response = table.get_item(
                Key=run_record_key(run_id), ProjectionExpression="PK"
            )
            self._seen[run_id] = "Item" in response
        return self._seen[run_id]

    @property
    def reads(self) -> int:
        """Run records this instance has read."""
        return len(self._seen)
