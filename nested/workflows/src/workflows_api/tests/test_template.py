# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The workflows stack's layer-carrying functions run where the layer's binaries do."""

from pathlib import Path

import yaml

TEMPLATE = Path(__file__).resolve().parents[3] / "template.yaml"


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def test_a_function_with_the_base_layer_takes_the_default_architecture():
    """The base layer has no CompatibleArchitectures and is built for x86_64; on
    arm64 its compiled pydantic_core fails to import and every call is a 500."""
    resources = yaml.load(TEMPLATE.read_text(), Loader=_Loader)["Resources"]  # noqa: S506 - SafeLoader subclass
    carriers = {
        name: body["Properties"]
        for name, body in resources.items()
        if body.get("Type") in ("AWS::Serverless::Function", "AWS::Lambda::Function")
        and (body.get("Properties") or {}).get("Layers")
    }
    assert carriers, "expected at least one function carrying the base layer"
    for name, props in carriers.items():
        assert "Architectures" not in props, (
            f"{name} sets Architectures but carries the x86_64 base layer"
        )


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
