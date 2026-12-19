# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""action and agent steps: the handler's wiring, the template's grants for them, and
the live request-for-information check's definition."""

import importlib.util
import sys
from pathlib import Path

import boto3
import pytest
import yaml
from moto import mock_aws

from .test_handler import _Loader, _table

HANDLER = Path(__file__).resolve().parents[1] / "index.py"
TEMPLATE = Path(__file__).resolve().parents[3] / "template.yaml"
SCRIPT = Path(__file__).resolve().parents[3] / "scripts/e2e_rfi.py"
PREFIX = "arn:aws:states:us-east-1:111122223333:stateMachine:idp-wf-"


def _load(monkeypatch, model_id):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    for name, value in {
        "CASES_TABLE": "cases",
        "WORKFLOWS_TABLE": "workflows",
        "POLICIES_TABLE": "policies",
        "DMN_ENGINE_FUNCTION": "engine",
        "STATE_MACHINE_ARN_PREFIX": PREFIX,
        "WORKFLOWS_AGENT_MODEL_ID": model_id,
    }.items():
        monkeypatch.setenv(name, value)
    resource = boto3.resource("dynamodb")
    _table(resource, "cases", gsi=True)
    _table(resource, "workflows")
    _table(resource, "policies")
    spec = importlib.util.spec_from_file_location("workflow_steps_index_m2b", HANDLER)
    module = importlib.util.module_from_spec(spec)
    sys.modules["workflow_steps_index_m2b"] = module
    spec.loader.exec_module(module)
    return module


def test_the_handler_wires_actions_and_the_agent_model(monkeypatch):
    with mock_aws():
        module = _load(monkeypatch, "us.anthropic.claude-sonnet-5")
        runner = module._RUNNER
        assert runner.actions is not None
        assert runner.agents.model_id == "us.anthropic.claude-sonnet-5"
        assert runner.agents.client.metrics_enabled is False


def test_agent_steps_read_the_active_profile_from_the_configuration_table(
    monkeypatch,
):
    # A hook-only active profile refuses every agent step (#2611); the table is
    # the one this function is given, named CONFIGURATION_TABLE here.
    monkeypatch.setenv("CONFIGURATION_TABLE", "idp-config")
    with mock_aws():
        module = _load(monkeypatch, "us.anthropic.claude-sonnet-5")
        assert module._RUNNER.agents.config_table_name == "idp-config"


def test_without_a_model_agent_steps_refer(monkeypatch):
    with mock_aws():
        module = _load(monkeypatch, "")
        assert module._RUNNER.agents is None


@pytest.fixture(scope="module")
def template():
    return yaml.load(TEMPLATE.read_text(), Loader=_Loader)  # noqa: S506 - SafeLoader subclass


def _statement(template, sid):
    policy = template["Resources"]["WorkflowStepsActionsPolicy"]["Properties"]
    assert policy["Roles"] == [{"Ref": "WorkflowStepsFunctionRole"}]
    (found,) = [s for s in policy["PolicyDocument"]["Statement"] if s.get("Sid") == sid]
    return found


def test_sends_reach_only_tagged_queues_in_this_account_and_region(template):
    send = _statement(template, "SendToTaggedQueues")
    assert send["Action"] == "sqs:SendMessage"
    assert send["Resource"] == {
        "Sub": "arn:${AWS::Partition}:sqs:${AWS::Region}:${AWS::AccountId}:*"
    }
    assert send["Condition"] == {
        "StringEquals": {"aws:ResourceTag/idp:workflow-target": "true"}
    }
    keys = _statement(template, "QueueKeysThroughSqs")
    assert keys["Condition"] == {
        "StringEquals": {
            "kms:ViaService": {"Sub": "sqs.${AWS::Region}.${AWS::URLSuffix}"}
        }
    }


def test_the_model_grant_is_the_one_profile_and_models_through_it(template):
    profile = {
        "Sub": "arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:"
        "inference-profile/${WorkflowsAgentModelId}"
    }
    direct = _statement(template, "InvokeTheAgentProfile")
    assert (direct["Action"], direct["Resource"]) == ("bedrock:InvokeModel", profile)
    models = _statement(template, "InvokeModelsThroughTheProfile")
    assert models["Condition"] == {
        "StringEquals": {"bedrock:InferenceProfileArn": profile}
    }
    every = [
        s
        for s in template["Resources"]["WorkflowStepsActionsPolicy"]["Properties"][
            "PolicyDocument"
        ]["Statement"]
    ]
    assert not any(str(s.get("Action")).startswith("events:") for s in every)
    (guardrail,) = [s for s in every if "If" in s]
    condition, statement, otherwise = guardrail["If"]
    assert condition == "HasGuardrailConfig" and otherwise == {"Ref": "AWS::NoValue"}
    assert statement["Action"] == "bedrock:ApplyGuardrail"


def test_the_model_parameter_reaches_both_functions(template):
    parameter = template["Parameters"]["WorkflowsAgentModelId"]
    assert parameter["Default"] == "us.anthropic.claude-sonnet-5"
    for name in ("WorkflowStepsFunction", "WorkflowsApiFunction"):
        variables = template["Resources"][name]["Properties"]["Environment"][
            "Variables"
        ]
        assert variables["WORKFLOWS_AGENT_MODEL_ID"] == {"Ref": "WorkflowsAgentModelId"}


def test_the_default_model_is_the_solutions_default_extraction_model(template):
    import idp_common.config.system_defaults as defaults

    extraction = yaml.safe_load(
        (Path(defaults.__file__).parent / "base-extraction.yaml").read_text()
    )
    assert (
        template["Parameters"]["WorkflowsAgentModelId"]["Default"]
        == extraction["extraction"]["model"]
    )


def test_the_live_rfi_definition_validates_and_compiles():
    from idp_common.workflows.compiler import compile, structural_problems
    from idp_common.workflows.models import parse_definition, unshipped_steps

    spec = importlib.util.spec_from_file_location("workflows_e2e_rfi", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    parsed = parse_definition(
        module.definition(
            "e2e-rfi", "arn:aws:sqs:us-east-1:111122223333:idp-wf-e2e-rfi-0a1b2c3d"
        )
    )
    assert unshipped_steps(parsed) == {}
    asl = compile(
        parsed, step_function_arn="arn", state_machine_name="idp-wf-e2e-rfi-r1"
    )
    assert structural_problems(asl) == []
