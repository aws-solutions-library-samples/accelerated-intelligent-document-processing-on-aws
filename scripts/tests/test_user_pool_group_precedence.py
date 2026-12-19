# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""No Cognito group the solution declares has a precedence of 0.

The hashicorp/aws provider reads a precedence of 0 as unset and does not send it,
so the Terraform module's group was created with no precedence (measured), and
Cognito ranks a group with no precedence below every group that has one: the
Admin group, at 0 under CloudFormation, came last under Terraform. Parity between
the two reported it. The groups therefore start at 1, which keeps their order the
same under both. The translator cannot refuse a 0 itself, because the release
replay translates earlier releases' templates, which set it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from repo_files import tracked_paths

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
GROUP_TYPE = "AWS::Cognito::UserPoolGroup"


def _groups(root: Path = REPO_ROOT) -> dict[str, dict]:
    from idp_sdk._core.cfn_yaml import load_cfn_template

    root = root.resolve()
    out = {}
    for path in tracked_paths(root, "*.yaml", "*.yml"):
        text = path.read_text(errors="replace")
        if "AWSTemplateFormatVersion" not in text or GROUP_TYPE not in text:
            continue
        resources = load_cfn_template(str(path)).get("Resources") or {}
        for name, res in resources.items():
            if res.get("Type") == GROUP_TYPE:
                rel = path.relative_to(root).as_posix()
                out[f"{rel}:{name}"] = res.get("Properties") or {}
    return out


GROUPS = _groups()


def test_the_solutions_groups_are_found():
    assert "template.yaml:AdminGroup" in GROUPS


@pytest.mark.parametrize("where", sorted(GROUPS))
def test_no_group_has_precedence_zero(where):
    precedence = GROUPS[where].get("Precedence")
    assert precedence != 0 and precedence != "0", (
        f"{where} has Precedence 0, which a Terraform deployment's group would not "
        "get (the hashicorp/aws provider does not send 0): start at 1"
    )


def test_the_role_groups_keep_their_order():
    order = ["Admin", "Author", "Reviewer", "Annotator", "Viewer"]
    by_name = {
        props.get("GroupName"): props.get("Precedence")
        for where, props in GROUPS.items()
        if where.startswith("template.yaml:")
    }
    ranks = [by_name[g] for g in order]
    assert ranks == sorted(ranks) and len(set(ranks)) == len(ranks), by_name
