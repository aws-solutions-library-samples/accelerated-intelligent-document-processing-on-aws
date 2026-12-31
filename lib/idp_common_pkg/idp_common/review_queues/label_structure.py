# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Whether a Test Studio label's edits break its class schema: the server's copy of the
ground-truth editor's save check.

The editor (``structureViolations`` and ``introducedViolations`` in
``src/ui/src/components/common/structure-edits.ts``) refuses a save whose labels break
the class schema's list sizes (``minItems``, ``maxItems``) or required fields **where
the stored label did not already break them**, so a label that never conformed can
still be corrected. The label writers apply the same rule here, so labels sent by a
client that skips the editor's check, or through the API, are held to it too.

Kept in step with the editor's functions on purpose, including where both are lenient:
a node the schema does not describe (an unresolved ``$ref``, a composition other than
an ``anyOf``/``oneOf`` with one shaped branch) is not judged, and a class whose fields
cannot be read is no schema at all. Being stricter than the editor would refuse on the
server a save the editor offered.

The class schema comes from the configuration the labels were written under: the profile
stamped on the **stored** label, then the profile the caller resolves for the set and
passes as ``declared_config_version``, then the active one. ``test_set_resolver``
resolves it as the set's declared profile, then a profile bound to the set, then the
profile of the set's draft-labeling run, then a profile named after the set. The
editor (``resolveClassConfigVersion`` in
``src/ui/src/components/test-studio/classConfigVersion.ts``) reads the declared profile
and the name only, so for a set with a bound or draft-labeling profile the two can
choose differently. A stamp on the
labels being sent is never read: the caller chose it, and the refusal names fields of
the profile it selects. The caller that loads the profile holds it to the writer's
configuration scope as well (``load_config`` raising skips the check).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional

from idp_common.config.schema_utils import deref_schema

logger = logging.getLogger(__name__)

__all__ = [
    "MAX_PROBLEMS_NAMED",
    "SchemaViolation",
    "class_config_version",
    "find_class_schema",
    "introduced_violations",
    "refusal_message",
    "structure_violations",
]

#: How many problems a refusal names before summing up the rest (the editor's figure).
MAX_PROBLEMS_NAMED = 5
#: How deep the walk goes, as in the editor.
_MAX_DEPTH = 12


@dataclass(frozen=True)
class SchemaViolation:
    """One ``minItems``, ``maxItems`` or ``required`` violation."""

    kind: str
    path: str
    limit: Optional[int] = None
    field: Optional[str] = None

    def describe(self) -> str:
        if self.kind == "minItems":
            return f"{self.path} needs at least {_items(self.limit)}"
        if self.kind == "maxItems":
            return f"{self.path} can hold at most {_items(self.limit)}"
        if not self.path:
            return f"the section is missing the required field {self.field}"
        return f"{self.path} is missing the required field {self.field}"


def _items(count: Optional[int]) -> str:
    return f"{count} item" if count == 1 else f"{count} items"


def _class_name(cls: dict) -> str:
    """``configClassName`` in the editor: ``$id``, then the document type, then ``name``."""
    for key in ("$id", "x-aws-idp-document-type", "name"):
        value = cls.get(key)
        if value:
            return str(value)
    return ""


def _types(node: dict) -> list[str]:
    t = node.get("type")
    if isinstance(t, str):
        return [t]
    if isinstance(t, list):
        return [x for x in t if isinstance(x, str)]
    return []


def _resolve(node: Any, root: dict) -> dict:
    """The node with its local ``$ref`` resolved, and for an ``anyOf``/``oneOf`` with no
    shape of its own, its first branch that has one (``resolve`` in the editor)."""
    resolved = deref_schema(node, root)
    if resolved.get("properties") or resolved.get("items") or _types(resolved):
        return resolved
    for key in ("anyOf", "oneOf"):
        branches = resolved.get(key)
        if isinstance(branches, list):
            for branch in branches:
                b = deref_schema(branch, root)
                if (
                    b.get("properties")
                    or b.get("items")
                    or any(t != "null" for t in _types(b))
                ):
                    rest = {k: v for k, v in resolved.items() if k != key}
                    return {**b, **rest}
    return resolved


def _is_object_schema(node: dict) -> bool:
    return bool(node.get("properties")) or "object" in _types(node)


def _is_array_schema(node: dict) -> bool:
    return bool(node.get("items")) or "array" in _types(node)


def _bound(value: Any, fallback: Optional[int]) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return fallback
    return int(value)


def find_class_schema(config: Any, document_class: Optional[str]) -> Optional[dict]:
    """The class schema of ``document_class`` in the configuration, or None where there
    is none whose fields can be read (``findClassSchema`` in the editor): an exact name
    first, then one differing only in case."""
    if not isinstance(config, dict) or not document_class:
        return None
    classes = config.get("classes")
    if not isinstance(classes, list):
        return None
    objects = [c for c in classes if isinstance(c, dict)]
    found = next((c for c in objects if _class_name(c) == document_class), None)
    if found is None:
        lower = document_class.lower()
        found = next((c for c in objects if _class_name(c).lower() == lower), None)
    if found is None:
        return None
    props = _resolve(found, found).get("properties")
    return found if isinstance(props, dict) and props else None


def _path_text(path: Iterable[Any]) -> str:
    out = ""
    for seg in path:
        if isinstance(seg, int):
            out += f"[{seg}]"
        else:
            out += f".{seg}" if out else str(seg)
    return out


def structure_violations(root: Optional[dict], value: Any) -> list[SchemaViolation]:
    """The ``minItems``, ``maxItems`` and ``required`` violations of ``value`` (a
    section's ``inference_result``) against the class schema ``root``."""
    if not root:
        return []
    found: list[SchemaViolation] = []

    def walk(val: Any, node: Optional[dict], path: list, depth: int) -> None:
        if not node or depth > _MAX_DEPTH:
            return
        n = _resolve(node, root)
        if isinstance(val, list):
            if not _is_array_schema(n):
                return
            low = _bound(n.get("minItems"), 0) or 0
            high = _bound(n.get("maxItems"), None)
            if len(val) < low:
                found.append(SchemaViolation("minItems", _path_text(path), limit=low))
            if high is not None and len(val) > high:
                found.append(SchemaViolation("maxItems", _path_text(path), limit=high))
            items = n.get("items") if isinstance(n.get("items"), dict) else None
            for i, item in enumerate(val):
                walk(item, items, [*path, i], depth + 1)
            return
        if isinstance(val, dict) and _is_object_schema(n):
            required = n.get("required")
            for field in required if isinstance(required, list) else []:
                if isinstance(field, str) and field not in val:
                    found.append(
                        SchemaViolation("required", _path_text(path), field=field)
                    )
            props = n.get("properties") if isinstance(n.get("properties"), dict) else {}
            for key, child in val.items():
                if key in props:
                    walk(child, props[key], [*path, key], depth + 1)

    walk(value, root, [], 0)
    return found


_INDEX = re.compile(r"\[\d+\]")


def introduced_violations(
    root: Optional[dict], before: Any, after: Any, *, also_before: Iterable[Any] = ()
) -> list[SchemaViolation]:
    """The violations ``after`` has that ``before`` did not (``introducedViolations`` in
    the editor): compared per kind, field and path with list indices dropped, counting
    occurrences, so removing an item does not turn a violation the label already had in
    a later item into a new one at the index it moved to."""
    if not root:
        return []

    def key(v: SchemaViolation) -> str:
        return f"{v.kind}|{_INDEX.sub('[]', v.path)}|{v.field or ''}"

    # A violation any earlier value had is not new; ``also_before`` holds the other
    # baselines the writer may have been editing from (the section's current draft).
    counts: dict[str, int] = {}
    for earlier in (before, *also_before):
        here: dict[str, int] = {}
        for v in structure_violations(root, earlier):
            here[key(v)] = here.get(key(v), 0) + 1
        for k, n in here.items():
            counts[k] = max(counts.get(k, 0), n)
    introduced = []
    for v in structure_violations(root, after):
        left = counts.get(key(v), 0)
        if left > 0:
            counts[key(v)] = left - 1
        else:
            introduced.append(v)
    return introduced


def refusal_message(document_class: str, violations: list[SchemaViolation]) -> str:
    """The refusal, naming the first :data:`MAX_PROBLEMS_NAMED` problems."""
    named = [v.describe() for v in violations[:MAX_PROBLEMS_NAMED]]
    rest = len(violations) - len(named)
    if rest > 0:
        named.append(f"{rest} more problem" + ("" if rest == 1 else "s"))
    return (
        f"These labels no longer fit the {document_class} schema: "
        f"{'; '.join(named)}. Problems the stored labels already had do not block a "
        f"save, so only these changes need undoing."
    )


def _stamp(label: Any) -> Optional[str]:
    meta = label.get("metadata") if isinstance(label, dict) else None
    value = meta.get("config_version") if isinstance(meta, dict) else None
    return value.strip() if isinstance(value, str) and value.strip() else None


def class_config_version(stored: Any, declared: Optional[str]) -> Optional[str]:
    """The profile whose class schema the labels are held to, or None for the active
    one: the profile stamped on the stored label, then ``declared``, the profile the
    caller resolved for the set (see the module docstring)."""
    declared = declared.strip() if isinstance(declared, str) else None
    return _stamp(stored) or declared or None


def check_labels(
    label: Any,
    stored: Any,
    *,
    declared_config_version: Optional[str],
    load_config: Callable[[Optional[str]], Any],
    also_before: Iterable[Any] = (),
) -> Optional[str]:
    """The refusal for labels that newly break their class schema, or None.

    None as well when the schema cannot be read (the configuration fails to load, or
    does not define the class in a form these rules read), as the editor offers the
    save then: logged at WARNING when the configuration fails to load.
    ``also_before`` holds other labels whose violations are not new (a section's
    current draft, which is what the editor compares against).
    """
    if not isinstance(label, dict):
        return None
    doc_class = label.get("document_class")
    class_type = doc_class.get("type") if isinstance(doc_class, dict) else None
    if not isinstance(class_type, str) or not class_type:
        return None
    version = class_config_version(stored, declared_config_version)
    try:
        config = load_config(version)
    except Exception as e:  # noqa: BLE001 -- an unreadable schema is no schema, as in the editor
        logger.warning(
            f"Could not read configuration {version or '(active)'} to check the "
            f"labels against the {class_type} schema, so they are not checked: {e}"
        )
        return None
    schema = find_class_schema(config, class_type)
    if schema is None:
        return None
    before = (
        (stored or {}).get("inference_result") if isinstance(stored, dict) else None
    )
    earlier = [x.get("inference_result") for x in also_before if isinstance(x, dict)]
    introduced = introduced_violations(
        schema, before, label.get("inference_result"), also_before=earlier
    )
    return refusal_message(class_type, introduced) if introduced else None
