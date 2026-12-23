# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The data generator's model when its ``GeneratorModelId`` parameter is empty.

The parameter used to default to a ``us.`` inference profile, which an EU stack
cannot invoke. It now defaults to empty, and the generator resolves the model for
the Region it runs in.
"""

from pathlib import Path

import pytest
import yaml

from idp_common import regional_models
from idp_common.synthesis import GENERATOR_MODEL_ENV, generator_model_id

_REPO = Path(__file__).resolve().parents[5]
_TEMPLATE = _REPO / "feature-platform" / "idp-data-generator" / "template.yaml"


@pytest.fixture(autouse=True)
def _no_ambient(monkeypatch):
    for name in (GENERATOR_MODEL_ENV, "AWS_REGION", "AWS_DEFAULT_REGION"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("region", "expected"),
    [
        ("us-east-1", "us.anthropic.claude-sonnet-4-6"),
        ("eu-central-1", "eu.anthropic.claude-sonnet-4-6"),
        ("eu-west-1", "eu.anthropic.claude-sonnet-4-6"),
        # The deploy-time swap leaves Sonnet 4.6 alone in Canada.
        ("ca-central-1", "us.anthropic.claude-sonnet-4-6"),
    ],
)
def test_an_empty_parameter_resolves_for_the_region(monkeypatch, region, expected):
    monkeypatch.setenv("AWS_REGION", region)
    monkeypatch.setenv(GENERATOR_MODEL_ENV, "")
    assert generator_model_id() == expected
    assert generator_model_id(None) == expected


@pytest.mark.unit
def test_a_configured_model_is_used_as_given(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    monkeypatch.setenv(GENERATOR_MODEL_ENV, "us.anthropic.claude-sonnet-5")
    assert generator_model_id() == "us.anthropic.claude-sonnet-5"


@pytest.mark.unit
def test_a_jobs_own_model_wins(monkeypatch):
    monkeypatch.setenv(GENERATOR_MODEL_ENV, "us.anthropic.claude-sonnet-5")
    assert generator_model_id("eu.amazon.nova-pro-v1:0") == "eu.amazon.nova-pro-v1:0"


@pytest.mark.unit
def test_the_fallback_is_a_registered_regional_default():
    assert regional_models.SONNET_4_6_MODEL_ID in regional_models.FALLBACK_MODEL_IDS


class _CfnLoader(yaml.SafeLoader):
    pass


_CfnLoader.add_multi_constructor("!", lambda loader, suffix, node: None)


@pytest.mark.unit
def test_the_template_parameter_defaults_to_empty():
    """A ``us.`` default would reach the generator set, so it would never fall
    back, and an EU stack would call a profile it cannot invoke."""
    doc = yaml.load(_TEMPLATE.read_text(encoding="utf-8"), Loader=_CfnLoader)
    assert doc["Parameters"]["GeneratorModelId"]["Default"] == ""


@pytest.mark.unit
def test_the_runtime_is_given_the_stacks_region():
    """The AgentCore runtime's environment need not carry ``AWS_REGION``, and the
    SEED roles a job does not set are translated for the Region the job names."""

    class _RefLoader(yaml.SafeLoader):
        pass

    _RefLoader.add_constructor("!Ref", lambda loader, node: {"Ref": node.value})
    _RefLoader.add_constructor(
        "!If", lambda loader, node: {"If": loader.construct_sequence(node, deep=True)}
    )
    _RefLoader.add_multi_constructor("!", lambda loader, suffix, node: None)
    doc = yaml.load(_TEMPLATE.read_text(encoding="utf-8"), Loader=_RefLoader)
    runtimes = [
        r
        for r in doc["Resources"].values()
        if "GENERATOR_MODEL_ID"
        in ((r.get("Properties") or {}).get("EnvironmentVariables") or {})
    ]
    assert runtimes, "no resource sets the runtime's GENERATOR_MODEL_ID"
    for runtime in runtimes:
        env = runtime["Properties"]["EnvironmentVariables"]
        assert env.get("STACK_REGION") == {"Ref": "AWS::Region"}
        # An empty value is not sent to the AgentCore control API.
        assert env["GENERATOR_MODEL_ID"] == {
            "If": [
                "HasGeneratorModelId",
                {"Ref": "GeneratorModelId"},
                {"Ref": "AWS::NoValue"},
            ]
        }
    assert "HasGeneratorModelId" in doc["Conditions"]
    handler = (_TEMPLATE.parent / "agent-source" / "runtime" / "handler.py").read_text(
        encoding="utf-8"
    )
    assert 'region=os.environ.get("STACK_REGION")' in handler


@pytest.mark.unit
def test_a_region_given_wins_over_the_environment(monkeypatch):
    """The AgentCore runtime passes ``STACK_REGION``, which need not match
    ``AWS_REGION`` or be the only Region variable it carries."""
    assert generator_model_id(region="eu-west-1") == "eu.anthropic.claude-sonnet-4-6"
    handler = (_TEMPLATE.parent / "agent-source" / "runtime" / "handler.py").read_text(
        encoding="utf-8"
    )
    assert 'payload.get("modelId"), region=os.environ.get("STACK_REGION")' in handler
