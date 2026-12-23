# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The CI CodeBuild role can create a stack from a template with the SAM transform.

CloudFormation authorises the change set a transform needs against the transform's
AWS-owned ARN as well as against the stack, so the role's `cloudformation:*` on
`stack/idp-*` does not cover it. The feature extensions the variant probes install
keep the transform; without this grant their create was refused within seconds
and `OnFailure=DELETE` removed the stack, which is what the `piitok` probe met.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_iam_trust_policy_partitions import load_template
from test_stale_bucket_reaper import (
    _as_list,
    _runs_as_role,
    _statements_for_role,
)

pytestmark = pytest.mark.unit

TEMPLATE = Path(__file__).resolve().parents[1] / "cfn" / "codepipeline-s3.yml"
ROLE = "CodeBuildRole"
TRANSFORM_ARN_TAIL = ":aws:transform/Serverless-2016-10-31"
FEATURE_TEMPLATES = sorted(
    (Path(__file__).resolve().parents[3] / "feature-platform").glob("*/template.yaml")
)


def _covers_transform(statement: dict) -> bool:
    actions = {a.lower() for a in _as_list(statement.get("Action"))}
    if statement.get("Effect") != "Allow" or not (
        actions & {"cloudformation:createchangeset", "cloudformation:*", "*"}
    ):
        return False
    for resource in _as_list(statement.get("Resource")):
        text = resource if isinstance(resource, str) else str(resource.get("Fn::Sub"))
        if text == "*" or text.endswith(TRANSFORM_ARN_TAIL):
            return True
    return False


def test_the_role_may_create_a_change_set_on_the_sam_transform():
    template = load_template(TEMPLATE)
    assert _runs_as_role(template, ROLE), f"no CodeBuild project runs as {ROLE}"
    assert any(_covers_transform(s) for s in _statements_for_role(template, ROLE))


def test_the_premise_holds_an_extension_template_declares_the_transform():
    """The grant is needed because extensions keep the transform. If none did, it
    would be dead weight on a CI role and should go."""
    assert FEATURE_TEMPLATES, "no feature templates found"
    assert any(
        "Transform: AWS::Serverless-2016-10-31" in path.read_text()
        for path in FEATURE_TEMPLATES
    )


def _covers_host_values(statement: dict) -> bool:
    actions = {a.lower() for a in _as_list(statement.get("Action"))}
    if statement.get("Effect") != "Allow" or not (
        actions & {"ssm:getparameter", "ssm:*", "*"}
    ):
        return False
    for resource in _as_list(statement.get("Resource")):
        text = resource if isinstance(resource, str) else str(resource.get("Fn::Sub"))
        if text.endswith(":parameter/idp/idp-*"):
            return True
    return False


def test_the_role_may_read_the_hosts_published_values():
    """idp-feature-cli deploy reads /idp/<host>/ContractVersion with the installing
    identity and refuses an unreadable set, so a probe that installs an extension
    needs the read on the idp-* hosts it deploys."""
    template = load_template(TEMPLATE)
    statements = _statements_for_role(template, ROLE)
    assert any(_covers_host_values(s) for s in statements)


def test_the_host_value_grant_is_read_only_and_scoped_to_ci_hosts():
    template = load_template(TEMPLATE)
    for statement in _statements_for_role(template, ROLE):
        actions = {a.lower() for a in _as_list(statement.get("Action"))}
        if not any(a.startswith("ssm:") for a in actions):
            continue
        assert actions == {"ssm:getparameter"}, actions
        for resource in _as_list(statement.get("Resource")):
            text = (
                resource if isinstance(resource, str) else str(resource.get("Fn::Sub"))
            )
            assert text.endswith(":parameter/idp/idp-*"), text
