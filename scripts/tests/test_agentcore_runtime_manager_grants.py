# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The data generator's AgentCore runtime manager is granted what its calls need.

``feature-platform/idp-data-generator/agentcore_runtime_lambda/index.py`` drives
the ``bedrock-agentcore-control`` API, and ``AgentCoreRuntimeManagerRole`` in the
extension's template must allow every IAM action those calls are authorized
against. That is more than the call's own action: the Service Authorization
Reference lists, per API operation, the dependent actions the service checks
under the caller's permissions. ``CreateAgentRuntime`` also creates the runtime's
DEFAULT endpoint, so a role holding only ``CreateAgentRuntime`` failed every fresh
install with ``AccessDenied`` on ``CreateAgentRuntimeEndpoint``, while an upgrade,
which adopts the existing runtime and calls ``UpdateAgentRuntime``, passed.

The operations are read from the handler's source, so a new call fails here until
its dependent actions are recorded in ``AUTHORIZED_ACTIONS``. The comparison is
exact for ``bedrock-agentcore`` actions, so a grant nothing needs fails too.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import botocore.session
import pytest
import yaml
from botocore import xform_name

REPO_ROOT = Path(__file__).resolve().parents[2]
EXTENSION = REPO_ROOT / "feature-platform" / "idp-data-generator"
HANDLER = EXTENSION / "agentcore_runtime_lambda" / "index.py"
TEMPLATE = EXTENSION / "template.yaml"

ACCOUNT = "111122223333"
REGION = "us-west-2"
PARTITION = "aws"
RUNTIME_ID = "idp_datagen_MyStack-a1B2c3D4e5"
RUNTIME_ARN = (
    f"arn:{PARTITION}:bedrock-agentcore:{REGION}:{ACCOUNT}:runtime/{RUNTIME_ID}"
)
WORKLOAD_DIRECTORY_ARN = f"arn:{PARTITION}:bedrock-agentcore:{REGION}:{ACCOUNT}:workload-identity-directory/default"
WORKLOAD_IDENTITY_ARN = f"{WORKLOAD_DIRECTORY_ARN}/workload-identity/{RUNTIME_ID}"

#: Per API operation, the IAM actions the Service Authorization Reference for
#: Amazon Bedrock AgentCore lists as authorized for it, each with the resource ARN
#: the request is evaluated against. ``CreateAgentRuntimeEndpoint`` during a
#: create is evaluated against the literal ``runtime/*``, because the runtime id
#: does not exist yet (that ARN is the one the live AccessDenied named).
#: Actions the reference lists only for request parameters the handler never
#: sends are in ``CONDITIONAL_ACTIONS`` instead, with the parameter that
#: triggers each.
#:
#: ``CreateWorkloadIdentity`` is not in the reference's list for
#: ``CreateAgentRuntime``. It is here because the service checks it: a role
#: holding every action the reference lists was refused on it when the handler's
#: create was run live, once naming the workload identity's ARN and, with that
#: granted, once naming the default directory's. A request on two resources needs
#: an allow on each, so both are listed.
AUTHORIZED_ACTIONS: dict[str, list[tuple[str, str]]] = {
    "CreateAgentRuntime": [
        ("bedrock-agentcore:CreateAgentRuntime", "*"),
        (
            "bedrock-agentcore:CreateAgentRuntimeEndpoint",
            f"arn:{PARTITION}:bedrock-agentcore:{REGION}:{ACCOUNT}:runtime/*",
        ),
        ("bedrock-agentcore:CreateWorkloadIdentity", WORKLOAD_DIRECTORY_ARN),
        ("bedrock-agentcore:CreateWorkloadIdentity", WORKLOAD_IDENTITY_ARN),
        ("iam:PassRole", "execution-role"),
    ],
    "ListAgentRuntimes": [("bedrock-agentcore:ListAgentRuntimes", "*")],
    "GetAgentRuntime": [("bedrock-agentcore:GetAgentRuntime", RUNTIME_ARN)],
    "UpdateAgentRuntime": [
        ("bedrock-agentcore:UpdateAgentRuntime", RUNTIME_ARN),
        ("iam:PassRole", "execution-role"),
    ],
    "DeleteAgentRuntime": [
        ("bedrock-agentcore:DeleteAgentRuntime", RUNTIME_ARN),
        (
            "bedrock-agentcore:DeleteAgentRuntimeEndpoint",
            f"{RUNTIME_ARN}/runtime-endpoint/DEFAULT",
        ),
        ("bedrock-agentcore:DeleteWorkloadIdentity", WORKLOAD_DIRECTORY_ARN),
        ("bedrock-agentcore:DeleteWorkloadIdentity", WORKLOAD_IDENTITY_ARN),
    ],
}

#: Resources of the same types that belong to something else in the account: the
#: endpoint and identity grants must not reach them.
FOREIGN_ARNS = [
    f"arn:{PARTITION}:bedrock-agentcore:{REGION}:{ACCOUNT}:runtime/other_agent-a1B2c3D4e5",
    f"arn:{PARTITION}:bedrock-agentcore:{REGION}:{ACCOUNT}:"
    "runtime/other_agent-a1B2c3D4e5/runtime-endpoint/DEFAULT",
    f"arn:{PARTITION}:bedrock-agentcore:{REGION}:{ACCOUNT}:"
    "workload-identity-directory/default/workload-identity/other_agent-a1B2c3D4e5",
]

#: Dependent actions the reference lists that apply only when the request carries
#: a parameter the handler does not send. The test asserts the parameter is absent
#: from the handler, so sending one fails here rather than in a deployment.
CONDITIONAL_ACTIONS: dict[str, str] = {
    "bedrock-agentcore:PassCapacityProvider": "capacityProvider",
    "iam:PassWorkloadIdentityTemplate": "workloadIdentity",
    "bedrock-agentcore:TagResource": "tags",
}


class _CfnLoader(yaml.SafeLoader):
    """SafeLoader that tolerates CloudFormation short-form tags."""


def _tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> dict[str, Any]:
    key = "Ref" if suffix == "Ref" else f"Fn::{suffix}"
    if isinstance(node, yaml.ScalarNode):
        return {key: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {key: loader.construct_sequence(node, deep=True)}
    return {key: loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _tag)


def _template() -> dict[str, Any]:
    return yaml.load(TEMPLATE.read_text(), Loader=_CfnLoader)


def _resolve(value: Any) -> list[str]:
    """A statement's ``Resource`` as concrete ARN patterns."""
    values = value if isinstance(value, list) else [value]
    out = []
    for item in values:
        if isinstance(item, dict) and "Fn::GetAtt" in item:
            target = item["Fn::GetAtt"]
            target = target if isinstance(target, str) else ".".join(target)
            out.append(
                "execution-role"
                if target == "AgentCoreRuntimeExecutionRole.Arn"
                else f"getatt:{target}"
            )
            continue
        if isinstance(item, dict) and "Ref" in item:
            out.append(f"ref:{item['Ref']}")
            continue
        if isinstance(item, dict):
            assert set(item) == {"Fn::Sub"}, f"unexpected Resource shape: {item}"
            item = item["Fn::Sub"]
        assert isinstance(item, str), f"unexpected Resource shape: {item}"
        assert "arn:aws:" not in item, f"hardcoded partition in {item}"
        out.append(
            item.replace("${AWS::Partition}", PARTITION)
            .replace("${AWS::Region}", REGION)
            .replace("${AWS::AccountId}", ACCOUNT)
        )
    return out


def _iam_match(pattern: str, arn: str) -> bool:
    """IAM Resource matching: ``*`` spans any characters, ``?`` one."""
    regex = "".join(
        ".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in pattern
    )
    return re.fullmatch(regex, arn) is not None


def _grants() -> list[tuple[str, list[str]]]:
    role = _template()["Resources"]["AgentCoreRuntimeManagerRole"]
    grants = []
    for policy in role["Properties"]["Policies"]:
        for st in policy["PolicyDocument"]["Statement"]:
            if st.get("Effect") != "Allow":
                continue
            assert "NotAction" not in st and "NotResource" not in st, st
            actions = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
            resources = _resolve(st["Resource"]) if "Resource" in st else []
            grants.extend((action, resources) for action in actions)
    return grants


def _handler_operations() -> set[str]:
    """The control-plane operations ``index.py`` calls, as API operation names."""
    model = botocore.session.get_session().get_service_model(
        "bedrock-agentcore-control"
    )
    by_method = {xform_name(op): op for op in model.operation_names}
    tree = ast.parse(HANDLER.read_text())
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        name = node.func.attr
        if name in by_method:
            found.add(by_method[name])
        if name == "get_paginator" and node.args:
            arg = node.args[0]
            assert isinstance(arg, ast.Constant), "paginator name must be a literal"
            found.add(by_method[arg.value])
    return found


@pytest.mark.unit
def test_the_handler_operations_are_all_recorded() -> None:
    operations = _handler_operations()
    # An empty read would make every comparison below vacuous.
    assert {"CreateAgentRuntime", "DeleteAgentRuntime"} <= operations, operations
    unrecorded = sorted(operations - set(AUTHORIZED_ACTIONS))
    assert not unrecorded, (
        f"index.py calls {unrecorded}; record each one's authorized actions from "
        "the Service Authorization Reference in AUTHORIZED_ACTIONS"
    )


@pytest.mark.unit
def test_the_handler_sends_no_parameter_that_needs_a_conditional_action() -> None:
    source = HANDLER.read_text()
    sent = {
        action: parameter
        for action, parameter in CONDITIONAL_ACTIONS.items()
        if re.search(rf"\b{parameter}", source)
    }
    assert not sent, (
        "index.py now sends a parameter whose dependent action the role does not "
        f"grant: {sent}"
    )


@pytest.mark.unit
@pytest.mark.parametrize("operation", sorted(AUTHORIZED_ACTIONS))
def test_every_authorized_action_is_granted_on_its_resource(operation: str) -> None:
    if operation not in _handler_operations():
        pytest.fail(f"{operation} is recorded but index.py no longer calls it")
    grants = _grants()
    missing = [
        (action, arn)
        for action, arn in AUTHORIZED_ACTIONS[operation]
        if not any(
            granted == action and any(_iam_match(p, arn) for p in resources)
            for granted, resources in grants
        )
    ]
    assert not missing, (
        f"{operation} is authorized against actions AgentCoreRuntimeManagerRole "
        f"does not allow: {missing}"
    )


@pytest.mark.unit
def test_no_agentcore_action_is_granted_that_no_call_needs() -> None:
    needed = {
        action
        for operation in _handler_operations()
        for action, _arn in AUTHORIZED_ACTIONS.get(operation, [])
        if action.startswith("bedrock-agentcore:")
    }
    granted = {a for a, _r in _grants() if a.startswith("bedrock-agentcore")}
    assert granted == needed, (
        f"extra: {sorted(granted - needed)}; missing: {sorted(needed - granted)}"
    )


@pytest.mark.unit
def test_only_the_actions_without_a_resource_type_are_on_resource_star() -> None:
    # CreateAgentRuntime and ListAgentRuntimes declare no resource type in the
    # reference; every other runtime action is scoped to an ARN.
    open_actions = {a for a, r in _grants() if "*" in r}
    assert open_actions <= {
        "bedrock-agentcore:CreateAgentRuntime",
        "bedrock-agentcore:ListAgentRuntimes",
    }, sorted(open_actions)


@pytest.mark.unit
@pytest.mark.parametrize(
    "action",
    [
        "bedrock-agentcore:DeleteAgentRuntimeEndpoint",
        "bedrock-agentcore:CreateWorkloadIdentity",
        "bedrock-agentcore:DeleteWorkloadIdentity",
    ],
)
def test_the_endpoint_and_identity_grants_do_not_reach_another_agent(
    action: str,
) -> None:
    reached = [
        arn
        for arn in FOREIGN_ARNS
        for granted, resources in _grants()
        if granted == action and any(_iam_match(p, arn) for p in resources)
    ]
    assert not reached, f"{action} is granted on another agent's resources: {reached}"


@pytest.mark.unit
def test_the_delete_side_scope_matches_the_runtime_name() -> None:
    """The delete grants are scoped to ``idp_datagen_*``, which holds only while
    the template names every runtime with that prefix (a runtime id and its
    workload identity's name both begin with the runtime name)."""
    name = _template()["Resources"]["GeneratorAgentRuntimeG2"]["Properties"][
        "AgentRuntimeName"
    ]
    assert name["Fn::Sub"][0].startswith("idp_datagen_"), name
