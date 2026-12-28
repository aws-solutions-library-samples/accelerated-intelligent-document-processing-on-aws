# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""`idp_sdk/_core/oci_ecr.py` must import nothing but the standard library and boto3.

The stack's image bootstrap is an inline `ZipFile` function, the one function that
cannot be an image because it fills the repository the images come from. Its body
is this module concatenated with the custom-resource handler, and the Lambda
python3.12 runtime provides only the standard library, boto3 and botocore. An
import of anything else (`idp_sdk`, `idp_common`, pydantic, yaml) works in every
test here and fails at the first stack create, so the constraint is checked
statically and by loading the file on its own.
"""

import ast
import importlib.util
import sys
from pathlib import Path

import idp_sdk._core.oci_ecr as module

SOURCE = Path(module.__file__)
ALLOWED_THIRD_PARTY = {"boto3", "botocore"}


def _imports(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node, alias.name
        elif isinstance(node, ast.ImportFrom):
            yield node, ("." * node.level) + (node.module or "")


def test_every_import_is_stdlib_or_boto3():
    tree = ast.parse(SOURCE.read_text(), filename=str(SOURCE))
    offending = []
    seen = []
    for node, name in _imports(tree):
        seen.append(name)
        top = name.split(".", 1)[0]
        if name.startswith(".") or not (
            top in sys.stdlib_module_names or top in ALLOWED_THIRD_PARTY
        ):
            offending.append(f"line {node.lineno}: {name}")
    assert seen, "the import walk found nothing; the check is not reading the module"
    assert not offending, (
        "oci_ecr.py is inlined into a ZipFile Lambda that has only the standard "
        "library and boto3; imports unaccounted for by the stdlib or "
        f"ALLOWED_THIRD_PARTY: {offending}"
    )


def test_the_check_rejects_a_first_party_import():
    """The walk above must flag the import shapes that would break the bootstrap."""
    for line in (
        "import idp_sdk",
        "from idp_common import x",
        "from . import y",
        "import yaml",
    ):
        node, name = next(_imports(ast.parse(line)))
        top = name.split(".", 1)[0]
        assert name.startswith(".") or not (
            top in sys.stdlib_module_names or top in ALLOWED_THIRD_PARTY
        ), line


def test_the_file_loads_standalone_under_another_name():
    """Loaded as a bare file, outside its package, as inline code is."""
    spec = importlib.util.spec_from_file_location("bootstrap_copy_probe", SOURCE)
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    assert probe.Copier.__module__ == "bootstrap_copy_probe"
    assert not [n for n in vars(probe) if n in ("idp_sdk", "idp_common")]


def test_every_permitted_third_party_module_is_imported():
    """A permitted module the code no longer imports would be a vacuous allowance."""
    tree = ast.parse(SOURCE.read_text(), filename=str(SOURCE))
    used = {name.split(".", 1)[0] for _node, name in _imports(tree)}
    assert ALLOWED_THIRD_PARTY <= used, sorted(ALLOWED_THIRD_PARTY - used)
