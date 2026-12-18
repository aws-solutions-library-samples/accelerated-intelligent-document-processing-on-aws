# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The feature platform's three host functions have fixed names, and their exports
are built from those names.

Extension stacks are deployed independently of the host and import
``<MainStackName>-RegisterFeatureFunctionArn`` and its two siblings to invoke the
host's registration functions. CloudFormation refuses to change an export's value
while any stack imports it, so the value has to be a constant of something that
never changes: the function's name. With ``!GetAtt <Function>.Arn`` the value moved
whenever the function was replaced; built from a fixed ``FunctionName`` it cannot
move without a new name, which is a new function and a deliberate new contract.
"""

from __future__ import annotations

import gate_premises
import pytest

pytestmark = pytest.mark.unit

HOST = "feature-platform/main-stack-extensions/template.yaml"
ARN_PREFIX = "arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:function:"

# logical id -> (fixed name, export output, condition the function carries)
FUNCTIONS = {
    "RegisterFeatureFunction": (
        "${MainStackName}-fp-register-feature",
        "RegisterFeatureFunctionArn",
        None,
    ),
    "RegisterFeatureHooksFunction": (
        "${MainStackName}-fp-register-feature-hooks",
        "RegisterFeatureHooksFunctionArn",
        "HasConfigurationTable",
    ),
    "ApplyFeatureConfigPresetFunction": (
        "${MainStackName}-fp-apply-feature-config-preset",
        "ApplyFeatureConfigPresetFunctionArn",
        "HasConfigurationTable",
    ),
}


@pytest.fixture(scope="module")
def template() -> dict:
    return gate_premises.load_template(HOST)


@pytest.mark.parametrize("logical_id", sorted(FUNCTIONS))
def test_the_function_has_its_fixed_name(template, logical_id) -> None:
    name, _, condition = FUNCTIONS[logical_id]
    resource = template["Resources"][logical_id]
    assert resource["Properties"].get("FunctionName") == {"Fn::Sub": name}
    assert resource.get("Condition") == condition


@pytest.mark.parametrize("logical_id", sorted(FUNCTIONS))
def test_the_export_is_the_arn_built_from_that_name(template, logical_id) -> None:
    name, output_id, condition = FUNCTIONS[logical_id]
    output = template["Outputs"][output_id]
    assert output["Value"] == {"Fn::Sub": ARN_PREFIX + name}, (
        f"{output_id} must be built from {logical_id}'s fixed name, not read with "
        f"!GetAtt: an importing extension stack pins the value"
    )
    # Consistent with the resource, so the ARN names the function this template
    # actually declares.
    resource_name = template["Resources"][logical_id]["Properties"]["FunctionName"]
    assert output["Value"]["Fn::Sub"] == ARN_PREFIX + resource_name["Fn::Sub"]
    assert output["Export"]["Name"] == {"Fn::Sub": "${MainStackName}-" + output_id}
    assert output.get("Condition") == condition


def test_the_longest_name_fits_lambdas_limit() -> None:
    """``MainStackName`` is the root stack's name, which its preflight caps."""
    root = gate_premises.load_template("template.yaml")["Resources"]
    cap = root["ImageBootstrapPreflight"]["Properties"]["StackNameMaxLength"]
    passed = root["FeaturePlatformStack"]["Properties"]["Parameters"]["MainStackName"]
    assert passed == {"Fn::Ref": "AWS::StackName"}
    for name, _, _ in FUNCTIONS.values():
        suffix = name.removeprefix("${MainStackName}")
        assert cap + len(suffix) <= 64, name


@pytest.mark.parametrize(
    "logical_id", ["RegisterFeatureHooksFunction", "ApplyFeatureConfigPresetFunction"]
)
def test_the_guarded_functions_can_read_the_installed_features_row(
    template, logical_id
) -> None:
    """Their removal operations read InstalledFeatures for the version guard."""
    props = template["Resources"][logical_id]["Properties"]
    variables = props["Environment"]["Variables"]
    assert variables.get("INSTALLED_FEATURES_TABLE") == {
        "Fn::Ref": "InstalledFeaturesTable"
    }
    assert props["Role"] == {"Fn::GetAtt": "FeaturePlatformLambdaRole.Arn"}
    role = template["Resources"]["FeaturePlatformLambdaRole"]["Properties"]
    grants = [
        statement
        for policy in role["Policies"]
        if isinstance(policy, dict) and "PolicyDocument" in policy
        for statement in policy["PolicyDocument"]["Statement"]
        if statement.get("Resource") == {"Fn::GetAtt": "InstalledFeaturesTable.Arn"}
    ]
    assert any("dynamodb:GetItem" in statement["Action"] for statement in grants)
