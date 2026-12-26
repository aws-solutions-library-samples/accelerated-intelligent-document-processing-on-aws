# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""No template holds an ``Fn::If`` whose two branches are the same.

Such a conditional reads as a decision the template makes and makes none. The API
resolver stack held twelve, each ``!If [ShouldCreate<X>Bucket, <name>, <name>]``:
the parent already passes the bucket in use, the created one or the existing one,
so the condition had nothing left to choose, and a reader looking for the created
bucket's branch found the existing bucket's name on both sides. Every template the
content discovery finds (``scripts/discover_templates.sh cfn``) is read, so a new
template is covered without being listed.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Iterator

import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

REPO_ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.unit


class _CfnLoader(_YamlLoaderBase):
    """A safe loader that keeps CloudFormation short-form tags as ``Fn::`` mappings."""


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {f"Fn::{suffix}": loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {f"Fn::{suffix}": loader.construct_sequence(node, deep=True)}
    return {f"Fn::{suffix}": loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _tag)


def _templates() -> list[str]:
    out = subprocess.run(
        ["bash", "scripts/discover_templates.sh", "cfn"],
        capture_output=True,
        text=True,
        check=True,
        cwd=REPO_ROOT,
    )
    paths = [line.strip() for line in out.stdout.splitlines() if line.strip()]
    assert paths, "template discovery returned nothing: this test would be vacuous"
    return paths


def _identical_ifs(value: Any, path: str = "") -> Iterator[str]:
    if isinstance(value, dict):
        branches = value.get("Fn::If")
        if isinstance(branches, list) and len(branches) == 3:
            condition, when_true, when_false = branches
            if when_true == when_false:
                yield f"{path} (condition {condition})"
        for key, item in value.items():
            yield from _identical_ifs(item, f"{path}/{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _identical_ifs(item, f"{path}/{index}")


def find_identical_ifs(text: str) -> list[str]:
    return list(_identical_ifs(yaml.load(text, Loader=_CfnLoader)))  # nosec B506 - safe-loader subclass


def test_the_check_finds_an_identical_conditional():
    """Non-vacuity: the shape this file refuses is the shape it finds."""
    text = (
        "Resources:\n"
        "  F:\n"
        "    Properties:\n"
        "      Bucket: !If\n"
        "        - ShouldCreateReportingBucket\n"
        "        - !Ref ReportingBucketName\n"
        "        - !Ref ReportingBucketName\n"
        "      Other: !If [C, !Ref A, !Ref B]\n"
    )
    assert find_identical_ifs(text) == [
        "/Resources/F/Properties/Bucket (condition ShouldCreateReportingBucket)"
    ]


@pytest.mark.parametrize("template", _templates())
def test_no_conditional_has_identical_branches(template):
    found = find_identical_ifs((REPO_ROOT / template).read_text())
    assert found == [], (
        f"{template} has Fn::If with the same value on both branches: {found}. "
        "Write the value once, or give each branch the value it is for."
    )
