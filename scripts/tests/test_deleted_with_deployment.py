# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Retained resources that deleting the deployment removes (issue #2964).

A resource with ``DeletionPolicy: Retain`` and ``Metadata:
IdpDeleteWithDeployment: true`` is retained only so that an update which removes it
does not fail (#315). ``idp-cli delete`` removes it once CloudFormation has skipped
it, from ``idp_sdk._core.stack.DELETED_WITH_DEPLOYMENT``, and the Terraform
translator leaves it out of the module's retained addresses, so ``idp-cli delete
--terraform`` destroys it. These tests tie the SDK's map to the templates in both
directions, so a role marked in a template cannot be left behind by the
CloudFormation delete, and the map cannot name a role the template no longer marks.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import image_inventory  # noqa: E402

from idp_sdk._core.stack import DELETED_WITH_DEPLOYMENT  # noqa: E402

pytestmark = pytest.mark.unit

MARKER = "IdpDeleteWithDeployment"
_NESTED = re.compile(r"^\./(.+?)/\.aws-sam/packaged\.ya?ml$")


def _marked(template: str) -> List[Tuple[str, dict]]:
    resources = image_inventory.load_template(template, REPO).get("Resources") or {}
    return [
        (logical_id, body)
        for logical_id, body in resources.items()
        if isinstance(body, dict) and MARKER in (body.get("Metadata") or {})
    ]


def _nested_stacks() -> Dict[str, str]:
    """``{logical id in the main template: nested template path}``."""
    root = image_inventory.load_template("template.yaml", REPO)
    found = {}
    for logical_id, body in (root.get("Resources") or {}).items():
        if (body or {}).get("Type") != "AWS::CloudFormation::Stack":
            continue
        url = str(((body or {}).get("Properties") or {}).get("TemplateURL") or "")
        match = _NESTED.match(url)
        if match:
            found[logical_id] = f"{match.group(1)}/template.yaml"
    return found


def test_the_sdk_map_is_every_marked_resource_of_the_main_stack_tree():
    marked = {}
    for logical_id, template in _nested_stacks().items():
        names = tuple(sorted(name for name, _ in _marked(template)))
        if names:
            marked[logical_id] = names
    assert marked, "no template marks a resource; the map and its cleanup are dead"
    assert {k: tuple(sorted(v)) for k, v in DELETED_WITH_DEPLOYMENT.items()} == marked


def test_only_the_main_stack_tree_marks_a_resource():
    """The cleanup reads the main stack's nested stacks only, so the marker
    anywhere else (the main template itself, an extension) would remove nothing."""
    covered = set(_nested_stacks().values())
    templates = subprocess.run(
        ["bash", "scripts/discover_templates.sh", "cfn"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert templates
    stray = [
        f"{t}: {name}" for t in templates if t not in covered for name, _ in _marked(t)
    ]
    assert not stray, stray


@pytest.mark.parametrize(
    "template", sorted(set(_nested_stacks().values())), ids=lambda t: t
)
def test_a_marked_resource_is_a_retained_role_marked_true(template):
    """The SDK deletes roles only, and the translator reads the marker as the
    boolean ``true``; ``Retain`` is what the marker qualifies."""
    for name, body in _marked(template):
        assert body.get("Type") == "AWS::IAM::Role", f"{template}: {name}"
        assert body["Metadata"][MARKER] is True, f"{template}: {name}"
        assert body.get("DeletionPolicy") == "Retain", f"{template}: {name}"
