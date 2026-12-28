# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""generateRuleJson takes its model and LambdaHook from the active profile (#2604).

The request carries only the rule text, so the model has to come from the active
profile's ``rule_validation.z3_rule_translator``. When that profile cannot be read
the operation returns an error and calls no model: falling back to a default
Bedrock model would send the rule to Bedrock in a deployment whose profile routes
every model call through a hook.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("CONFIGURATION_TABLE_NAME", "test-config-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from idp_common.config.models import IDPConfig  # noqa: E402

pytestmark = pytest.mark.unit

ARN = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-gateway"
TRANSLATOR = "idp_common.rule_validation.z3.rule_translator.RuleTranslator"


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "config_resolver_index_generate_rule_json", Path(__file__).with_name("index.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["config_resolver_index_generate_rule_json"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()


@pytest.fixture(autouse=True)
def _fresh_translator_cache():
    index._rule_translator = None
    yield
    index._rule_translator = None


def _manager(profile=None, error=None):
    manager = MagicMock()
    manager.resolve_active_version.return_value = "active-profile"
    if error is not None:
        manager.get_merged_configuration.side_effect = error
    else:
        manager.get_merged_configuration.return_value = profile
    return manager


@pytest.mark.parametrize(
    "manager",
    [
        _manager(error=RuntimeError("table unreadable")),
        _manager(profile=None),
    ],
    ids=["read-fails", "not-found"],
)
def test_an_unreadable_profile_returns_an_error_and_calls_no_model(manager):
    with patch(TRANSLATOR) as translator_cls:
        result = index.handle_generate_rule_json(manager, "a must be below 5")

    assert result["success"] is False
    assert result["error"]["type"] == "ConfigurationError"
    translator_cls.assert_not_called()
    translator_cls.return_value.translate_rule.assert_not_called()


def test_an_unresolvable_active_profile_returns_an_error():
    manager = MagicMock()
    manager.resolve_active_version.side_effect = RuntimeError("scan denied")
    with patch(TRANSLATOR) as translator_cls:
        result = index.handle_generate_rule_json(manager, "a must be below 5")
    assert result["success"] is False
    translator_cls.assert_not_called()
    manager.resolve_active_version.assert_called_once_with(raise_errors=True)


def test_the_profile_model_and_hook_reach_the_translator():
    profile = IDPConfig(
        rule_validation={
            "z3_rule_translator": {
                "model": "LambdaHook",
                "model_lambda_hook_arn": ARN,
            }
        }
    )
    built = []

    def fake_translator(*args, **kwargs):
        built.append(kwargs)
        instance = MagicMock()
        instance.translator_config = _packaged().rule_translator
        instance.extraction_config = _packaged().value_extraction
        instance.translate_rule.return_value.to_dict.return_value = {
            "parameters": [],
            "constraints": [],
        }
        return instance

    with patch(TRANSLATOR, side_effect=fake_translator):
        result = index.handle_generate_rule_json(_manager(profile), "a below 5")

    assert result["success"] is True
    used = built[-1]["translator_config"]
    assert used.model_id == "LambdaHook"
    assert used.model_lambda_hook_arn == ARN
    # The prompts are still the packaged ones.
    assert used.system_prompt == _packaged().rule_translator.system_prompt


def test_a_profile_without_the_block_keeps_the_packaged_model():
    built = []

    def fake_translator(*args, **kwargs):
        built.append(kwargs)
        instance = MagicMock()
        instance.translator_config = _packaged().rule_translator
        instance.extraction_config = _packaged().value_extraction
        instance.translate_rule.return_value.to_dict.return_value = {}
        return instance

    with patch(TRANSLATOR, side_effect=fake_translator):
        index.handle_generate_rule_json(_manager(IDPConfig()), "a below 5")

    used = built[-1]["translator_config"]
    assert used.model_id == _packaged().rule_translator.model_id
    assert used.model_lambda_hook_arn is None


def _packaged():
    from idp_common.rule_validation.z3.config_loader import ConfigLoader

    return ConfigLoader.load(ConfigLoader.get_default_config_path())
