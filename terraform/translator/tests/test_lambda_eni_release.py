"""A destroy keeps a VPC-attached function's execution role until Lambda has had
time to release the function's network interfaces (issue 3044).

Lambda deletes a function's Hyperplane network interface asynchronously, after
the function is gone, with the permissions of the function's execution role.
Terraform destroys a function before its role and nothing more, so the role went
seconds after the function and the interface was orphaned. Every VPC-attached
function of a root module now depends on one ``time_sleep``, which depends on the
roles and on the grants that let Lambda delete the interface; a destroy deletes
the functions, sleeps once, and then deletes the roles.
"""

from __future__ import annotations

import re

import pytest
from idp_tf.awscc_schema import AwsccSchema
from idp_tf.translate import (
    ENI_RELEASE_DURATION,
    TranslationError,
    Translator,
    grants_eni_delete,
)

SLEEP = 'resource "time_sleep" "lambda_eni_release"'

ENI_STATEMENT = {
    "Effect": "Allow",
    "Action": ["ec2:CreateNetworkInterface", "ec2:DeleteNetworkInterface"],
    "Resource": "*",
}


@pytest.fixture(scope="module")
def schema() -> AwsccSchema:
    from idp_tf.cli import VENDORED_SCHEMA

    return AwsccSchema(VENDORED_SCHEMA)


def _block(text: str, header: str) -> str:
    start = text.index(header + " {\n")
    return text[start : text.index("\n}\n", start) + 3]


def _depends_on(block: str) -> list[str]:
    m = re.search(r"depends_on = \[(.*?)\]", block, re.S)
    return re.findall(r"[a-z][a-z0-9_.]*", m.group(1)) if m else []


def _role(policies: list | None = None, managed: list | None = None) -> dict:
    props: dict = {"AssumeRolePolicyDocument": {"Version": "2012-10-17"}}
    if policies is not None:
        props["Policies"] = policies
    if managed is not None:
        props["ManagedPolicyArns"] = managed
    return {"Type": "AWS::IAM::Role", "Properties": props}


def _function(role: str, vpc: object | None) -> dict:
    props: dict = {
        "Role": {"Fn::GetAtt": [role, "Arn"]},
        "Code": {"S3Bucket": "b", "S3Key": "k"},
    }
    if vpc is not None:
        props["VpcConfig"] = vpc
    return {"Type": "AWS::Lambda::Function", "Properties": props}


VPC = {"SubnetIds": ["subnet-1"], "SecurityGroupIds": ["sg-1"]}
VPC_IF = {"Fn::If": ["InVpc", VPC, {"Ref": "AWS::NoValue"}]}


def _template(vpc: object = VPC_IF) -> dict:
    return {
        "Conditions": {"InVpc": {"Fn::Equals": ["a", "a"]}},
        "Resources": {
            "VpcRole": _role(
                policies=[
                    {
                        "PolicyName": "vpc",
                        "PolicyDocument": {"Statement": [ENI_STATEMENT]},
                    },
                    {
                        "PolicyName": "other",
                        "PolicyDocument": {
                            "Statement": [
                                {
                                    "Effect": "Allow",
                                    "Action": "lambda:InvokeFunction",
                                    "Resource": {"Fn::GetAtt": ["Plain", "Arn"]},
                                }
                            ]
                        },
                    },
                ],
                managed=["arn:aws:iam::aws:policy/AWSLambdaVPCAccessExecutionRole"],
            ),
            "InVpcFn": _function("VpcRole", vpc),
            "PlainRole": _role(managed=["arn:aws:iam::aws:policy/x"]),
            "Plain": _function("PlainRole", None),
        },
    }


def test_a_vpc_function_waits_and_the_wait_holds_its_role_and_grants(schema):
    out = Translator(_template(), schema).render()["main.tf"]
    sleep = _block(out, SLEEP)
    holds = _depends_on(sleep)
    assert holds == [
        "aws_iam_role.vpc_role",
        "aws_iam_role_policy_attachment.vpc_role",
        "aws_iam_role_policy.vpc_role_vpc",
    ]
    # Only the grant that lets Lambda delete the interface: the other policy
    # waits for a function, and holding it would be a cycle.
    assert "aws_iam_role_policy.vpc_role_other" not in holds
    # It sleeps only when a function is in the VPC, and is updated in place,
    # not created or destroyed, when that changes.
    assert (
        f'destroy_duration = (local.c_in_vpc) ? "{ENI_RELEASE_DURATION}" : "0s"'
        in sleep
    )
    assert "count" not in sleep
    fn = _block(out, 'resource "aws_lambda_function" "in_vpc_fn"')
    assert "time_sleep.lambda_eni_release" in _depends_on(fn)
    plain = _block(out, 'resource "aws_lambda_function" "plain"')
    assert "time_sleep.lambda_eni_release" not in _depends_on(plain)
    assert "aws_iam_role.plain_role" not in holds


def test_the_wait_is_at_least_lambdas_documented_release_time():
    m = re.fullmatch(r"(\d+)m", ENI_RELEASE_DURATION)
    # Lambda started deleting a live tree's interfaces 19 minutes after its
    # last function: the documented bound, plus a margin.
    assert m and int(m.group(1)) >= 25


def test_an_unconditional_vpc_config_always_sleeps(schema):
    out = Translator(_template(vpc=VPC), schema).render()["main.tf"]
    assert f'destroy_duration = "{ENI_RELEASE_DURATION}"' in _block(out, SLEEP)


def test_a_conditional_functions_guard_joins_its_condition(schema):
    t = _template()
    t["Conditions"]["Make"] = {"Fn::Equals": ["a", "b"]}
    t["Resources"]["InVpcFn"]["Condition"] = "Make"
    t["Resources"]["VpcRole"]["Condition"] = "Make"
    out = Translator(t, schema).render()["main.tf"]
    assert '(local.c_make && (local.c_in_vpc)) ? "' in _block(out, SLEEP)


def test_no_vpc_function_no_wait(schema):
    t = _template()
    del t["Resources"]["InVpcFn"]["Properties"]["VpcConfig"]
    tr = Translator(t, schema)
    out = tr.render()["main.tf"]
    assert SLEEP not in out
    assert "lambda_eni_release" not in out
    assert tr.eni_release() is None


def test_a_standalone_policy_granting_the_delete_is_held(schema):
    t = _template()
    t["Resources"]["Extra"] = {
        "Type": "AWS::IAM::Policy",
        "Properties": {
            "PolicyName": "extra",
            "Roles": [{"Ref": "VpcRole"}],
            "PolicyDocument": {"Statement": [{**ENI_STATEMENT, "Action": "ec2:*"}]},
        },
    }
    t["Resources"]["Unrelated"] = {
        "Type": "AWS::IAM::Policy",
        "Properties": {
            "PolicyName": "unrelated",
            "Roles": [{"Ref": "VpcRole"}],
            "PolicyDocument": {
                "Statement": [{"Effect": "Allow", "Action": "s3:*", "Resource": "*"}]
            },
        },
    }
    holds = _depends_on(_block(Translator(t, schema).render()["main.tf"], SLEEP))
    assert "aws_iam_role_policy.extra_roles_0" in holds
    assert "aws_iam_role_policy.unrelated_roles_0" not in holds


def test_a_grant_that_waits_for_a_custom_resource_is_refused(schema):
    """The wait depends on the grant and every VPC function on the wait; a grant
    that waits for a custom resource (whose handler is a function) or a function
    would make that a cycle, which Terraform would only report at plan."""
    t = _template()
    t["Resources"]["Check"] = {
        "Type": "Custom::Check",
        "Properties": {"ServiceToken": {"Fn::GetAtt": ["Plain", "Arn"]}},
    }
    statement = {**ENI_STATEMENT, "Resource": {"Fn::GetAtt": ["Check", "Arn"]}}
    t["Resources"]["VpcRole"]["Properties"]["Policies"][0]["PolicyDocument"] = {
        "Statement": [statement]
    }
    with pytest.raises(TranslationError, match="VpcRole.Policies.*Check.*cycle"):
        Translator(t, schema).render()


def test_a_role_that_waits_for_a_vpc_function_is_refused(schema):
    t = _template()
    t["Resources"]["VpcRole"]["DependsOn"] = "InVpcFn"
    with pytest.raises(TranslationError, match="VpcRole.*InVpcFn.*cycle"):
        Translator(t, schema).render()


def test_a_role_outside_the_module_is_reported(schema):
    t = _template()
    t["Resources"]["InVpcFn"]["Properties"]["Role"] = "arn:aws:iam::1:role/x"
    tr = Translator(t, schema)
    tr.render()
    assert any(
        "InVpcFn: its execution role is not a role of this module" in w
        for w in tr.report.warnings
    )


@pytest.mark.parametrize(
    ("action", "effect", "expected"),
    [
        ("ec2:DeleteNetworkInterface", "Allow", True),
        ("EC2:deletenetworkinterface", "Allow", True),
        ("ec2:Delete*", "Allow", True),
        ("ec2:*", "Allow", True),
        ("*", "Allow", True),
        ("ec2:CreateNetworkInterface", "Allow", False),
        ("ec2:DeleteNetworkInterface", "Deny", False),
    ],
)
def test_what_counts_as_the_delete_grant(action, effect, expected):
    doc = {"Statement": [{"Effect": effect, "Action": [action], "Resource": "*"}]}
    assert grants_eni_delete(doc) is expected
    # A conditional statement counts: the grant may be under DeployInVPC.
    wrapped = {"Statement": [{"Fn::If": ["C", doc["Statement"][0], "x"]}]}
    assert grants_eni_delete(wrapped) is expected


def test_the_bridge_in_the_vpc_waits_and_is_held(schema):
    """The bridge runs every custom resource, so a destroy deletes it last: its
    role and VPC access attachment are held, and the bridge function waits."""
    from idp_tf.static_files import bridge_tf

    t = _template()
    t["Resources"]["Check"] = {
        "Type": "Custom::Check",
        "Properties": {"ServiceToken": {"Fn::GetAtt": ["InVpcFn", "Arn"]}},
    }
    tr = Translator(t, schema)
    out = tr.render()["main.tf"]
    holds = _depends_on(_block(out, SLEEP))
    assert holds[-2:] == [
        "aws_iam_role.cfn_bridge",
        "aws_iam_role_policy_attachment.cfn_bridge_vpc",
    ]
    vpc = tr.bridge_vpc_config()
    assert vpc is not None
    bridge = bridge_tf(None, vpc=vpc, eni_release="time_sleep.lambda_eni_release")
    fn = _block(bridge, 'resource "aws_lambda_function" "cfn_bridge"')
    assert "time_sleep.lambda_eni_release" in _depends_on(fn)
    # Outside the VPC the bridge neither waits nor is held.
    outside = bridge_tf(None, vpc=None, eni_release=None)
    assert "lambda_eni_release" not in outside


def test_a_nested_module_has_no_wait(schema):
    """A nested module's resources go before the parent's resources it depends
    on, so its roles cannot outlive the root's functions that share its
    interfaces, and a wait there would only delay the root's."""
    t = _template()
    t["Resources"]["Check"] = {
        "Type": "Custom::Check",
        "Properties": {"ServiceToken": {"Fn::GetAtt": ["InVpcFn", "Arn"]}},
    }
    tr = Translator(t, schema)
    tr.is_root = False
    out = tr.render()["main.tf"]
    assert "lambda_eni_release" not in out
    assert tr.eni_release() is None
    assert tr.bridge_eni_holds() == []
