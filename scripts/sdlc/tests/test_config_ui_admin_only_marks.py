# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every Admin-only setting the configuration editor renders is marked ``adminOnly``.

The API serves the editor's schema (``patterns/unified/template.yaml``'s
``Schema:`` block) through ``idp_common.config.admin_settings.mark_admin_only_schema``,
which marks each property that is an Admin-only setting, and the editor shows a
marked property and everything inside it read-only to a caller who is not an
Admin. This runs the marking over the real schema and asserts that every control
the editor renders for an Admin-only setting sits at or under a marked property,
so a setting the write guard refuses can never be offered as editable.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest

pytest.importorskip("yaml")
pytest.importorskip("pydantic")

admin_settings = pytest.importorskip("idp_common.config.admin_settings")

_UI_SCHEMA_TEMPLATE = "patterns/unified/template.yaml"


def _editor_schema() -> dict:
    schemas = importlib.import_module("test_config_schema_order")._schemas()
    found = [schema for label, schema in schemas if _UI_SCHEMA_TEMPLATE in label]
    assert len(found) == 1, [label for label, _ in schemas]
    return found[0]


def _controls(node: Any, prefix: str = "", marked: bool = False):
    """``(config path, under a mark)`` for every control the editor renders."""
    properties = node.get("properties") if isinstance(node, dict) else None
    if not isinstance(properties, dict):
        return
    for name, prop in properties.items():
        if not isinstance(prop, dict):
            continue
        ghost = prop.get("ghostGroup") in (True, "true")
        path = prefix if ghost else (f"{prefix}.{name}" if prefix else name)
        here = marked or prop.get("adminOnly") is True
        if not ghost:
            yield path, here
        yield from _controls(prop, path, here)
        if isinstance(prop.get("items"), dict):
            yield from _controls(prop["items"], path, here)


def _is_admin_only(path: str) -> bool:
    """At or under an Admin-only setting, matched as the marking matches."""
    paths = admin_settings.admin_only_field_paths()
    parts = path.split(".")
    return any(
        admin_settings._is_admin_only_path(".".join(parts[:n]), paths)
        for n in range(1, len(parts) + 1)
    )


def test_every_admin_only_control_is_under_a_mark():
    controls = list(_controls(admin_settings.mark_admin_only_schema(_editor_schema())))
    admin_only = [path for path, _ in controls if _is_admin_only(path)]
    # Guard the guard: the editor does render Admin-only settings today.
    assert "hitl" in admin_only and "ocr.postHook" in admin_only, admin_only

    unmarked = sorted(
        path for path, marked in controls if _is_admin_only(path) and not marked
    )
    assert not unmarked, (
        f"the editor would offer these Admin-only settings as editable: {unmarked}"
    )


def test_no_other_control_is_marked():
    controls = _controls(admin_settings.mark_admin_only_schema(_editor_schema()))
    wrongly = sorted(
        path for path, marked in controls if marked and not _is_admin_only(path)
    )
    assert not wrongly, f"marked but not Admin-only: {wrongly}"


def test_the_template_schema_carries_no_mark_of_its_own():
    """The marks come from the definition only, never from a copy in the template."""
    assert not [path for path, marked in _controls(_editor_schema()) if marked]
