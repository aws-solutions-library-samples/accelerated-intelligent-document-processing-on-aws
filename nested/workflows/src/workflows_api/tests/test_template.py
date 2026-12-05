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
