# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The ConfBench page words backend text only when its English matches byte for byte.

The page's ``worded(text, sent, known)`` uses the translation of a message only when
the text the backend sent equals the message's ``defaultMessage``, and shows the sent
text otherwise. A backend edit that the page's English does not follow therefore
leaves English on a translated page. What has to hold:

* the tier ids in the page's ``TIER_LABELS`` and ``TIER_SUMMARIES`` are the ids in
  ``TIERS`` in ``feature-api/variants.py`` (the page handles ``custom`` apart);
* each tier's label and summary message equals the backend's ``label`` and ``summary``;
* each variant note the page knows, and each family default in ``familyNote()``,
  equals the backend's ``VARIANT_NOTES`` entry or ``variant_note()`` default.
"""

from __future__ import annotations

import ast
import importlib.util
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
FEATURE = REPO / "feature-platform" / "confbench-testset"
APP = FEATURE / "feature-ui" / "src" / "App.tsx"
VARIANTS = FEATURE / "feature-api" / "variants.py"


def _backend():
    spec = importlib.util.spec_from_file_location(
        "confbench_variants_under_test", VARIANTS
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _messages(source: str) -> dict[str, str]:
    """Message key -> defaultMessage, for the single-quoted entries in ``messages``."""
    entry = r"^  (\w+): \{\n    id: '[^']+',\n    defaultMessage: '((?:[^'\\]|\\.)*)',"
    return {
        key: text.replace("\\'", "'")
        for key, text in re.findall(entry, source, re.MULTILINE)
    }


def _map(source: str, name: str) -> dict[str, str]:
    """Key -> message key for ``const NAME: Record<...> = { key: messages.x, ... };``."""
    found = re.search(rf"const {name}: Record<.*?> = \{{(.*?)\n\}};", source, re.DOTALL)
    assert found, f"{name} is not an object literal in App.tsx"
    return dict(re.findall(r"^  (\w+): messages\.(\w+),", found.group(1), re.MULTILINE))


def test_tier_ids_match_the_backend() -> None:
    source = APP.read_text(encoding="utf-8")
    backend = set(_backend().TIERS)
    for name in ("TIER_LABELS", "TIER_SUMMARIES"):
        page = set(_map(source, name))
        assert page == backend, (
            f"{name} has tiers {sorted(page)}, the backend has {sorted(backend)}"
        )


def test_tier_label_and_summary_english_match_the_backend() -> None:
    source = APP.read_text(encoding="utf-8")
    english = _messages(source)
    tiers = _backend().TIERS
    for map_name, field in (("TIER_LABELS", "label"), ("TIER_SUMMARIES", "summary")):
        for tier, key in _map(source, map_name).items():
            assert english[key] == tiers[tier][field], (
                f"tier '{tier}' {field}: page {english[key]!r}, backend {tiers[tier][field]!r}"
            )


def test_variant_note_english_matches_the_backend() -> None:
    source = APP.read_text(encoding="utf-8")
    english = _messages(source)
    backend = _backend()
    page = _map(source, "VARIANT_NOTES")
    assert set(page) == set(backend.VARIANT_NOTES), (
        f"the page words notes for {sorted(page)}, the backend has {sorted(backend.VARIANT_NOTES)}"
    )
    for variant, key in page.items():
        assert english[key] == backend.VARIANT_NOTES[variant], (
            f"note for '{variant}': page {english[key]!r}, backend {backend.VARIANT_NOTES[variant]!r}"
        )


def test_family_default_notes_match_the_backend() -> None:
    source = APP.read_text(encoding="utf-8")
    english = _messages(source)
    backend = _backend()
    body = re.search(r"const familyNote = .*?\n\};", source, re.DOTALL)
    assert body, "familyNote is not an arrow function in App.tsx"
    prefixes = re.findall(
        r"startsWith\('(\w+)'\)\) return messages\.(\w+);", body.group(0)
    )
    fallback = re.findall(r"^  return messages\.(\w+);", body.group(0), re.MULTILINE)
    assert prefixes and len(fallback) == 1, (
        "familyNote has no prefix branches or no final default"
    )

    # variant_note() branches on the same prefixes, in the same order, as the page.
    function = next(
        node
        for node in ast.parse(VARIANTS.read_text(encoding="utf-8")).body
        if isinstance(node, ast.FunctionDef) and node.name == "variant_note"
    )
    backend_prefixes = [
        call.args[0].value
        for call in ast.walk(function)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "startswith"
    ]
    assert [p for p, _ in prefixes] == backend_prefixes, (
        f"familyNote branches on {[p for p, _ in prefixes]}, variant_note on {backend_prefixes}"
    )

    for prefix, key in prefixes:
        sent = backend.variant_note(f"{prefix}999")
        assert english[key] == sent, (
            f"'{prefix}' default: page {english[key]!r}, backend {sent!r}"
        )
    sent = backend.variant_note("no-family-prefix")
    assert english[fallback[0]] == sent, (
        f"other default: page {english[fallback[0]]!r}, backend {sent!r}"
    )
