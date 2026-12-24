# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The simulator control-endpoint signer is one module, with one vendored copy.

``idp_feature_sdk.simulator_auth`` signs requests to a marketplace simulator's
IAM-authorized control endpoint. The host's ``unsubscribe_feature`` function signs
the same call, but its image does not install ``idp_feature_sdk``, so it imports a
byte-identical copy committed beside its ``index.py`` (the guarded-vendoring shape
of ``cognito_groups.py`` in ``test_cognito_groups_vendored.py``).

What the tests below hold:

* every committed copy is byte-identical to the canonical module;
* each copy is imported by the ``index.py`` beside it, so a copy cannot linger
  unused while the function signs some other way;
* the module imports only the standard library, ``boto3`` and ``botocore``, and
  nothing package-relative, so the copy works where the package is not installed.

The canonical module is read by path, never imported through the package: an
editable install may resolve to a different checkout.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
CANONICAL = REPO / "lib/idp_feature_sdk/idp_feature_sdk/simulator_auth.py"
COPY_NAME = "simulator_auth.py"

#: The functions that sign a simulator control call and carry the copy.
CARRIERS = ("feature-platform/main-stack-extensions/lambdas/unsubscribe_feature",)

IMPORTABLE_PACKAGES = {"boto3", "botocore", "__future__"}


def _tracked_copies() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", f"*/{COPY_NAME}"],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    return [REPO / p for p in out if REPO / p != CANONICAL]


def test_the_canonical_module_exists() -> None:
    assert CANONICAL.is_file()


def test_every_copy_is_a_carrier_and_every_carrier_has_a_copy() -> None:
    copies = {p.parent.relative_to(REPO).as_posix() for p in _tracked_copies()}
    assert copies == set(CARRIERS)


@pytest.mark.parametrize("carrier", CARRIERS)
def test_the_copy_is_byte_identical(carrier: str) -> None:
    copy = REPO / carrier / COPY_NAME
    assert copy.read_bytes() == CANONICAL.read_bytes(), (
        f"{copy.relative_to(REPO)} differs from {CANONICAL.relative_to(REPO)}; "
        f"copy the canonical module over it."
    )


@pytest.mark.parametrize("carrier", CARRIERS)
def test_the_carrier_imports_its_copy(carrier: str) -> None:
    tree = ast.parse((REPO / carrier / "index.py").read_text(encoding="utf-8"))
    imported = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.level == 0
    } | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert "simulator_auth" in imported
    assert "idp_feature_sdk.simulator_auth" not in imported


def test_the_module_imports_only_the_standard_library_and_boto() -> None:
    tree = ast.parse(CANONICAL.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0, "a package-relative import breaks the copy"
            names = [node.module or ""]
        elif isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        else:
            continue
        for name in names:
            top = name.split(".")[0]
            assert top in IMPORTABLE_PACKAGES or top in sys.stdlib_module_names, name
