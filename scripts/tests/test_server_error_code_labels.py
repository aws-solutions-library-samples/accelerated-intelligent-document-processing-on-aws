# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every ``CODE: text`` error the backend can send has a label in the web UI.

The API puts a code before an error's text (``ROLE: ...``). The web UI words each
code through ``apiErrorCodeMessages`` in ``src/ui/src/hooks/utils/graphql-error.ts``
so a translated screen reads a short label before the server's detail; a code with
no message there is shown as sent, in English, in every language.

The backend is read with ``ast``, in two ways:

* a call to ``ReviewQueueError`` or one of its subclasses (``review_queues/exceptions.py``)
  whose first argument is a string constant, or a subclass that fixes its own code;
* a string constant or the head of an f-string, outside docstrings and logger,
  ``print`` and ``log`` calls, that starts with ``CODE: `` (``CODE`` is
  ``[A-Z][A-Z0-9_]{2,}``), whether it is raised, returned or stored.

What this cannot read: a code held in a variable or built at run time
(``ReviewConflict(code, ...)``, ``f"{code}: ..."``), and a code in a text that does
not start with it. Such a code needs its label added by hand. The one such site that
reaches the web UI today is Process Changes (``process_changes_resolver/index.py``,
``f"{answer.code}: {answer.message}"``), whose codes from ``run_plan.eligibility``
for that request, ``MALWARE_GATE`` and ``RUN_IN_PROGRESS``, are labelled by hand.
"""

from __future__ import annotations

import ast
import functools
import os
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
GRAPHQL_ERROR = REPO / "src/ui/src/hooks/utils/graphql-error.ts"
EXCEPTIONS = REPO / "lib/idp_common_pkg/idp_common/review_queues/exceptions.py"

# The backend code whose errors serve the main UI's API, and the other code that
# builds into the stack (feature-platform) or ships beside it.
SCAN_ROOTS = (
    "lib/idp_common_pkg/idp_common",
    "lib/idp_sdk",
    "nested",
    "src/lambda",
    "patterns",
    "feature-platform",
)
SKIP_DIRS = {
    "tests",
    "test",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    "build",
    ".aws-sam",
    ".git",
}

CODE = r"[A-Z][A-Z0-9_]{2,}"
CODE_ONLY = re.compile(rf"^{CODE}$")
CODE_HEAD = re.compile(rf"^({CODE}): ")

# Codes the backend writes that the UI does not label, each with the reason.
EXCLUDED = {
    "BAD_CURSOR": "worded by describeApiError as a refused page token (isRefusedPageToken)",
    "NOTICE": "a note in the table parser's tool output for the agent, never an API error",
    "IDP": "the head of an SNS alert subject for malware scanning, not an API error",
}


def _label_keys() -> set[str]:
    text = GRAPHQL_ERROR.read_text(encoding="utf-8")
    start = re.search(
        r"const apiErrorCodeMessages\s*=\s*defineMessages<[^\n]*>\(\{\n", text
    )
    assert start, "apiErrorCodeMessages was not found in graphql-error.ts"
    end = text.index("\n});", start.end())
    keys = set(re.findall(r"^  ([A-Z][A-Z0-9_]*): \{", text[start.end() : end], re.M))
    assert keys, "apiErrorCodeMessages has no codes: the object changed shape"
    return keys


def _review_error_classes() -> dict[str, str | None]:
    """Each ReviewQueueError class name with the code it fixes for itself, if any."""
    tree = ast.parse(EXCEPTIONS.read_text(encoding="utf-8"))
    classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
    found: dict[str, str | None] = {"ReviewQueueError": None}
    changed = True
    while changed:
        changed = False
        for name, node in classes.items():
            bases = {b.id for b in node.bases if isinstance(b, ast.Name)}
            if name not in found and bases & found.keys():
                found[name] = None
                for call in ast.walk(node):
                    if (
                        isinstance(call, ast.Call)
                        and isinstance(call.func, ast.Attribute)
                        and call.func.attr == "__init__"
                        and call.args
                        and isinstance(call.args[0], ast.Constant)
                        and isinstance(call.args[0].value, str)
                    ):
                        found[name] = call.args[0].value
                changed = True
    return found


def _is_log_call(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id in {"print", "log"}
    if isinstance(func, ast.Attribute):
        return "log" in ast.unparse(func.value).lower()
    return False


def _python_files():
    for root in SCAN_ROOTS:
        for base, dirs, names in os.walk(REPO / root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for name in names:
                if (
                    name.endswith(".py")
                    and not name.startswith("test_")
                    and name != "conftest.py"
                ):
                    yield Path(base) / name


def _codes_in(path: Path, review_classes: dict[str, str | None]) -> set[str]:
    source = path.read_text(encoding="utf-8")
    if not re.search(rf'["\']{CODE}: |{"|".join(review_classes)}\(', source):
        return set()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    skipped: set[int] = set()
    found: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(
                node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            )
            and node.body
            and isinstance(node.body[0], ast.Expr)
        ):
            skipped.add(id(node.body[0].value))
        elif isinstance(node, ast.Call):
            if _is_log_call(node):
                skipped.update(
                    id(n)
                    for arg in [*node.args, *(k.value for k in node.keywords)]
                    for n in ast.walk(arg)
                )
                continue
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", "")
            )
            if name in review_classes:
                first = node.args[0] if node.args else None
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    if CODE_ONLY.match(first.value):
                        found.add(first.value)
                elif not node.args and review_classes[name]:
                    found.add(review_classes[name])
    for node in ast.walk(tree):
        if id(node) in skipped:
            continue
        head = None
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            head = node.value
        elif isinstance(node, ast.JoinedStr) and node.values:
            first = node.values[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                head = first.value
        match = CODE_HEAD.match(head) if head else None
        if match:
            found.add(match.group(1))
    return found


@functools.cache
def backend_codes() -> dict[str, set[str]]:
    review_classes = _review_error_classes()
    codes: dict[str, set[str]] = {}
    for path in _python_files():
        for code in _codes_in(path, review_classes):
            codes.setdefault(code, set()).add(str(path.relative_to(REPO)))
    return codes


def test_every_backend_error_code_has_a_label_in_the_web_ui():
    codes = backend_codes()
    assert len(codes) > 30, (
        "the scan found almost no codes: it no longer reads the backend"
    )
    labelled = _label_keys()
    missing = {
        code: sorted(files)[:3]
        for code, files in sorted(codes.items())
        if code not in labelled and code not in EXCLUDED
    }
    assert not missing, (
        "These codes reach the API as 'CODE: text' but have no message in apiErrorCodeMessages "
        "(src/ui/src/hooks/utils/graphql-error.ts) and are not in EXCLUDED: "
        f"{missing}"
    )


def test_excluded_codes_are_still_found_and_still_unlabelled():
    codes = backend_codes()
    labelled = _label_keys()
    stale = {code for code in EXCLUDED if code not in codes}
    labelled_too = {code for code in EXCLUDED if code in labelled}
    assert not stale, (
        f"EXCLUDED lists codes the backend no longer sends: {sorted(stale)}"
    )
    assert not labelled_too, (
        f"EXCLUDED lists codes the UI labels: {sorted(labelled_too)}"
    )
