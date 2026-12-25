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

What this does not cover:

- ``AUTHORIZED_ACTIONS`` is written by hand from the reference and from a live
  run. A dependent action the service starts checking later is not visible
  offline, and nothing before a merge creates a fresh runtime with this role,
  so a green run here says the role matches the recorded table, not that a
  fresh install succeeds today.
- The source walk sees calls written as ``<object>.<method>(...)`` and
  ``get_paginator("<literal>")``. A call made through ``getattr`` or an alias
  of a bound method, or a parameter passed through a computed ``**`` mapping,
  is not seen.
- The runtime id format (the runtime name, a hyphen, a generated suffix) and
  the workload identity's name (the runtime id) were observed live and are
  assumed here, as the template's scoping assumes them.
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

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

REPO_ROOT = Path(__file__).resolve().parents[2]
EXTENSION = REPO_ROOT / "feature-platform" / "idp-data-generator"
HANDLER = EXTENSION / "agentcore_runtime_lambda" / "index.py"
TEMPLATE = EXTENSION / "template.yaml"

ACCOUNT = "111122223333"
REGION = "us-west-2"
PARTITION = "aws"
#: The host stack the template is rendered for. Its hyphen is what the runtime
#: name's ``SafeName`` replaces, so the rendering exercises that replacement.
MAIN_STACK_NAME = "My-Stack"
SAFE_NAME = "My_Stack"
RUNTIME_ID = f"idp_datagen_{SAFE_NAME}-a1B2c3D4e5"
ARN_PREFIX = f"arn:{PARTITION}:bedrock-agentcore:{REGION}:{ACCOUNT}"
RUNTIME_ARN = f"{ARN_PREFIX}:runtime/{RUNTIME_ID}"
WORKLOAD_DIRECTORY_ARN = f"{ARN_PREFIX}:workload-identity-directory/default"
WORKLOAD_IDENTITY_ARN = f"{WORKLOAD_DIRECTORY_ARN}/workload-identity/{RUNTIME_ID}"

#: Per API operation, the IAM actions the Service Authorization Reference for
#: Amazon Bedrock AgentCore lists as authorized for it, each with the resource ARN
#: the request is evaluated against. ``CreateAgentRuntimeEndpoint`` during a
#: create is evaluated against ``runtime/*`` with a literal asterisk, because the
#: runtime id does not exist yet (that ARN is the one the live AccessDenied named).
#: Actions the reference lists only for request parameters the handler never
#: sends are in ``CONDITIONAL_ACTIONS`` instead, with the parameter that
#: triggers each.
#:
#: ``CreateWorkloadIdentity`` is not in the reference's list for
#: ``CreateAgentRuntime``. It is here because the service checks it: a role
#: holding every action the reference lists was refused on it when the handler's
#: create was run live, once naming the workload identity's ARN and, with that
#: granted, once naming the default directory's, so both are listed.
#: ``DeleteAgentRuntimeEndpoint`` lists both resource types the reference gives it.
AUTHORIZED_ACTIONS: dict[str, list[tuple[str, str]]] = {
    "CreateAgentRuntime": [
        ("bedrock-agentcore:CreateAgentRuntime", "*"),
        ("bedrock-agentcore:CreateAgentRuntimeEndpoint", f"{ARN_PREFIX}:runtime/*"),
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
        ("bedrock-agentcore:DeleteAgentRuntimeEndpoint", RUNTIME_ARN),
        (
            "bedrock-agentcore:DeleteAgentRuntimeEndpoint",
            f"{RUNTIME_ARN}/runtime-endpoint/DEFAULT",
        ),
        ("bedrock-agentcore:DeleteWorkloadIdentity", WORKLOAD_DIRECTORY_ARN),
        ("bedrock-agentcore:DeleteWorkloadIdentity", WORKLOAD_IDENTITY_ARN),
    ],
}

#: Resources of the same types that belong to something else in the account:
#: another agent, and the generator of another host whose name starts with this
#: host's. Every grant scoped to a runtime or identity must miss them.
_OTHERS = ("other_agent-a1B2c3D4e5", f"idp_datagen_{SAFE_NAME}_two-a1B2c3D4e5")
FOREIGN_ARNS = [
    arn
    for other in _OTHERS
    for arn in (
        f"{ARN_PREFIX}:runtime/{other}",
        f"{ARN_PREFIX}:runtime/{other}/runtime-endpoint/DEFAULT",
        f"{WORKLOAD_DIRECTORY_ARN}/workload-identity/{other}",
    )
]

#: Dependent actions the reference lists that apply only when the request carries
#: a parameter the handler does not send. The test asserts the parameter is absent
#: from the handler, so sending one fails here rather than in a deployment.
CONDITIONAL_ACTIONS: dict[str, str] = {
    "bedrock-agentcore:PassCapacityProvider": "capacityProvider",
    "iam:PassWorkloadIdentityTemplate": "workloadIdentity",
    "bedrock-agentcore:TagResource": "tags",
}

#: The two actions with no resource type in the reference, and the one checked
#: against a literal ``runtime/*``. Nothing else may be granted on a pattern that
#: reaches every runtime or every resource.
RESOURCE_TYPELESS = {
    "bedrock-agentcore:CreateAgentRuntime",
    "bedrock-agentcore:ListAgentRuntimes",
}
CHECKED_ON_LITERAL_STAR = {"bedrock-agentcore:CreateAgentRuntimeEndpoint"}


class _CfnLoader(_YamlLoaderBase):
    """SafeLoader that tolerates CloudFormation short-form tags."""


def _tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> dict[str, Any]:
    key = "Ref" if suffix == "Ref" else f"Fn::{suffix}"
    if isinstance(node, yaml.ScalarNode):
        return {key: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {key: loader.construct_sequence(node, deep=True)}
    return {key: loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _tag)

#: The only ``Fn::Sub`` variable a statement may bind, and its only accepted
#: definition: the same derivation ``GeneratorAgentRuntimeG2`` names its runtime by.
SAFE_NAME_DEFINITION = {
    "Fn::Join": ["_", {"Fn::Split": ["-", {"Ref": "MainStackName"}]}]
}


def _template() -> dict[str, Any]:
    return yaml.load(TEMPLATE.read_text(), Loader=_CfnLoader)


def _sub(text: str, variables: dict[str, Any]) -> str:
    assert "arn:aws:" not in text, f"hardcoded partition in {text}"
    for name, definition in variables.items():
        assert name == "SafeName" and definition == SAFE_NAME_DEFINITION, (
            f"unexpected Fn::Sub variable {name}: {definition}"
        )
        text = text.replace("${SafeName}", SAFE_NAME)
    out = (
        text.replace("${AWS::Partition}", PARTITION)
        .replace("${AWS::Region}", REGION)
        .replace("${AWS::AccountId}", ACCOUNT)
        .replace("${AWS::URLSuffix}", "amazonaws.com")
        .replace("${MainStackName}", MAIN_STACK_NAME)
        .replace("${FeatureId}", "idp-data-generator")
        .replace("${AgentCoreRuntimeManagerFunctionLogGroup}", "log-group-name")
    )
    assert "${" not in out, f"unresolved variable in {text}"
    return out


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
        if isinstance(item, str):
            out.append(_sub(item, {}))
            continue
        assert isinstance(item, dict) and set(item) == {"Fn::Sub"}, (
            f"unexpected Resource shape: {item}"
        )
        sub = item["Fn::Sub"]
        if isinstance(sub, list):
            out.append(_sub(sub[0], sub[1]))
        else:
            out.append(_sub(sub, {}))
    return out


def _iam_match(pattern: str, arn: str) -> bool:
    """IAM Resource matching: ``*`` spans any characters, ``?`` one."""
    regex = "".join(
        ".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in pattern
    )
    return re.fullmatch(regex, arn) is not None


def _statements() -> list[dict[str, Any]]:
    role = _template()["Resources"]["AgentCoreRuntimeManagerRole"]
    return [
        st
        for policy in role["Properties"]["Policies"]
        for st in policy["PolicyDocument"]["Statement"]
    ]


def _actions(st: dict[str, Any]) -> list[str]:
    action = st.get("Action", [])
    return action if isinstance(action, list) else [action]


def _grants() -> list[tuple[str, list[str]]]:
    grants = []
    for st in _statements():
        if st.get("Effect") != "Allow":
            continue
        assert "NotAction" not in st and "NotResource" not in st, st
        resources = _resolve(st["Resource"]) if "Resource" in st else []
        grants.extend((action, resources) for action in _actions(st))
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
def test_no_condition_or_deny_narrows_an_agentcore_grant() -> None:
    """The match above reads only actions and resources, so a ``Condition`` on an
    AgentCore allow, or a ``Deny`` naming one, would break a live install with
    every test here green."""
    conditioned = [
        st
        for st in _statements()
        if st.get("Effect") == "Allow"
        and "Condition" in st
        and any(a.startswith("bedrock-agentcore") for a in _actions(st))
    ]
    assert not conditioned, conditioned
    # The role's one Deny keeps its log group deleted. Any other Deny, however its
    # actions are spelled (``*``, ``NotAction``), could cover an AgentCore grant.
    denies = [
        st
        for st in _statements()
        if st.get("Effect") != "Allow"
        and (
            "NotAction" in st
            or not _actions(st)
            or not all(a.startswith("logs:") for a in _actions(st))
        )
    ]
    assert not denies, denies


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
def test_only_the_recorded_actions_reach_every_runtime() -> None:
    """``*`` is for the two actions with no resource type, and ``runtime/*`` for
    the endpoint create the service checks against that literal string."""
    every_runtime = f"{ARN_PREFIX}:runtime/unrelated-a1B2c3D4e5"
    open_actions = {
        action
        for action, resources in _grants()
        if action.startswith("bedrock-agentcore")
        and any(_iam_match(p, every_runtime) or p == "*" for p in resources)
    }
    assert open_actions <= RESOURCE_TYPELESS | CHECKED_ON_LITERAL_STAR, sorted(
        open_actions
    )
    on_star = {a for a, r in _grants() if "*" in r}
    assert on_star <= RESOURCE_TYPELESS, sorted(on_star)


@pytest.mark.unit
@pytest.mark.parametrize("arn", FOREIGN_ARNS)
def test_the_scoped_grants_do_not_reach_another_runtime(arn: str) -> None:
    reached = sorted(
        granted
        for granted, resources in _grants()
        if granted.startswith("bedrock-agentcore")
        and granted not in RESOURCE_TYPELESS | CHECKED_ON_LITERAL_STAR
        and any(_iam_match(p, arn) for p in resources)
    )
    assert not reached, f"{reached} reach {arn}"


@pytest.mark.unit
def test_the_scope_uses_the_runtime_name_derivation() -> None:
    """The grants name the runtime by ``idp_datagen_${SafeName}``, which holds only
    while the template names the runtime that way (a runtime id and its workload
    identity's name both begin with the runtime name)."""
    name = _template()["Resources"]["GeneratorAgentRuntimeG2"]["Properties"][
        "AgentRuntimeName"
    ]
    assert name == {
        "Fn::Sub": ["idp_datagen_${SafeName}", {"SafeName": SAFE_NAME_DEFINITION}]
    }, name
    assert MAIN_STACK_NAME.replace("-", "_") == SAFE_NAME
