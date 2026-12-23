# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Which objects of an existing document a direct upload may write.

``uploadDocument`` writes objects that belong to an existing document, in the
Output and Evaluation Baseline buckets, as well as new documents. Below a
document's key the Output bucket holds many objects the pipeline and the review
queues own (review drafts and status, recorded usage, summaries, run manifests),
and a direct upload has a purpose for one kind only: a page's text, which the Edit
Page Text dialog saves before it asks for the document to be reprocessed. Section
results are written through ``saveDocumentSectionEdits``, which keeps the edit
trail and the review record server-side, so a direct upload does not write them.

:func:`artifact_shape` names the kind of object a key is, relative to the document
that owns it, and :func:`assert_not_in_review` is the refusal for a document in a
review queue, which is edited only through its queue item: the item's finalize run
writes the reviewer's corrections, so a direct write made meanwhile is either lost
or overwrites the review's input. ``processChanges`` and ``saveSectionReviewEdits``
refuse such a document the same way.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Mapping, Optional

from .statuses import QUEUE_MANAGED_MESSAGE as QUEUE_MANAGED_MESSAGE  # re-export
from .statuses import normalize_hitl_status

logger = logging.getLogger(__name__)

#: A page's text, relative to its document: ``pages/<id>/result.json`` from OCR,
#: ``pages/<id>/parsedResult.json`` in Blueprint mode. The page's ``TextUri`` names one of
#: the two, and that is the object the Edit Page Text dialog writes.
PAGE_TEXT = "page_text"
#: A section's result, relative to its document: ``sections/<id>/result.json``.
SECTION_RESULT = "section_result"

_SHAPES = (
    (PAGE_TEXT, re.compile(r"pages/[^/]+/(?:result|parsedResult)\.json")),
    (SECTION_RESULT, re.compile(r"sections/[^/]+/result\.json")),
)


def artifact_shape(document_key: str, key: str) -> Optional[str]:
    """What ``key`` is to the document at ``document_key``, or None.

    :data:`PAGE_TEXT` or :data:`SECTION_RESULT` when ``key`` is that object of this
    document; None for every other key, including one that is not below the
    document at all.
    """
    if not document_key or not key:
        return None
    prefix = document_key + "/"
    if not key.startswith(prefix):
        return None
    relative = key[len(prefix) :]
    for shape, pattern in _SHAPES:
        if pattern.fullmatch(relative):
            return shape
    return None


def assert_not_in_review(row: Optional[Mapping[str, Any]]) -> None:
    """Refuse a direct write to a document whose tracking ``row`` is in review.

    ``row`` is the document's tracking row, or a projection holding ``HITLStatus``.
    A missing row or status passes.

    Raises:
        ValueError: ``QUEUE_MANAGED_MESSAGE`` when the document is in review.
    """
    if normalize_hitl_status((row or {}).get("HITLStatus")).in_review:
        logger.warning("Rejecting a direct write for a document in a review queue")
        raise ValueError(QUEUE_MANAGED_MESSAGE)
