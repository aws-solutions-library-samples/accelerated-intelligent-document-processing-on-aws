# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What the live integration suite accepts from a stack, and how it picks a batch.

Kept out of the ``test_*`` modules so the offline suite can drive it with a fake
client (``tests/unit/test_live_selection.py``). The integration tests run only
against a deployed stack, so a wrong expectation in them is otherwise found only
when a release validation runs them against a stack configured differently from
the one the author had: a hand-typed list of five document states failed on the
first stack with review queues enabled, where a listed document was legitimately
``HITL_IN_PROGRESS``, and "no completed batches" turned the download test into a
skip on the same stack, because every document there was waiting for a reviewer.
"""

from dataclasses import dataclass
from typing import List, Optional

from idp_sdk.models.base import DocumentState

#: Every state the SDK can report for a document. Derived from the SDK's own enum,
#: which `tests/unit/test_models.py` holds to be a superset of the runtime's
#: `idp_common.models.Status`, so a state the pipeline gains is accepted here
#: without an edit. Never a hand list: that is the defect this module replaces.
REPORTABLE_DOCUMENT_STATES = frozenset(DocumentState)


def is_reportable_document_state(state) -> bool:
    """True if ``state`` (a `DocumentState` or its string value) can be reported."""
    try:
        return DocumentState(state) in REPORTABLE_DOCUMENT_STATES
    except ValueError:
        return False


@dataclass(frozen=True)
class DownloadCandidate:
    """A batch the download test can run against, and what to ask it for."""

    batch_id: str
    #: Output types that exist for the documents this batch was chosen for. A
    #: completed document has a summary; a document held for review has stopped
    #: before summarization (nothing that produces final output runs on unreviewed
    #: data) but has its extraction output under ``sections/``.
    file_types: List[str]
    #: Why this batch was chosen: ``"completed"`` or ``"awaiting_review"``.
    reason: str


def select_download_candidate(client, limit: int = 10) -> Optional[DownloadCandidate]:
    """Pick a recent batch whose documents have produced output.

    A batch with a completed document is preferred, because it exercises the
    summary download the test was written for. Failing that, a batch whose
    documents are waiting for review is used with ``sections``: on a stack with
    review routing on, that may be every batch there is, and treating it as "no
    data" made the test skip on exactly the stack it had something to check.

    Returns None only when no listed batch has a completed document or one
    awaiting review.
    """
    review_candidate: Optional[DownloadCandidate] = None
    for batch in client.batch.list(limit=limit).batches:
        status = client.batch.get_status(batch_id=batch.batch_id)
        if status.completed > 0:
            return DownloadCandidate(batch.batch_id, ["summary"], "completed")
        if review_candidate is None and getattr(status, "awaiting_review", 0) > 0:
            review_candidate = DownloadCandidate(
                batch.batch_id, ["sections"], "awaiting_review"
            )
    return review_candidate
