# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every deployment leaves the active-profile pointer written (#2611).

The hook-only refusals read the active profile on every request with GetItem
only, and refuse while the pointer is absent rather than scan the table. A stack
deployed before the pointer existed gets one here, from the profile marked
IsActive. ``ensure_active_pointer`` itself is tested in
``lib/idp_common_pkg/tests/unit/config/test_hook_only.py``; this pins that the
deployment calls it on the Create and Update path before reporting success.
"""

from __future__ import annotations

import ast
from pathlib import Path


def _handler() -> ast.FunctionDef:
    tree = ast.parse((Path(__file__).resolve().parent / "index.py").read_text())
    return next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "handler"
    )


def _calls(node: ast.AST, name: str) -> list[ast.Call]:
    return [
        n
        for n in ast.walk(node)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == name
    ]


def test_the_create_and_update_path_backfills_the_pointer_before_success():
    handler = _handler()
    create_update = next(
        n
        for n in ast.walk(handler)
        if isinstance(n, ast.If)
        and "Create" in ast.unparse(n.test)
        and "Update" in ast.unparse(n.test)
    )
    backfills = _calls(create_update, "ensure_active_pointer")
    assert len(backfills) == 1
    successes = [
        c
        for c in _calls(handler, "send")
        if any(isinstance(a, ast.Attribute) and a.attr == "SUCCESS" for a in c.args)
    ]
    assert successes and backfills[0].lineno < min(c.lineno for c in successes)
    # Never fails the deployment: it sits in a try whose handler only logs.
    guarded = [
        t
        for t in ast.walk(create_update)
        if isinstance(t, ast.Try) and _calls(t, "ensure_active_pointer")
    ]
    assert guarded and all(h.type is not None for h in guarded[0].handlers)
