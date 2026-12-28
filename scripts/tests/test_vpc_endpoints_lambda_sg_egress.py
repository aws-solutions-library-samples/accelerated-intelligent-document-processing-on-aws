# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""What the endpoints stack does to the Lambda security group it is given.

``scripts/vpc-endpoints.yaml`` takes the Lambda functions' group as
``LambdaSecurityGroupId`` and can add one outbound rule to it,
``LambdaToVpcEndpointsEgress`` (a standalone ``AWS::EC2::SecurityGroupEgress``).
Adding that rule is not additive: measured live, CloudFormation revokes the group's
default allow-all outbound rules when it creates the resource, so a group that
allowed all outbound traffic is left allowing only HTTPS to the endpoint security
group, and deleting the resource leaves it with whatever else it has, which after
that revoke is nothing.

So the rule is controlled by ``LambdaSecurityGroupEgressRule``, which has **no
default**. A fresh deploy and an update of a stack created before the parameter
existed need different answers — "none" leaves a new stack's group alone, while
"none" on an old stack deletes the only outbound rule its group may have left — and
a default would give one of them the wrong answer without saying so. Without a value
CloudFormation refuses the create or update before changing anything.

These tests hold four properties:

* the template: the parameter has no default and two values, and the only resource
  in the template that changes the supplied group is the conditional rule, so
  "none" changes nothing on a fresh deploy;
* the update path: the rule keeps the logical id and properties it had before the
  parameter existed, so an old stack updated with "https-to-endpoints" keeps its
  rule untouched rather than replacing it;
* ``deploy-vpc-endpoints.py`` and ``check-vpc-endpoints.sh`` choose the value the
  same way, on stubbed AWS clients, for a new stack, an old stack, and a stack that
  already stores a value.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import runpy
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import yaml
from botocore.exceptions import ClientError

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_TEMPLATE = _REPO / "scripts" / "vpc-endpoints.yaml"
_PY_HELPER = _REPO / "scripts" / "deploy-vpc-endpoints.py"
_SH_HELPER = _REPO / "scripts" / "check-vpc-endpoints.sh"

PARAM = "LambdaSecurityGroupEgressRule"
RULE = "LambdaToVpcEndpointsEgress"

#: The rule's properties as every endpoints stack created before the parameter
#: existed holds them. Every property of AWS::EC2::SecurityGroupEgress requires
#: replacement, and a replacement of this resource on an old stack would revoke and
#: re-add the group's only outbound rule, so these must not change.
RULE_PROPERTIES_BEFORE_THE_PARAMETER = {
    "GroupId": {"Ref": "LambdaSecurityGroupId"},
    "IpProtocol": "tcp",
    "FromPort": 443,
    "ToPort": 443,
    "DestinationSecurityGroupId": {"Ref": "VpcEndpointSecurityGroup"},
    "Description": {"Fn::Sub": "Allow HTTPS to VPC endpoints (${IDPStackName})"},
}


class _CfnLoader(_YamlLoaderBase):
    pass


def _intrinsic(loader: yaml.Loader, suffix: str, node: yaml.Node) -> dict[str, Any]:
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)  # type: ignore[arg-type]
    return {"Ref" if suffix == "Ref" else f"Fn::{suffix}": value}


_CfnLoader.add_multi_constructor("!", _intrinsic)


@pytest.fixture(scope="module")
def template() -> dict[str, Any]:
    return yaml.load(_TEMPLATE.read_text(encoding="utf-8"), Loader=_CfnLoader)  # noqa: S506 - safe-loader subclass


def _references(node: Any, name: str, path: str = "") -> list[str]:
    """Every property path under ``node`` holding ``{"Ref": name}``."""
    if node == {"Ref": name}:
        return [path]
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            found += _references(value, name, f"{path}.{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            found += _references(value, name, f"{path}[{i}]")
    return found


def _condition_holds(template: dict[str, Any], condition: str, value: str) -> bool:
    """Evaluate one of the template's conditions for a value of the parameter."""
    expr = template["Conditions"][condition]
    assert set(expr) == {"Fn::Equals"}, expr
    left, right = expr["Fn::Equals"]
    assert left == {"Ref": PARAM}, expr
    return value == right


def _active_changes_to_the_group(template: dict[str, Any], value: str) -> list[str]:
    """Resources that would change the supplied group, for a parameter value."""
    active = []
    for name, resource in template["Resources"].items():
        if resource["Type"] not in (
            "AWS::EC2::SecurityGroupEgress",
            "AWS::EC2::SecurityGroupIngress",
        ):
            continue
        if resource.get("Properties", {}).get("GroupId") != {
            "Ref": "LambdaSecurityGroupId"
        }:
            continue
        condition = resource.get("Condition")
        if condition is None or _condition_holds(template, condition, value):
            active.append(name)
    return active


# ── The template ─────────────────────────────────────────────────────────────


def test_the_parameter_has_no_default_and_two_values(template) -> None:
    """A default would silently give a fresh deploy or an old stack the wrong one."""
    param = template["Parameters"][PARAM]
    assert "Default" not in param, param
    assert param["AllowedValues"] == ["none", "https-to-endpoints"], param


def test_the_supplied_group_is_changed_only_by_the_conditional_rule(template) -> None:
    """Closes the universe: any other use of the group is a finding here.

    The endpoint group's ingress rule names the Lambda group as a *source*, which
    changes the endpoint group, not the Lambda group.
    """
    uses = {
        f"{name}{path}"
        for name, resource in template["Resources"].items()
        for path in _references(resource, "LambdaSecurityGroupId")
    }
    assert uses == {
        "VpcEndpointSecurityGroup.Properties.SecurityGroupIngress[0].SourceSecurityGroupId",
        f"{RULE}.Properties.GroupId",
    }, uses


def test_none_changes_nothing_on_the_group(template) -> None:
    assert _active_changes_to_the_group(template, "none") == []


def test_https_to_endpoints_adds_exactly_the_rule(template) -> None:
    assert _active_changes_to_the_group(template, "https-to-endpoints") == [RULE]


def test_an_old_stack_keeps_its_rule_untouched(template) -> None:
    """Same logical id, same properties: the update is a no-op for the resource."""
    resource = template["Resources"][RULE]
    assert resource["Type"] == "AWS::EC2::SecurityGroupEgress"
    assert resource["Properties"] == RULE_PROPERTIES_BEFORE_THE_PARAMETER
    for policy in ("DeletionPolicy", "UpdateReplacePolicy"):
        # Retaining a rule that names the endpoint group would stop that group, and
        # so the stack, from being deleted.
        assert policy not in resource, resource


# ── deploy-vpc-endpoints.py, on stub clients ─────────────────────────────────

EGRESS_EVERYWHERE = [{"IpProtocol": "-1", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}]
HTTPS_ANYWHERE = [
    {"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443,
     "IpRanges": [{"CidrIp": "0.0.0.0/0"}]},
]  # fmt: skip
ONLY_TO_ENDPOINTS = [
    {"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443,
     "UserIdGroupPairs": [{"GroupId": "sg-endpoints"}]},
]  # fmt: skip
HTTP_ANYWHERE = [
    {"IpProtocol": "tcp", "FromPort": 80, "ToPort": 80,
     "IpRanges": [{"CidrIp": "0.0.0.0/0"}]},
]  # fmt: skip
EGRESS_EVERYWHERE_IPV6 = [{"IpProtocol": "-1", "Ipv6Ranges": [{"CidrIpv6": "::/0"}]}]
UNREADABLE = None
NEW_STACK = None
OLD_STACK: dict[str, str] = {"CreateSqsEndpoint": "true"}


def _stub_session(
    egress: list[dict[str, Any]] | None,
    stack_params: dict[str, str] | None,
    all_exist: bool = False,
) -> type:
    class _EC2:
        def describe_vpcs(self, VpcIds: list[str]) -> dict[str, Any]:  # noqa: N803 - boto3 casing
            return {"Vpcs": [{"CidrBlock": "10.0.0.0/16"}]}

        def describe_vpc_endpoints(
            self, Filters: list[dict[str, Any]]
        ) -> dict[str, Any]:  # noqa: N803
            return {"VpcEndpoints": [{"State": "available"}] if all_exist else []}

        def describe_security_groups(self, GroupIds: list[str]) -> dict[str, Any]:  # noqa: N803
            if egress is None:
                raise ClientError(
                    {"Error": {"Code": "UnauthorizedOperation", "Message": "denied"}},
                    "DescribeSecurityGroups",
                )
            return {
                "SecurityGroups": [
                    {"GroupId": GroupIds[0], "IpPermissionsEgress": egress}
                ]
            }

    class _CF:
        def describe_stacks(self, StackName: str) -> dict[str, Any]:  # noqa: N803
            if StackName.endswith("-VPCEndpoints"):
                if stack_params is None:
                    raise ClientError(
                        {
                            "Error": {
                                "Code": "ValidationError",
                                "Message": "Stack does not exist",
                            }
                        },
                        "DescribeStacks",
                    )
                return {"Stacks": [{
                    "StackStatus": "UPDATE_COMPLETE",
                    "Parameters": [
                        {"ParameterKey": k, "ParameterValue": v} for k, v in stack_params.items()
                    ],
                }]}  # fmt: skip
            return {"Stacks": [{
                "Outputs": [{"OutputKey": "LambdaVpcSecurityGroupId", "OutputValue": "sg-1"}],
                "Parameters": [],
            }]}  # fmt: skip

    class _Session:
        region_name = "us-east-1"

        def __init__(self, **_: Any) -> None:
            pass

        def client(self, name: str, region_name: str | None = None) -> Any:
            return _EC2() if name == "ec2" else _CF()

    return _Session


def _py_choice(
    capsys: pytest.CaptureFixture[str],
    egress: list[dict[str, Any]] | None,
    stack_params: dict[str, str] | None,
    *args: str,
    all_exist: bool = False,
) -> tuple[str, str]:
    argv = [
        str(_PY_HELPER), "--vpc-id", "vpc-1", "--stack-name", "IDP",
        "--subnet-ids", "subnet-a", "--region", "us-east-1", "--dry-run", *args,
    ]  # fmt: skip
    with (
        contextlib.chdir(_REPO),
        mock.patch.object(sys, "argv", argv),
        mock.patch("boto3.Session", _stub_session(egress, stack_params, all_exist)),
    ):
        with pytest.raises(SystemExit):
            runpy.run_path(str(_PY_HELPER), run_name="__main__")
    out = capsys.readouterr().out
    sent = re.findall(rf"^   {PARAM}=(\S+)$", out, re.MULTILINE)
    assert len(sent) == (0 if all_exist else 1), out
    return (sent[0] if sent else ""), out


# (egress rules, endpoints stack parameters, extra args, value sent)
CASES = [
    pytest.param(EGRESS_EVERYWHERE, NEW_STACK, (), "none", id="new-stack-allow-all-group"),
    pytest.param(HTTPS_ANYWHERE, NEW_STACK, (), "none", id="new-stack-idp-created-group"),
    pytest.param(HTTP_ANYWHERE, NEW_STACK, (), "https-to-endpoints", id="new-stack-no-https-rule"),
    pytest.param(UNREADABLE, NEW_STACK, (), "none", id="new-stack-unreadable-group"),
    pytest.param(EGRESS_EVERYWHERE_IPV6, NEW_STACK, (), "https-to-endpoints", id="new-stack-ipv6-only-group"),
    pytest.param(ONLY_TO_ENDPOINTS, OLD_STACK, (), "https-to-endpoints", id="old-stack-narrowed-group"),
    pytest.param(UNREADABLE, OLD_STACK, (), "https-to-endpoints", id="old-stack-unreadable-group"),
    pytest.param(HTTPS_ANYWHERE + ONLY_TO_ENDPOINTS, OLD_STACK, (), "none", id="old-stack-idp-created-group"),
    pytest.param(EGRESS_EVERYWHERE, {PARAM: "https-to-endpoints"}, (), "<UsePreviousValue>", id="stored-value-kept"),
    pytest.param(ONLY_TO_ENDPOINTS, {PARAM: "none"}, (), "<UsePreviousValue>", id="stored-none-kept"),
    pytest.param(EGRESS_EVERYWHERE, NEW_STACK, ("--lambda-egress-rule", "https-to-endpoints"), "https-to-endpoints", id="flag-wins-new"),
    pytest.param(ONLY_TO_ENDPOINTS, OLD_STACK, ("--lambda-egress-rule", "none"), "none", id="flag-wins-old"),
]  # fmt: skip


@pytest.mark.parametrize(("egress", "stack_params", "args", "expected"), CASES)
def test_deploy_helper_chooses_the_value(
    capsys, egress, stack_params, args, expected
) -> None:
    sent, _ = _py_choice(capsys, egress, stack_params, *args)
    assert sent == expected


def test_deploy_helper_warns_before_removing_an_old_stacks_only_rule(capsys) -> None:
    _, out = _py_choice(
        capsys, ONLY_TO_ENDPOINTS, OLD_STACK, "--lambda-egress-rule", "none"
    )
    assert "left with no" in out, out


def test_deploy_helper_prints_the_restore_command_for_a_kept_rule(capsys) -> None:
    _, out = _py_choice(capsys, ONLY_TO_ENDPOINTS, OLD_STACK)
    assert "aws ec2 authorize-security-group-egress --group-id sg-1" in out, out
    assert f"--parameter-overrides {PARAM}=none" in out, out


def test_deploy_helper_reports_the_rule_when_nothing_needs_deploying(capsys) -> None:
    """An old stack's operator runs the helper when every endpoint already exists."""
    _, out = _py_choice(capsys, ONLY_TO_ENDPOINTS, OLD_STACK, all_exist=True)
    assert "Nothing to deploy" in out, out
    assert f"--parameter-overrides {PARAM}=none" in out, out


# ── check-vpc-endpoints.sh, on a stub AWS CLI ────────────────────────────────

_SH_STUB = """#!/bin/sh
# Offline stand-in for the AWS CLI, for check-vpc-endpoints.sh.
case "$*" in
  *describe-stacks*StackStatus*)
    if [ -n "$STUB_STACK_STATUS" ]; then echo "$STUB_STACK_STATUS"; else exit 255; fi ;;
  *describe-stacks*LambdaSecurityGroupEgressRule*) echo "$STUB_PREVIOUS_RULE" ;;
  *describe-stacks*LambdaVpcSecurityGroupId*) echo "sg-stub" ;;
  *describe-stacks*LambdaSubnetIds*) echo "subnet-a,subnet-b" ;;
  *describe-vpc-endpoints*) if [ -n "$STUB_ALL_EXIST" ]; then echo 1; else echo 0; fi ;;
  *describe-vpcs*) echo "10.0.0.0/16" ;;
  *describe-security-groups*)
    if [ "$STUB_EGRESS" = "FAIL" ]; then exit 254; fi
    echo "$STUB_EGRESS" ;;
  *) echo "" ;;
esac
"""


def _sh_choice(
    tmp_path: Path,
    egress: list[dict[str, Any]] | None,
    stack_params: dict[str, str] | None,
    *args: str,
    all_exist: bool = False,
) -> tuple[str, str]:
    stub = tmp_path / "aws"
    stub.write_text(_SH_STUB, encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    env = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}",
        "STUB_EGRESS": "FAIL" if egress is None else json.dumps(egress),
        # The CLI prints "None" for a parameter the stack does not have.
        "STUB_PREVIOUS_RULE": (stack_params or {}).get(PARAM, "None"),
        "STUB_STACK_STATUS": "" if stack_params is None else "UPDATE_COMPLETE",
        "STUB_ALL_EXIST": "1" if all_exist else "",
    }
    result = subprocess.run(
        ["bash", str(_SH_HELPER), "--vpc-id", "vpc-1", "--stack-name", "idp",
         "--region", "r", *args],
        capture_output=True, text=True, env=env, check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    sent = re.findall(rf"^    {PARAM}=(\S+?)(?: \\)?$", result.stdout, re.MULTILINE)
    assert len(sent) <= 1, result.stdout
    # deploy keeps an existing stack's stored value for an omitted parameter.
    return (sent[0] if sent else "<UsePreviousValue>"), result.stderr


@pytest.mark.parametrize(("egress", "stack_params", "args", "expected"), CASES)
def test_check_script_chooses_the_same_value(
    tmp_path, egress, stack_params, args, expected
) -> None:
    sent, _ = _sh_choice(tmp_path, egress, stack_params, *args)
    assert sent == expected


def test_check_script_warns_before_removing_an_old_stacks_only_rule(tmp_path) -> None:
    _, err = _sh_choice(
        tmp_path, ONLY_TO_ENDPOINTS, OLD_STACK, "--lambda-egress-rule", "none"
    )
    assert "left with no outbound rule" in err, err


def test_check_script_reports_the_rule_when_nothing_needs_deploying(tmp_path) -> None:
    _, err = _sh_choice(tmp_path, ONLY_TO_ENDPOINTS, OLD_STACK, all_exist=True)
    assert "No deployment needed" in err, err
    assert f"--parameter-overrides {PARAM}=none" in err, err


# On an existing stack every endpoint usually exists already, so "nothing to deploy"
# is the ordinary run. The helpers must not present the value as applied then.
NOTHING_DEPLOYED = [
    pytest.param(HTTPS_ANYWHERE + ONLY_TO_ENDPOINTS, OLD_STACK, (), "none", id="old-stack-idp-created-group"),
    pytest.param(ONLY_TO_ENDPOINTS, OLD_STACK, ("--lambda-egress-rule", "none"), "none", id="flag-none"),
]  # fmt: skip


@pytest.mark.parametrize(("egress", "stack_params", "args", "value"), NOTHING_DEPLOYED)
def test_deploy_helper_says_a_value_is_not_applied_when_nothing_deploys(
    capsys, egress, stack_params, args, value
) -> None:
    _, out = _py_choice(capsys, egress, stack_params, *args, all_exist=True)
    assert "NOT applied" in out, out
    assert f"--parameter-overrides {PARAM}={value}" in out, out


@pytest.mark.parametrize(("egress", "stack_params", "args", "value"), NOTHING_DEPLOYED)
def test_check_script_says_a_value_is_not_applied_when_nothing_deploys(
    tmp_path, egress, stack_params, args, value
) -> None:
    _, err = _sh_choice(tmp_path, egress, stack_params, *args, all_exist=True)
    assert "NOT applied" in err, err
    assert f"--parameter-overrides {PARAM}={value}" in err, err


def test_deploy_helper_prints_no_noop_command_for_a_kept_rule(capsys) -> None:
    """Keeping an old stack's rule is an update CloudFormation reports as no change."""
    _, out = _py_choice(capsys, ONLY_TO_ENDPOINTS, OLD_STACK, all_exist=True)
    assert "Nothing needs applying" in out, out
    assert (
        f"{PARAM}=https-to-endpoints" not in out.split("Nothing needs applying")[1]
    ), out


def test_check_script_prints_no_noop_command_for_a_kept_rule(tmp_path) -> None:
    _, err = _sh_choice(tmp_path, ONLY_TO_ENDPOINTS, OLD_STACK, all_exist=True)
    assert "Nothing needs applying" in err, err
    assert f"--parameter-overrides {PARAM}=https-to-endpoints" not in err, err


def test_deploy_helper_warns_when_asked_to_narrow_an_open_group(capsys) -> None:
    _, out = _py_choice(
        capsys,
        EGRESS_EVERYWHERE,
        NEW_STACK,
        "--lambda-egress-rule",
        "https-to-endpoints",
    )
    assert "already allows outbound HTTPS" in out, out


def test_check_script_warns_when_asked_to_narrow_an_open_group(tmp_path) -> None:
    _, err = _sh_choice(
        tmp_path,
        EGRESS_EVERYWHERE,
        NEW_STACK,
        "--lambda-egress-rule",
        "https-to-endpoints",
    )
    assert "already allows outbound HTTPS" in err, err


def test_deploy_helper_gives_no_restore_advice_for_a_deliberate_choice(capsys) -> None:
    """A stack that stores https-to-endpoints was given that value on purpose."""
    _, out = _py_choice(capsys, ONLY_TO_ENDPOINTS, {PARAM: "https-to-endpoints"})
    assert "authorize-security-group-egress" not in out, out


def test_check_script_gives_no_restore_advice_for_a_deliberate_choice(tmp_path) -> None:
    _, err = _sh_choice(tmp_path, ONLY_TO_ENDPOINTS, {PARAM: "https-to-endpoints"})
    assert (
        "authorize-security-group-egress" not in err.split("Checking Lambda SG")[0]
    ), err


def test_check_script_restore_commands_carry_the_profile(tmp_path) -> None:
    _, err = _sh_choice(tmp_path, ONLY_TO_ENDPOINTS, OLD_STACK, "--profile", "p1")
    restore = [
        line for line in err.splitlines() if "authorize-security-group-egress" in line
    ]
    assert restore and all("--profile p1" in line for line in restore[:1]), err


def test_check_script_refuses_an_unknown_value(tmp_path) -> None:
    stub = tmp_path / "aws"
    stub.write_text(_SH_STUB, encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    result = subprocess.run(
        ["bash", str(_SH_HELPER), "--vpc-id", "vpc-1", "--stack-name", "idp",
         "--lambda-egress-rule", "all"],
        capture_output=True, text=True, check=False,
        env={"PATH": f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}"},
    )  # fmt: skip
    assert result.returncode != 0
    assert "must be none or https-to-endpoints" in result.stderr
