# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What the hooks that ran before a routing table returned (``hook_result``).

A table at a hook point can test a value an earlier hook returned, at the same
point or an earlier one. The input's path is ``<featureId>.<key>``: the hook's
``featureId``, then the key of the object it returned, with more dots for a key
inside an object (``ocr-scorer.ocr_quality``).

The pipeline-hooks dispatcher passes the results of the hooks before the table
as a list of ``{hookPoint, featureId, result}`` in run order. The state that runs
the tables after the section map passes the run's ``$.HookResults`` as the state
machine holds it, ``{<point>: {"Payload": {"results": [...]}}}``. Both read the
same here. When two hooks have the same ``featureId``, the later one's result is
read.

A value is text, a number or true/false. Anything else reads as no value, and so
does text longer than ``MAX_HOOK_RESULT_BYTES``. A value can be personal data, so
it is treated as an extracted value is: the routing record on the tracking row
keeps it, and no log line, metric or answer of the step holds it.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Tuple

from idp_common.config.routing_validation import MAX_HOOK_RESULT_BYTES

__all__ = ["HOOK_POINT_ORDER", "HookResults"]

#: The hook points whose results a table can read, in run order. The
#: per-section ``postExtraction`` hooks are not among them: their results belong
#: to one section each, and a table runs once per document.
HOOK_POINT_ORDER = (
    "preprocessing",
    "postOcr",
    "postClassification",
    "postRuleValidation",
)

#: A result entry the dispatcher recorded for a routing table, not a hook.
_TABLE_ENTRY_KEY = "routingTable"


def _entries_of_state(state: Mapping[str, Any]) -> List[Tuple[str, Mapping]]:
    """``(featureId, result)`` of each hook that succeeded, in run order, from
    the state machine's ``$.HookResults``."""
    entries: List[Tuple[str, Mapping]] = []
    for point in HOOK_POINT_ORDER:
        block = state.get(point)
        payload = block.get("Payload") if isinstance(block, Mapping) else None
        results = payload.get("results") if isinstance(payload, Mapping) else None
        for entry in results if isinstance(results, list) else []:
            entries.extend(_entry(entry))
    return entries


def _entry(entry: Any) -> List[Tuple[str, Mapping]]:
    if not isinstance(entry, Mapping) or entry.get(_TABLE_ENTRY_KEY):
        return []
    feature_id = entry.get("featureId")
    result = entry.get("result")
    if entry.get("ok") is False or not isinstance(feature_id, str):
        return []
    if not isinstance(result, Mapping):
        return []
    return [(feature_id, result)]


class HookResults:
    """The results a table can read, by ``featureId``."""

    def __init__(self, by_feature: Optional[Mapping[str, Mapping]] = None):
        self._by_feature: Dict[str, Mapping] = dict(by_feature or {})

    @classmethod
    def from_event(cls, raw: Any) -> "HookResults":
        """The results an event carries: the dispatcher's list, or the state
        machine's ``$.HookResults``. Anything else has none."""
        if isinstance(raw, list):
            entries = [pair for entry in raw for pair in _entry(entry)]
        elif isinstance(raw, Mapping):
            entries = _entries_of_state(raw)
        else:
            entries = []
        # A later hook with the same featureId replaces an earlier one.
        return cls(dict(entries))

    def __bool__(self) -> bool:
        return bool(self._by_feature)

    def value(self, path: str) -> Tuple[Any, bool]:
        """The value at ``path``, and whether it is one a test can read.

        ``(None, False)`` when the hook did not run or did not succeed, its
        result has no such key, or the value is not text, a number or
        true/false, or is text longer than ``MAX_HOOK_RESULT_BYTES``.
        """
        feature_id, _, key_path = path.partition(".")
        node: Any = self._by_feature.get(feature_id)
        if node is None or not key_path:
            return None, False
        for key in key_path.split("."):
            if not isinstance(node, Mapping) or key not in node:
                return None, False
            node = node[key]
        if isinstance(node, bool) or isinstance(node, (int, float)):
            return node, True
        if isinstance(node, str):
            if len(node.encode("utf-8")) > MAX_HOOK_RESULT_BYTES:
                return None, False
            return node, True
        return None, False
