# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The DMN engine is one always-created stack, and its callers can reach it.

Review routing tables that name the ``kie`` engine are evaluated by the engine
Lambda whether workflows are on or off, so the engine lives in its own nested
stack (``nested/dmn-engine``) that the main template always creates, and the
workflows stack receives its ARN instead of building a second engine.

The pattern stack's ARN is built from the engine function's fixed name rather
than read from the engine stack's output, so the pattern stack does not wait for
the engine's SnapStart version. That string and the engine's ``FunctionName`` and
alias name are two spellings of one fact, which this module holds together.
"""

from __future__ import annotations

import json
import re
from typing import Any

import gate_premises
import pytest

pytestmark = pytest.mark.unit

PARENT = "template.yaml"
ENGINE = "nested/dmn-engine/template.yaml"
WORKFLOWS = "nested/workflows/template.yaml"
PATTERN = "patterns/unified/template.yaml"
API = "nested/api-resolvers/template.yaml"
ENGINE_ENV = "IDP_DMN_ENGINE_FUNCTION"


def _resources(template: str) -> dict[str, Any]:
    return gate_premises.load_template(template).get("Resources") or {}


def _stack_parameters(logical_id: str) -> dict[str, Any]:
    return _resources(PARENT)[logical_id]["Properties"]["Parameters"]


def _invoke_statements(function: dict[str, Any]) -> list[Any]:
    """Every ``lambda:InvokeFunction`` statement of a SAM function's policies, with
    the ``Fn::If`` that holds it, if any, kept as written."""
    found = []
    for policy in function["Properties"].get("Policies") or []:
        text = json.dumps(policy)
        if "lambda:InvokeFunction" in text:
            found.append(policy)
    return found


def test_the_engine_stack_is_always_created():
    assert "Condition" not in _resources(PARENT)["DMNENGINESTACK"]
    assert gate_premises.nested_stack_sources()["DMNENGINESTACK"] == ENGINE
    assert "nested/dmn-engine" in gate_premises.built_components()

    output = gate_premises.load_template(PARENT)["Outputs"]["DmnEngineFunctionArn"]
    assert "Condition" not in output
    assert output["Value"] == {
        "Fn::GetAtt": "DMNENGINESTACK.Outputs.DmnEngineFunctionArn"
    }


def test_there_is_one_engine_and_the_workflows_stack_is_given_it():
    java = [
        (template, logical_id)
        for template in (PARENT, ENGINE, WORKFLOWS, PATTERN, API)
        for logical_id, body in _resources(template).items()
        if isinstance(body, dict)
        and ((body.get("Metadata") or {}).get("IdpImage") or {}).get("recipe") == "java"
    ]
    assert java == [(ENGINE, "DmnEngineFunction")]
    assert _stack_parameters("WORKFLOWSSTACK")["DmnEngineFunctionArn"] == {
        "Fn::GetAtt": "DMNENGINESTACK.Outputs.DmnEngineFunctionArn"
    }


def test_the_pattern_stack_s_arn_names_the_engine_s_live_alias():
    engine = _resources(ENGINE)
    function_name = engine["DmnEngineFunction"]["Properties"]["FunctionName"]
    alias = engine["DmnEngineFunctionAlias"]["Properties"]["Name"]
    # The engine stack names its function after the main stack's StackName
    # parameter; the main template passes it AWS::StackName.
    assert function_name == {"Fn::Sub": "${StackName}-dmn-engine"}
    assert _stack_parameters("DMNENGINESTACK")["StackName"] == {
        "Fn::Ref": "AWS::StackName"
    }
    expected = (
        "arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:function:"
        "${AWS::StackName}-dmn-engine:" + alias
    )
    assert _stack_parameters("PATTERNSTACK")["DmnEngineFunctionArn"] == {
        "Fn::Sub": expected
    }
    assert _stack_parameters("APIRESOLVERSTACK")["DmnEngineFunctionArn"] == {
        "Fn::GetAtt": "DMNENGINESTACK.Outputs.DmnEngineFunctionArn"
    }


def test_the_routing_function_names_and_may_invoke_the_engine_and_nothing_else():
    """The routing step's grant is the engine's alias, behind the condition that
    the pattern stack was given one (headless gives it none)."""
    from idp_common.decision_tables.kie import ENGINE_FUNCTION_ENV

    assert ENGINE_FUNCTION_ENV == ENGINE_ENV
    routing = _resources(PATTERN)["RoutingFunction"]
    env = routing["Properties"]["Environment"]["Variables"]
    assert env[ENGINE_ENV] == {"Fn::Ref": "DmnEngineFunctionArn"}
    assert _invoke_statements(routing) == [
        {
            "Fn::If": [
                "HasDmnEngine",
                {
                    "Statement": [
                        {
                            "Effect": "Allow",
                            "Action": "lambda:InvokeFunction",
                            "Resource": {"Fn::Ref": "DmnEngineFunctionArn"},
                        }
                    ]
                },
                {"Fn::Ref": "AWS::NoValue"},
            ]
        }
    ]


def test_test_routing_table_evaluates_with_the_same_engine_as_the_run():
    resolver = _resources(API)["ReviewQueuesResolverFunction"]
    env = resolver["Properties"]["Environment"]["Variables"]
    assert env[ENGINE_ENV] == {"Fn::Ref": "DmnEngineFunctionArn"}
    statements = [
        statement
        for policy in resolver["Properties"]["Policies"]
        for statement in policy.get("Statement", [])
        if statement.get("Action") == "lambda:InvokeFunction"
    ]
    assert {"Fn::Ref": "DmnEngineFunctionArn"} in [s["Resource"] for s in statements]


#: What the version's description names, and where the function uses each.
VERSION_SETTINGS = {
    "EnableXRayTracing": {
        "Fn::If": ["EnableXRayTracingCondition", "Active", "PassThrough"]
    },
    "LogLevel": {"Fn::Ref": "LogLevel"},
    "LambdaSecurityGroupId": {"Fn::Ref": "LambdaSecurityGroupId"},
}


def test_the_version_follows_every_setting_it_keeps_and_no_other():
    """The ``live`` alias invokes a published version, which keeps the image, the
    tracing mode, the environment and the network it was published with, so its
    description names each and a change of one replaces it.

    Each must also be a setting of the function: Lambda refuses to publish a version
    of an unchanged function (AlreadyExists), which fails the stack's update.
    """
    resources = _resources(ENGINE)
    description = resources["DmnEngineFunctionVersion"]["Properties"]["Description"]
    text = description["Fn::Sub"]
    assert set(re.findall(r"\$\{(\w+)\}", text)) == set(VERSION_SETTINGS)

    function = resources["DmnEngineFunction"]["Properties"]
    (digest,) = re.findall(r"<IMAGE_DIGEST:[^>]+>", text)
    assert digest in function["Code"]["ImageUri"]["Fn::Sub"]
    assert function["TracingConfig"]["Mode"] == VERSION_SETTINGS["EnableXRayTracing"]
    assert (
        function["Environment"]["Variables"]["LOG_LEVEL"]
        == VERSION_SETTINGS["LogLevel"]
    )
    condition, in_vpc, _ = function["VpcConfig"]["Fn::If"]
    assert condition == "DeployInVPC"
    assert in_vpc["SecurityGroupIds"] == [VERSION_SETTINGS["LambdaSecurityGroupId"]]
    # A digest is "sha256:" and 64 hex digits; Lambda's limit is 256 characters.
    longest = text.replace(digest, "sha256:" + "0" * 64)
    longest = longest.replace("${LogLevel}", "CRITICAL")
    longest = longest.replace("${EnableXRayTracing}", "false")
    longest = longest.replace("${LambdaSecurityGroupId}", "sg-" + "0" * 17)
    assert len(longest) <= 256


def test_the_engine_reuses_no_name_the_workflows_stack_s_engine_holds():
    """Releases before this stack existed ran the engine in the workflows stack, whose
    engine CloudFormation deletes only at the end of the update that creates this one.
    A name shared by the two fails that update with AlreadyExists.

    That engine's function had a generated name and its log group was
    ``/<main stack>/lambda/DmnEngineFunction``, so the function's fixed name is free
    and the log group is named after the engine stack itself.
    """
    resources = _resources(ENGINE)
    group = resources["DmnEngineFunctionLogGroup"]["Properties"]["LogGroupName"]
    assert group == {"Fn::Sub": "/${AWS::StackName}/lambda/DmnEngineFunction"}
    named = {
        logical_id
        for logical_id, body in resources.items()
        for key in ("FunctionName", "LogGroupName", "RoleName", "AlarmName")
        if key in body["Properties"] and body["Type"] != "AWS::Lambda::Version"
    }
    # The alias's FunctionName is the function it points at.
    assert named == {
        "DmnEngineFunction",
        "DmnEngineFunctionAlias",
        "DmnEngineFunctionLogGroup",
    }


def test_the_engine_s_image_is_copied_before_its_stack():
    """The bootstrap copies only the images of the templates it lists."""
    resources = _resources(PARENT)
    assert ENGINE in resources["ImageBootstrap"]["Properties"]["Stacks"]
    assert "ImageBootstrap" in resources["DMNENGINESTACK"]["DependsOn"]
