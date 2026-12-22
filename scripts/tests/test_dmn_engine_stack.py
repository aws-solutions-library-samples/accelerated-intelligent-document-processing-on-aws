# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The DMN engine is one always-created stack, and its callers can reach it.

Review routing tables that name the ``kie`` engine are evaluated by the engine
Lambda whether workflows are on or off, so the engine lives in its own nested
stack (``nested/dmn-engine``) that the main template always creates, and the
workflows stack receives its ARN instead of building a second engine.

The pattern stack's ARN is built from the engine function's fixed name rather
than read from the engine stack's output, so the pattern's image build does not
wait for the engine's build. That string and the engine's ``FunctionName`` and
alias name are two spellings of one fact, which this module holds together.
"""

from __future__ import annotations

import json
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


def test_the_engine_stack_and_its_bucket_are_always_created():
    resources = _resources(PARENT)
    for name in (
        "DMNENGINESTACK",
        "EngineArtifactBucket",
        "EngineArtifactBucketPolicy",
    ):
        assert "Condition" not in resources[name], name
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
        and str((body.get("Properties") or {}).get("Runtime", "")).startswith("java")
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


def _description_branches(resource: dict[str, Any]) -> list[str]:
    description = resource["Properties"]["Description"]
    condition, when_true, when_false = description["Fn::If"]
    assert condition == "DeployInVPC"
    return [when_true["Fn::Sub"], when_false["Fn::Sub"]]


def test_a_new_version_description_always_comes_with_a_function_change():
    """Lambda refuses to publish a version of an unchanged function (AlreadyExists).

    A change to the version's description replaces the version, so the function's
    description carries the same build, tracing, architecture and VPC details.
    """
    resources = _resources(ENGINE)
    version = _description_branches(resources["DmnEngineFunctionVersion"])
    function = _description_branches(resources["DmnEngineFunction"])
    for version_text, function_text in zip(version, function):
        details = version_text.removeprefix("dmn-engine ")
        assert function_text.endswith(": " + details)
        assert len(function_text) <= 256
