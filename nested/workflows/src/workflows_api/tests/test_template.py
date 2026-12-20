# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The workflows stack's layer-carrying functions run where the layer's binaries do."""

from pathlib import Path

import yaml

TEMPLATE = Path(__file__).resolve().parents[3] / "template.yaml"


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def test_every_function_is_an_arm64_image_with_no_layer():
    """The functions are images built for arm64 with idp_common inside them. A layer
    added back would be x86_64 code (the solution's layers were built for it), and on
    arm64 its compiled pydantic_core fails to import and every call is a 500."""
    resources = yaml.load(TEMPLATE.read_text(), Loader=_Loader)["Resources"]  # noqa: S506 - SafeLoader subclass
    functions = {
        name: body["Properties"]
        for name, body in resources.items()
        if body.get("Type") in ("AWS::Serverless::Function", "AWS::Lambda::Function")
    }
    assert len(functions) >= 5, functions
    for name, props in functions.items():
        assert props.get("PackageType") == "Image", name
        assert props.get("Architectures") == ["arm64"], name
        assert "Layers" not in props, f"{name} carries a layer"


class _TagLoader(yaml.SafeLoader):
    pass


def _tagged(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {suffix: value}


_TagLoader.add_multi_constructor("!", _tagged)


def test_the_api_function_knows_its_iam_route_s_api_id():
    """The handler admits an IAM-route event only when it names this REST API, so the
    function's environment carries the API's id, and the API does not reference the
    function (which would make that reference a cycle)."""
    resources = yaml.load(TEMPLATE.read_text(), Loader=_TagLoader)["Resources"]  # noqa: S506 - SafeLoader subclass
    env = resources["WorkflowsApiFunction"]["Properties"]["Environment"]["Variables"]
    assert env["WORKFLOWS_IAM_API_ID"] == {"Ref": "WorkflowsIamApi"}
    assert "WorkflowsApiFunction" not in str(resources["WorkflowsIamApi"])


def _iam_api_resources():
    return yaml.load(TEMPLATE.read_text(), Loader=_TagLoader)["Resources"]  # noqa: S506 - SafeLoader subclass


def test_every_method_on_the_iam_route_requires_sigv4():
    """The IAM route only authenticates, so every method on it must be AWS_IAM. The
    set is derived from the template, so a method added later is covered too."""
    resources = _iam_api_resources()
    methods = {
        name: body["Properties"]
        for name, body in resources.items()
        if body.get("Type") == "AWS::ApiGateway::Method"
        and (body.get("Properties") or {}).get("RestApiId")
        == {"Ref": "WorkflowsIamApi"}
    }
    assert methods, "expected at least one method on WorkflowsIamApi"
    for name, props in methods.items():
        assert props.get("AuthorizationType") == "AWS_IAM", (
            f"{name} on WorkflowsIamApi must use AuthorizationType AWS_IAM"
        )


def test_the_iam_route_s_resource_policy_admits_only_this_account():
    """The resource policy is one Allow statement for this account's root principal,
    scoped to invoking POST /op/* and nothing else."""
    policy = _iam_api_resources()["WorkflowsIamApi"]["Properties"]["Policy"]
    statements = policy["Statement"]
    assert len(statements) == 1, statements
    (statement,) = statements
    assert statement == {
        "Effect": "Allow",
        "Principal": {
            "AWS": {"Sub": "arn:${AWS::Partition}:iam::${AWS::AccountId}:root"}
        },
        "Action": "execute-api:Invoke",
        "Resource": "execute-api:/*/POST/op/*",
    }


def test_the_iam_route_is_a_regional_endpoint():
    """The IAM route is REGIONAL in every configuration, including
    ApiGatewayVisibility=PRIVATE, which governs only the web UI's REST API. That is
    the current, documented behaviour (docs/workflows-api.md); a change making this
    route follow PRIVATE must update this test deliberately."""
    props = _iam_api_resources()["WorkflowsIamApi"]["Properties"]
    assert props["EndpointConfiguration"] == {"Types": ["REGIONAL"]}
