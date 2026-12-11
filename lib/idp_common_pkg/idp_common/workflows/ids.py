# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The shapes of the ids a workflow names things by, and of the keys it writes.

Kept apart from ``models``, ``cases`` and ``documents`` so that code which only needs
to recognise one, such as ``review_queues.keys`` telling a case item's key from a
document's, or ``review_queues.routing`` telling a document a case submitted from
any other, can import them without loading the rest of the package.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional

#: Ids of workflows, rule sets, steps and models: lowercase words joined by ``-`` or ``_``.
ID_PATTERN = r"^[a-z][a-z0-9_-]{0,63}$"
#: A case id as ``cases.new_case_id`` makes one: ``c-`` + 12 hex time + 20 hex random.
CASE_ID_PATTERN = r"^c-[0-9a-f]{32}$"
#: Where submitted documents are written in the InputBucket, and where the host writes
#: their results in the OutputBucket (the output key is the input key).
KEY_PREFIX = "workflows/"


def submitting_case(
    object_key: str, attributes: Optional[Mapping[str, Any]]
) -> Optional[tuple[str, str]]:
    """``(caseId, stepId)`` of the ``run_profile`` step that submitted a document, or
    ``None`` when no workflow case submitted it.

    The step writes the document to ``documents.workflow_key(caseId, stepId, ...)``
    and gives it ``case_id`` and ``step_id`` attributes naming the same case and step,
    so a document is a case's only when its key and its attributes agree. The
    attributes alone prove nothing: any upload may carry attributes with those names.
    """
    attributes = attributes or {}
    case_id, step_id = attributes.get("case_id"), attributes.get("step_id")
    if not isinstance(case_id, str) or not isinstance(step_id, str):
        return None
    parts = object_key.split("/")
    if len(parts) != 4 or parts[0] != KEY_PREFIX.rstrip("/") or not parts[3]:
        return None
    if (parts[1], parts[2]) != (case_id, step_id) or not case_id or not step_id:
        return None
    return case_id, step_id
