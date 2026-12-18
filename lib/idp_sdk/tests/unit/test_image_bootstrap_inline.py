# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The inline ``ZipFile`` code of the image bootstrap: built from the source, and only that.

``build_inline_code`` joins ``oci_ecr.py`` and ``image_bootstrap_handler.py`` and strips
their docstrings and comments. These tests hold the properties the stack relies on:
the result runs on its own with only the standard library and boto3, it is the
sources and nothing else (the build compares syntax trees), and it fits the budget
the root template carries it under.
"""

import ast
import sys

import pytest

from idp_sdk._core import image_bootstrap_handler, image_bootstrap_inline, oci_ecr
from idp_sdk._core.image_bootstrap_inline import (
    InlineBuildError,
    build_inline_code,
    reference_tree,
    strip,
    without_source_only_imports,
)

ALLOWED_THIRD_PARTY = {"boto3", "botocore"}


@pytest.fixture(scope="module")
def code():
    return build_inline_code()


def test_the_code_compiles_and_fits_the_budget(code):
    compile(code, "index.py", "exec")
    size = len(code.encode("utf-8"))
    assert size <= image_bootstrap_inline.INLINE_BUDGET_BYTES, (
        f"the inline bootstrap is {size} bytes, over the "
        f"{image_bootstrap_inline.INLINE_BUDGET_BYTES}-byte budget"
    )
    # The YAML scalar the template carries adds escapes; it must stay within reach.
    assert len(image_bootstrap_inline.yaml_scalar(code)) < 80 * 1024


def test_the_code_is_ascii(code):
    code.encode("ascii")


def test_the_code_holds_no_docstring_and_no_comment_but_the_header(code):
    tree = ast.parse(code)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)):
            first = node.body[0]
            assert not (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ), getattr(node, "name", "module")
    comments = [line for line in code.splitlines() if line.lstrip().startswith("#")]
    assert comments == image_bootstrap_inline.HEADER.splitlines()


def test_the_code_is_the_sources_without_their_docstrings(code):
    copier = image_bootstrap_inline.SOURCES[0].read_text()
    handler = without_source_only_imports(image_bootstrap_inline.SOURCES[1].read_text())
    joined = ast.parse(code)
    expected = ast.parse(copier).body + ast.parse(handler).body
    assert len(joined.body) == len(expected) - 2  # the two module docstrings
    # Joined, the handler's module docstring is no longer a docstring; drop it first.
    handler_tree = ast.parse(handler)
    handler_tree.body = handler_tree.body[1:]
    assert reference_tree(code) == reference_tree(
        copier + "\n\n" + ast.unparse(handler_tree)
    )


def test_the_code_runs_standalone_and_answers_a_delete(code):
    """Executed as Lambda would, with no idp_sdk importable, it serves a request."""
    namespace: dict = {"__name__": "index"}
    blocked = sys.modules.get("idp_sdk")
    sys.modules["idp_sdk"] = None  # an import of idp_sdk now raises
    try:
        exec(compile(code, "index.py", "exec"), namespace)  # noqa: S102 - our own code
    finally:
        if blocked is not None:
            sys.modules["idp_sdk"] = blocked
        else:
            sys.modules.pop("idp_sdk", None)

    class Cfn:
        def describe_stacks(self, StackName):
            return {"Stacks": [{"StackStatus": "DELETE_IN_PROGRESS"}]}

    namespace["client"] = lambda service, region: Cfn()
    result = namespace["handler"](
        {
            "RequestType": "Delete",
            "StackId": "arn:aws:cloudformation:us-west-2:123456789012:stack/S/1",
            "LogicalResourceId": "ImageBootstrap",
            "PhysicalResourceId": "images-0",
            "ResourceProperties": {"Mode": "copy"},
        },
        None,
    )
    assert result["Status"] == "SUCCESS" and result["PhysicalResourceId"] == "images-0"
    assert "being deleted" in result["Reason"]


def test_every_name_the_handler_imports_from_the_copier_exists_there():
    names = image_bootstrap_inline.imported_names(
        image_bootstrap_inline.SOURCES[1].read_text()
    )
    assert names, "the source-only block imports nothing; the check reads nothing"
    for name in names:
        assert hasattr(oci_ecr, name), name
        assert getattr(image_bootstrap_handler, name) is getattr(oci_ecr, name)


def test_the_handler_imports_only_stdlib_and_boto3_outside_the_block():
    body = without_source_only_imports(image_bootstrap_inline.SOURCES[1].read_text())
    offending = []
    for node in ast.walk(ast.parse(body)):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [("." * node.level) + (node.module or "")]
        for name in names:
            top = name.split(".", 1)[0]
            if name.startswith(".") or not (
                top in sys.stdlib_module_names or top in ALLOWED_THIRD_PARTY
            ):
                offending.append(name)
    assert not offending


def test_every_permitted_third_party_module_is_imported():
    """A permitted module the handler no longer imports would be a vacuous allowance."""
    body = without_source_only_imports(image_bootstrap_inline.SOURCES[1].read_text())
    used = set()
    for node in ast.walk(ast.parse(body)):
        if isinstance(node, ast.Import):
            used.update(a.name.split(".", 1)[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            used.add(node.module.split(".", 1)[0])
    assert ALLOWED_THIRD_PARTY <= used, sorted(ALLOWED_THIRD_PARTY - used)


def test_the_publisher_builds_from_the_checkout_it_publishes(tmp_path):
    """Not from whichever idp_sdk the interpreter imports (#1094)."""
    target = tmp_path / image_bootstrap_inline.SOURCE_DIR_IN_CHECKOUT
    target.mkdir(parents=True)
    for source in image_bootstrap_inline.SOURCES:
        (target / source.name).write_text(source.read_text())
    copier = target / "oci_ecr.py"
    copier.write_text(copier.read_text() + "\nCHECKOUT_MARKER = 1\n")

    assert "CHECKOUT_MARKER = 1" in build_inline_code(tmp_path)
    assert "CHECKOUT_MARKER" not in build_inline_code()


# --- the stripper ---------------------------------------------------------------------


SAMPLE = '''"""Module docstring."""

import os  # a comment


class Only:
    """Only a docstring."""


class More:
    """A docstring."""

    value = 1  # trailing


def keeps_strings():
    """Docstring."""
    text = """line one

    # not a comment, inside a string
    line three"""
    return text, "# not a comment either"


def string_then_bracket():
    if True:
        return (
            """first
        second""", [
                1,
            ],
        )
'''


def test_strip_removes_docstrings_and_comments_and_keeps_every_string():
    stripped = strip(SAMPLE)
    namespace = {}
    exec(compile(stripped, "sample", "exec"), namespace)  # noqa: S102 - a literal above
    assert namespace["keeps_strings"]() == (
        "line one\n\n    # not a comment, inside a string\n    line three",
        "# not a comment either",
    )
    assert (
        "Module docstring" not in stripped
        and "a comment" not in stripped.split('"""')[0]
    )
    assert "trailing" not in stripped
    assert "class Only:\n  pass" in stripped
    assert namespace["More"].value == 1
    # A multi-line string's last line is followed by more code on the same line;
    # re-indentation must not touch it.
    assert namespace["string_then_bracket"]() == ("first\n        second", [1])


def test_reindent_sets_two_spaces_a_level_outside_strings():
    stripped = strip(SAMPLE)
    assert "\n  if True:\n    return (\n" in stripped
    leading = [len(line) - len(line.lstrip(" ")) for line in stripped.splitlines()]
    assert max(leading) <= 8, "a hanging indent survived"


def test_the_inline_code_is_two_space_indented():
    for line in build_inline_code().splitlines():
        indent = len(line) - len(line.lstrip(" "))
        if line.strip() and not line.lstrip().startswith(("'", '"')):
            assert indent % image_bootstrap_inline.INDENT == 0, line


def test_reference_tree_tells_different_code_apart():
    assert reference_tree("x = 1\n") != reference_tree("x = 2\n")
    assert reference_tree('def f():\n    """d"""\n    return 1\n') == reference_tree(
        "def f():\n    return 1\n"
    )


def test_strip_refuses_when_its_output_differs(monkeypatch):
    """The build's own equivalence check is live: a broken cut is refused."""
    original = image_bootstrap_inline.reference_tree
    calls = []

    def lying(text):
        calls.append(text)
        return original(text) + ("" if len(calls) % 2 else "x")

    monkeypatch.setattr(image_bootstrap_inline, "reference_tree", lying)
    with pytest.raises(InlineBuildError, match="changed the code"):
        strip(SAMPLE)


def test_the_source_only_block_must_hold_only_copier_imports():
    text = (
        "import os\n"
        f"{image_bootstrap_inline.BEGIN_MARKER}\n"
        "from idp_common import thing\n"
        f"{image_bootstrap_inline.END_MARKER}\n"
    )
    with pytest.raises(InlineBuildError, match="only imports from oci_ecr"):
        without_source_only_imports(text)
    with pytest.raises(InlineBuildError, match="expected one"):
        without_source_only_imports("import os\n")


def test_an_edit_to_a_bootstrap_source_rebuilds_the_main_template():
    """Smart rebuild must see these files, or a publish ships stale inline code."""
    from idp_sdk._core.publish import IDPPublisher

    publisher = IDPPublisher.__new__(IDPPublisher)
    main = publisher.get_component_dependencies()["main"]
    for name in image_bootstrap_inline.SOURCE_NAMES:
        expected = "./" + str(image_bootstrap_inline.SOURCE_DIR_IN_CHECKOUT / name)
        assert expected in main
        assert (image_bootstrap_inline._HERE / name).is_file()


def test_the_publisher_fills_every_bootstrap_token_and_only_when_present():
    from idp_sdk._core.publish import IDPPublisher

    publisher = IDPPublisher.__new__(IDPPublisher)
    assert (
        image_bootstrap_inline.PLACEHOLDER
        not in publisher.image_bootstrap_replacements("")
    )
    assert (
        publisher.image_bootstrap_replacements("")["<IMAGES_MANIFEST_KEY_TOKEN>"] == ""
    )
