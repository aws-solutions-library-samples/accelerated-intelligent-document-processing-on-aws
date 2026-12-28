# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""An identity that deploys with the example CloudFormation service role may read
the host values ``idp-feature-cli deploy`` reads before it installs an extension.

``idp-feature-cli deploy`` reads ``/idp/<host>/ContractVersion`` with
``ssm:GetParameter`` as the identity running it, before it creates anything and
also when ``--role-arn`` passes a service role, and refuses the install when the
read is denied (``idp_feature_sdk.host_values``). The identities that deploy with
the service role in
``iam-roles/cloudformation-management/IDP-Cloudformation-Service-Role.yaml`` are
given its ``PassRolePolicy`` managed policy, so that policy carries the read,
bounded to the hosts the role may deploy.

The parameter name and the action are taken from the installer's own code, so a
change to where or how it reads fails here rather than at an install.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
from test_iam_trust_policy_partitions import load_template
from test_stale_bucket_reaper import _as_list

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "lib" / "idp_feature_sdk"))

from idp_feature_sdk import host_values as hv  # noqa: E402

pytestmark = pytest.mark.unit

SERVICE_ROLE = (
    REPO
    / "iam-roles"
    / "cloudformation-management"
    / "IDP-Cloudformation-Service-Role.yaml"
)

PSEUDO = {
    "AWS::Partition": "aws-us-gov",
    "AWS::Region": "us-gov-west-1",
    "AWS::AccountId": "111122223333",
}


class _RecordingSsm:
    """The SSM calls the installer makes, by operation name."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    def get_parameter(self, Name):  # noqa: N803 - boto3's keyword
        self.calls.append(("GetParameter", Name))
        return {"Parameter": {"Value": hv.CONTRACT_VERSION}}


def _installer_reads(host: str) -> list[tuple[str, str]]:
    ssm = _RecordingSsm()
    hv.published_contract_version(ssm, host)
    return [(f"ssm:{op}", name) for op, name in ssm.calls]


def _arn(name: str, region: str = PSEUDO["AWS::Region"]) -> str:
    return (
        f"arn:{PSEUDO['AWS::Partition']}:ssm:{region}:"
        f"{PSEUDO['AWS::AccountId']}:parameter{name}"
    )


def _resolve(resource, extra: dict[str, str]) -> str | None:
    """A literal, or a ``!Sub`` whose every variable is a pseudo parameter or in
    ``extra``. Anything else is not a resource this test can evaluate."""
    text = resource if isinstance(resource, str) else (resource or {}).get("Fn::Sub")
    if not isinstance(text, str):
        return None
    values = {**PSEUDO, **extra}
    if set(re.findall(r"\$\{([^}]+)\}", text)) - set(values):
        return None
    return re.sub(r"\$\{([^}]+)\}", lambda m: values[m.group(1)], text)


def _iam_match(pattern: str, value: str) -> bool:
    """IAM's resource matching: ``*`` any run of characters, ``?`` one."""
    regex = "".join(
        ".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern
    )
    return re.fullmatch(regex, value) is not None


def _allows(statements, action: str, arn: str, extra: dict[str, str]) -> bool:
    for statement in statements:
        if statement.get("Effect") != "Allow" or statement.get("Condition"):
            continue
        actions = [str(a).lower() for a in _as_list(statement.get("Action"))]
        if not any(_iam_match(a, action.lower()) for a in actions):
            continue
        for resource in _as_list(statement.get("Resource")):
            pattern = _resolve(resource, extra)
            if pattern is not None and _iam_match(pattern, arn):
                return True
    return False


def _deployer_statements() -> list[dict]:
    template = load_template(SERVICE_ROLE)
    policy = template["Resources"]["PassRolePolicy"]
    assert policy["Type"] == "AWS::IAM::ManagedPolicy"
    # The premise: this is the policy the stack hands to the deploying identities.
    outputs = template.get("Outputs") or {}
    assert outputs["PassRolePolicyArn"]["Value"] == {"Ref": "PassRolePolicy"}
    return _as_list(policy["Properties"]["PolicyDocument"]["Statement"])


def test_the_installer_reads_the_contract_version_with_get_parameter():
    assert _installer_reads("idp-prod") == [
        ("ssm:GetParameter", "/idp/idp-prod/ContractVersion")
    ]


@pytest.mark.parametrize("region", ["us-gov-west-1", "us-gov-east-1"])
def test_a_deployer_may_read_the_values_of_a_host_the_role_may_deploy(region):
    """In every Region, as the service role itself may be used in every Region."""
    statements = _deployer_statements()
    extra = {"ManagedStackNamePrefix": "idp"}
    for action, name in _installer_reads("idp-prod"):
        assert _allows(statements, action, _arn(name, region), extra), name
    for value in hv.HOST_VALUE_NAMES:
        name = hv.parameter_name("idp-prod", value)
        assert _allows(statements, "ssm:GetParameter", _arn(name, region), extra)


def test_the_read_is_bounded_to_the_hosts_the_role_may_deploy():
    statements = _deployer_statements()
    extra = {"ManagedStackNamePrefix": "acme"}
    allowed = _arn(hv.contract_version_parameter("acme-idp"))
    other = _arn(hv.contract_version_parameter("other"))
    outside = _arn("/acme-settings/x")
    assert _allows(statements, "ssm:GetParameter", allowed, extra)
    assert not _allows(statements, "ssm:GetParameter", other, extra)
    assert not _allows(statements, "ssm:GetParameter", outside, extra)


def test_the_ssm_grant_is_get_parameter_only_and_partition_safe():
    statements = [
        s
        for s in _deployer_statements()
        if any(str(a).lower().startswith("ssm:") for a in _as_list(s.get("Action")))
    ]
    assert len(statements) == 1, statements
    (statement,) = statements
    assert _as_list(statement["Action"]) == ["ssm:GetParameter"]
    for resource in _as_list(statement["Resource"]):
        assert resource["Fn::Sub"].startswith("arn:${AWS::Partition}:ssm:")


#: What the policy has been created with since the template first shipped it.
#: ``Description`` and ``Path`` of an ``AWS::IAM::ManagedPolicy`` can change only
#: by replacement, and with a fixed ``ManagedPolicyName`` the replacement cannot be
#: created, so an edit to either fails every existing stack's update. Measured: a
#: change set from an edited Description reported PassRolePolicy as Replacement:
#: True; a new statement updated the same policy in place to a new version.
PASS_ROLE_POLICY_DESCRIPTION = (
    "Policy to allow passing the IDP CloudFormation service role to CloudFormation"
)


def test_the_policy_can_still_be_updated_in_place():
    template = load_template(SERVICE_ROLE)
    properties = template["Resources"]["PassRolePolicy"]["Properties"]
    assert properties["Description"] == PASS_ROLE_POLICY_DESCRIPTION
    assert "Path" not in properties
    assert properties["ManagedPolicyName"] == {
        "Fn::Sub": "${AWS::StackName}-PassRolePolicy"
    }
