# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every document history event the server writes has a UI label, and no other.

The server writes event codes in Python (``idp_common.document_history`` and the
review queue history writers) and the UI labels them in TypeScript
(``src/ui/src/components/document-history/history-event-labels.ts``). An unknown
code still renders, as raw text, so nothing on either side fails when they drift.

This test reads both from **source** and fails in both directions:

- every literal event a writer passes is declared in
  ``idp_common.document_history.events``;
- the declared codes are exactly the keys of ``historyEventMessageByCode``;
- each label's English ``defaultMessage`` equals ``EVENT_LABELS[code]``, which the
  CLI prints, so the CLI and the UI say the same thing.
"""

from __future__ import annotations

import ast
import re
import runpy
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
EVENTS_MODULE = REPO_ROOT / "lib/idp_common_pkg/idp_common/document_history/events.py"
UI_LABELS = REPO_ROOT / "src/ui/src/components/document-history/history-event-labels.ts"

#: The source trees the scan reads for history writers.
WRITER_ROOTS = (
    "lib/idp_common_pkg/idp_common",
    "src/lambda",
    "nested/api-resolvers/src/lambda",
    "patterns/unified/src",
)

#: Queue history writers: function name → index of the event among the
#: positional arguments of a call (``self.`` not counted).
QUEUE_WRITERS = {"history_txn_items": 2, "put_history": 2}
#: ``_history`` is a method in ``service.py`` (event first after the record) and a
#: function in ``routing_step.py`` (after the store and the item).
PRIVATE_HISTORY = "_history"


def _events() -> dict:
    return runpy.run_path(str(EVENTS_MODULE))


def _writer_files() -> list[Path]:
    files: list[Path] = []
    for root in WRITER_ROOTS:
        for path in (REPO_ROOT / root).rglob("*.py"):
            parts = set(path.relative_to(REPO_ROOT).parts)
            if "tests" in parts or path.name.startswith("test_"):
                continue
            if "node_modules" in parts or ".aws-sam" in parts:
                continue
            files.append(path)
    return files


def _str_constants(tree: ast.Module) -> dict[str, str]:
    out: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        out[target.id] = node.value.value
    return out


def _events_dict_values(tree: ast.Module) -> set[str]:
    """Values of module-level dicts named ``*_HISTORY_EVENTS`` (disposition → event)."""
    out: set[str] = set()
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        names = [t.id for t in targets if isinstance(t, ast.Name)]
        if not any(n.endswith("HISTORY_EVENTS") for n in names):
            continue
        if isinstance(node.value, ast.Dict):
            for value in node.value.values:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    out.add(value.value)
    return out


def _local_strings(tree: ast.Module) -> dict[str, set[str]]:
    """Every string a name is assigned anywhere in the file (``event = "claimed"``,
    ``event = "a" if x else "b"``), so a writer passing a local resolves."""
    out: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    out.setdefault(target.id, set()).update(
                        _literals(node.value, {}, {})
                    )
    return out


def _literals(
    expr: ast.expr, constants: dict[str, str], locals_: dict[str, set[str]]
) -> set[str]:
    """The string codes ``expr`` can be: a literal, a module constant, a local
    assigned literals, or either branch of a conditional expression."""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return {expr.value}
    if isinstance(expr, ast.IfExp):
        return _literals(expr.body, constants, locals_) | _literals(
            expr.orelse, constants, locals_
        )
    if isinstance(expr, ast.Name):
        if expr.id in constants:
            return {constants[expr.id]}
        return set(locals_.get(expr.id, set()))
    return set()


def _event_arg(call: ast.Call, index: int) -> ast.expr | None:
    for keyword in call.keywords:
        if keyword.arg == "event":
            return keyword.value
    return call.args[index] if len(call.args) > index else None


def _written_events() -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """(queue events, document entry events), each as (code, where)."""
    queue: set[tuple[str, str]] = set()
    entries: set[tuple[str, str]] = set()
    for path in _writer_files():
        source = path.read_text(encoding="utf-8")
        if "history" not in source and "History" not in source:
            continue
        tree = ast.parse(source)
        constants = _str_constants(tree)
        locals_ = _local_strings(tree)
        where = str(path.relative_to(REPO_ROOT))
        for value in _events_dict_values(tree):
            queue.add((value, where))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", None)
            )
            target: set[tuple[str, str]] | None = None
            index = None
            if name in QUEUE_WRITERS:
                target, index = queue, QUEUE_WRITERS[name]
            elif name == PRIVATE_HISTORY:
                # A method call (self._history) has the record first; the
                # routing step's function has the store and the item first.
                target, index = queue, 1 if isinstance(func, ast.Attribute) else 2
            elif (
                name == "new"
                and isinstance(func, ast.Attribute)
                and getattr(func.value, "id", None) == "DocumentHistoryEntry"
            ):
                target, index = entries, 1
            elif name == "DocumentHistoryEntry":
                target, index = entries, 10_000  # keyword only
            if target is None or index is None:
                continue
            arg = _event_arg(node, index)
            if arg is None:
                continue
            for code in _literals(arg, constants, locals_):
                target.add((code, f"{where}:{node.lineno}"))
    return queue, entries


def _ui_labels() -> dict[str, str]:
    """``historyEventMessageByCode`` key → English ``defaultMessage``."""
    text = UI_LABELS.read_text(encoding="utf-8")
    start = text.index("export const historyEventMessageByCode")
    body = text[start : text.index("\n});", start)]
    pattern = re.compile(
        r"^  ([a-z_]+): \{\s*id: '[^']+',\s*defaultMessage:\s*(['\"])((?:\\.|(?!\2).)*)\2",
        re.MULTILINE | re.DOTALL,
    )
    labels: dict[str, str] = {}
    for match in pattern.finditer(body):
        labels[match.group(1)] = match.group(3).replace("\\'", "'").replace('\\"', '"')
    return labels


@pytest.mark.unit
class TestHistoryEventUiParity:
    def test_every_written_queue_event_is_declared(self):
        events = _events()
        queue, _ = _written_events()
        assert queue, "found no queue history writer: the scan is broken"
        undeclared = sorted(
            f"{code} ({where})"
            for code, where in queue
            if code not in events["QUEUE_EVENTS"]
        )
        assert not undeclared, (
            "queue history events missing from document_history.events.QUEUE_EVENTS: "
            + ", ".join(undeclared)
        )

    def test_every_written_document_event_is_declared(self):
        events = _events()
        _, entries = _written_events()
        assert entries, "found no DocumentHistoryEntry writer: the scan is broken"
        undeclared = sorted(
            f"{code} ({where})"
            for code, where in entries
            if code not in events["HISTORY_EVENTS"]
        )
        assert not undeclared, ", ".join(undeclared)

    def test_every_declared_event_has_a_ui_label(self):
        missing = sorted(set(_events()["HISTORY_EVENTS"]) - set(_ui_labels()))
        assert not missing, f"history events without a UI label: {missing}"

    def test_every_ui_label_is_a_declared_event(self):
        extra = sorted(set(_ui_labels()) - set(_events()["HISTORY_EVENTS"]))
        assert not extra, f"UI labels for events the server never declares: {extra}"

    def test_ui_labels_match_backend_labels(self):
        labels = _events()["EVENT_LABELS"]
        ui = _ui_labels()
        differing = {
            code: (labels[code], ui[code])
            for code in sorted(set(labels) & set(ui))
            if labels[code] != ui[code]
        }
        assert not differing, f"English labels differ (backend, UI): {differing}"

    def test_declared_sets_are_disjoint(self):
        events = _events()
        queue, legacy, document = (
            events["QUEUE_EVENTS"],
            events["LEGACY_EVENTS"],
            events["DOCUMENT_EVENTS"],
        )
        assert (
            not (queue & legacy) and not (queue & document) and not (legacy & document)
        )
        assert set(events["EVENT_LABELS"]) == set(events["HISTORY_EVENTS"])
