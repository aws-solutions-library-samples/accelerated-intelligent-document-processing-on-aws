# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The template wiring behind MCP service credentials.

Two properties here are invisible to the unit suites, which exercise the handler
and library in isolation: that the registry-removal cleanup exists at all and is
ordered before the interceptor is detached, and that the manager's gateway grant
does not name the gateway's ARN, which the gateway custom resource reports as
``N/A`` where AgentCore is unavailable.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate_premises import load_template  # noqa: E402

pytestmark = pytest.mark.unit

RESOURCES = load_template("template.yaml")["Resources"]


def test_the_cleanup_is_the_managers_and_shares_its_condition():
    cleanup = RESOURCES["McpCredentialsCleanupG2"]
    manager = RESOURCES["McpCredentialManagerFunction"]
    assert cleanup["Type"] == "Custom::McpCredentialsCleanup"
    assert cleanup["Properties"]["ServiceToken"] == {
        "Fn::GetAtt": "McpCredentialManagerFunction.Arn"
    }
    assert cleanup["Condition"] == manager["Condition"]
    assert RESOURCES["McpCredentialsTable"]["Condition"] == manager["Condition"]


def test_the_cleanup_runs_before_the_interceptor_is_detached():
    depends = RESOURCES["McpCredentialsCleanupG2"].get("DependsOn")
    depends = [depends] if isinstance(depends, str) else list(depends or [])
    assert "McpGatewayInterceptorAttachmentG2" in depends


def _statements(function):
    for policy in RESOURCES[function]["Properties"].get("Policies") or []:
        if isinstance(policy, dict):
            yield from policy.get("Statement") or []


def test_the_managers_gateway_grant_does_not_name_the_gateway_arn():
    grants = [
        st
        for st in _statements("McpCredentialManagerFunction")
        if "bedrock-agentcore:UpdateGateway" in (st.get("Action") or [])
    ]
    assert grants, "the manager has no UpdateGateway grant"
    for st in grants:
        assert "AgentCoreGatewayG2.GatewayArn" not in str(st["Resource"])
        assert ":gateway/*" in str(st["Resource"])


def test_the_interceptor_is_updated_only_after_the_connector_row_exists():
    depends = RESOURCES["McpIdentityInterceptorFunction"].get("DependsOn")
    depends = [depends] if isinstance(depends, str) else list(depends or [])
    assert "McpDefaultCredentialG2" in depends
    default = RESOURCES["McpDefaultCredentialG2"]["Properties"]
    assert default["ClientId"] == {"Fn::Ref": "MCPConnectorClient"}


def _reaches_client_secret(value):
    if isinstance(value, dict):
        att = value.get("Fn::GetAtt")
        if isinstance(att, str) and att.endswith(".ClientSecret"):
            return True
        if isinstance(att, list) and att[-1:] == ["ClientSecret"]:
            return True
        return any(_reaches_client_secret(v) for v in value.values())
    if isinstance(value, list):
        return any(_reaches_client_secret(v) for v in value)
    return isinstance(value, str) and ".ClientSecret}" in value


def test_no_output_prints_a_client_secret():
    outputs = load_template("template.yaml").get("Outputs") or {}
    printing = [k for k, v in outputs.items() if _reaches_client_secret(v.get("Value"))]
    assert printing == []


def test_the_default_credential_is_told_the_isolation_mode():
    props = RESOURCES["McpDefaultCredentialG2"]["Properties"]
    assert props["TenantIsolationMode"] == {"Fn::Ref": "TenantIsolationMode"}
    assert props["TenantGrantSource"] == {"Fn::Ref": "TenantGrantSource"}


def test_mcp_is_off_unless_a_stack_turns_it_on():
    params = load_template("template.yaml")["Parameters"]
    assert params["EnableMCP"]["Default"] == "false"


def test_the_manager_may_invoke_itself_and_nothing_else():
    """An API request finishes slow gateway work by invoking the manager
    asynchronously, so it needs InvokeFunction on its own ARN: built from the
    fixed FunctionName (its own GetAtt would be circular), and never a wildcard."""
    manager = RESOURCES["McpCredentialManagerFunction"]["Properties"]
    assert manager["FunctionName"] == {
        "Fn::Sub": "${AWS::StackName}-mcp-credential-manager-img"
    }
    grants = [
        st
        for st in _statements("McpCredentialManagerFunction")
        if "lambda:InvokeFunction" in str(st.get("Action"))
    ]
    assert [g["Resource"] for g in grants] == [
        {
            "Fn::Sub": "arn:${AWS::Partition}:lambda:${AWS::Region}:"
            "${AWS::AccountId}:function:${AWS::StackName}-mcp-credential-manager-img"
        }
    ]
    assert all(g["Effect"] == "Allow" for g in grants)
