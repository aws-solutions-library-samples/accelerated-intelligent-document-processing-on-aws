# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The live checks' view of the stack's Cognito groups.

A capability group (``Metadata: idp:group-kind: capability``) grants a permission,
not a role, so the role-group helpers leave it out, as the RBAC manifest generator
does; the helper that builds a pool matching the stack's keeps it.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "security" / "live_checks")
)

import cognito_groups  # noqa: E402

pytestmark = pytest.mark.unit


def _template():
    def group(name, precedence, capability=False):
        res = {
            "Type": "AWS::Cognito::UserPoolGroup",
            "Properties": {"GroupName": name, "Precedence": precedence},
        }
        if capability:
            res["Metadata"] = {"idp:group-kind": "capability"}
        return res

    return {
        "Resources": {
            "Admin": group("Admin", 0),
            "Viewer": group("Viewer", 4),
            "Revealer": group("PiiRevealer", 10, capability=True),
            "Other": {"Type": "AWS::S3::Bucket"},
        }
    }


def test_role_groups_leave_out_capability_groups():
    assert cognito_groups.cognito_role_groups(_template()) == {"Admin", "Viewer"}
    assert cognito_groups.cognito_role_groups_ordered(_template()) == [
        "Admin",
        "Viewer",
    ]


def test_every_group_is_kept_for_a_matching_pool():
    assert cognito_groups.cognito_groups_ordered(_template()) == [
        "Admin",
        "Viewer",
        "PiiRevealer",
    ]


def test_the_shipped_template_marks_pii_revealer_as_a_capability():
    template = cognito_groups.load_template()
    assert "PiiRevealer" not in cognito_groups.cognito_role_groups(template)
    assert "PiiRevealer" in cognito_groups.cognito_groups_ordered(template)
