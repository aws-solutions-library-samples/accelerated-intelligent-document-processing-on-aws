# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Which model a Chat-with-Document turn may run on (``idp_common.chat_models``)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from idp_common import chat_models
from idp_common.chat_models import (
    REFUSAL,
    check_requested_chat_model,
    configured_chat_model,
    load_offered_chat_models,
    offered_chat_models,
)

pytestmark = pytest.mark.unit

SCHEMA = {
    "properties": {
        "chat": {
            "properties": {
                "model": {"enum": ["us.amazon.nova-pro-v1:0", "LambdaHook", 3]}
            }
        }
    }
}


def _never():
    raise AssertionError("not consulted")


class TestOfferedModels:
    def test_the_chat_model_enum_is_read_from_the_schema(self):
        assert offered_chat_models(SCHEMA) == ["us.amazon.nova-pro-v1:0", "LambdaHook"]

    @pytest.mark.parametrize("schema", [None, {}, {"properties": {"chat": {}}}])
    def test_a_schema_without_the_enum_offers_nothing(self, schema):
        assert offered_chat_models(schema) == []

    def test_the_list_is_read_from_the_schema_record(self):
        chat_models.clear_offered_cache()
        record = MagicMock()
        record.model_dump.return_value = SCHEMA
        with patch(
            "idp_common.config.configuration_manager.ConfigurationManager"
        ) as manager:
            manager.return_value.get_configuration.return_value = record
            assert load_offered_chat_models("t1") == [
                "us.amazon.nova-pro-v1:0",
                "LambdaHook",
            ]
            load_offered_chat_models("t1")
        assert manager.return_value.get_configuration.call_args.args == ("Schema",)
        # Cached for the container.
        assert manager.return_value.get_configuration.call_count == 1
        chat_models.clear_offered_cache()


class TestConfiguredModel:
    def test_chat_model_first_then_summarization(self):
        assert configured_chat_model({"chat": {"model": "a"}}) == "a"
        assert configured_chat_model({"summarization": {"model": "b"}}) == "b"
        assert configured_chat_model({}) == ""


class TestCheck:
    def test_an_empty_request_uses_the_profile_and_reads_nothing(self):
        assert check_requested_chat_model("  ", offered=_never, configured=_never) == ""

    def test_an_offered_model_does_not_read_the_profile(self):
        assert (
            check_requested_chat_model(
                "us.amazon.nova-pro-v1:0",
                offered=lambda: ["us.amazon.nova-pro-v1:0"],
                configured=_never,
            )
            == "us.amazon.nova-pro-v1:0"
        )

    def test_the_profiles_own_model_is_accepted(self):
        assert (
            check_requested_chat_model(
                "custom.m", offered=lambda: [], configured=lambda: "custom.m"
            )
            == "custom.m"
        )

    @pytest.mark.parametrize(
        "model_id",
        [
            "qwen.qwen3-vl-235b-a22b",
            # An offered id with a suffix the enum does not list is another id.
            "us.amazon.nova-pro-v1:0:priority",
        ],
    )
    def test_anything_else_is_refused(self, model_id):
        with pytest.raises(ValueError, match=REFUSAL):
            check_requested_chat_model(
                model_id,
                offered=lambda: ["us.amazon.nova-pro-v1:0"],
                configured=lambda: "us.amazon.nova-lite-v1:0",
            )

    def test_lambdahook_is_refused_unless_it_is_the_profiles_model(self):
        """The schema lists LambdaHook, but it names no Bedrock model."""
        with pytest.raises(ValueError, match=REFUSAL):
            check_requested_chat_model(
                "LambdaHook",
                offered=lambda: ["LambdaHook", "us.amazon.nova-pro-v1:0"],
                configured=lambda: "us.amazon.nova-pro-v1:0",
            )

    def test_lambdahook_is_accepted_for_a_profile_set_to_it(self):
        assert (
            check_requested_chat_model(
                "LambdaHook", offered=lambda: [], configured=lambda: "LambdaHook"
            )
            == "LambdaHook"
        )

    def test_a_retired_model_is_refused_even_when_listed(self):
        from idp_common.config.retired_models import RETIRED_MODELS

        retired = next(iter(RETIRED_MODELS))
        with pytest.raises(ValueError):
            check_requested_chat_model(
                retired, offered=lambda: [retired], configured=lambda: ""
            )


class TestChatEnabled:
    @pytest.mark.parametrize(
        "config",
        [
            None,
            {},
            {"chat": {}},
            {"chat": {"enabled": True}},
            {"chat": {"enabled": None}},
        ],
    )
    def test_chat_is_on_unless_the_profile_turns_it_off(self, config):
        assert chat_models.chat_enabled(config) is True

    @pytest.mark.parametrize("value", [False, "false", "FALSE", " off ", "no", "0", 0])
    def test_a_false_value_turns_chat_off(self, value):
        assert chat_models.chat_enabled({"chat": {"enabled": value}}) is False

    @pytest.mark.parametrize("value", ["true", "yes", "1", 1])
    def test_a_true_value_keeps_chat_on(self, value):
        assert chat_models.chat_enabled({"chat": {"enabled": value}}) is True


HOOK = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-chat"


class TestChatLambdaHookArn:
    def test_a_bedrock_model_names_no_hook(self):
        config = {
            "chat": {"model": "us.amazon.nova-pro-v1:0", "model_lambda_hook_arn": HOOK}
        }
        assert chat_models.chat_lambda_hook_arn(config) is None

    def test_the_hook_model_names_the_chat_sections_function(self):
        config = {"chat": {"model": "LambdaHook", "model_lambda_hook_arn": HOOK}}
        assert chat_models.chat_lambda_hook_arn(config) == HOOK

    def test_the_hook_model_with_no_function_is_an_empty_string(self):
        for arn in (None, "", "  "):
            config = {"chat": {"model": "LambdaHook", "model_lambda_hook_arn": arn}}
            assert chat_models.chat_lambda_hook_arn(config) == ""

    def test_a_profile_before_the_chat_section_reads_summarizations_hook(self):
        config = {
            "chat": {"model_lambda_hook_arn": "ignored"},
            "summarization": {"model": "LambdaHook", "model_lambda_hook_arn": HOOK},
        }
        assert chat_models.chat_lambda_hook_arn(config) == HOOK

    def test_the_chat_model_wins_over_a_summarization_hook(self):
        config = {
            "chat": {"model": "us.amazon.nova-pro-v1:0"},
            "summarization": {"model": "LambdaHook", "model_lambda_hook_arn": HOOK},
        }
        assert chat_models.chat_lambda_hook_arn(config) is None

    def test_no_configuration_names_no_hook(self):
        assert chat_models.chat_lambda_hook_arn(None) is None
        assert chat_models.chat_lambda_hook_arn({}) is None


class TestInvokeChatLambdaHook:
    def test_the_turn_is_one_hook_request_with_the_chat_context(self):
        client = MagicMock()
        client.extract_text_from_response.return_value = "reply"

        text = chat_models.invoke_chat_lambda_hook(
            lambda_arn=HOOK,
            system_prompt="sys",
            user_text="doc text and question",
            temperature=0.2,
            top_p=0.3,
            top_k=7.0,
            max_tokens=None,
            client=client,
        )

        assert text == "reply"
        client.invoke_model.assert_called_once_with(
            model_id="LambdaHook",
            system_prompt="sys",
            content=[{"text": "doc text and question"}],
            temperature=0.2,
            top_k=7.0,
            top_p=0.3,
            max_tokens=None,
            context=chat_models.CHAT_HOOK_CONTEXT,
            model_lambda_hook_arn=HOOK,
        )

    def test_the_hook_model_value_is_the_shared_clients(self):
        from idp_common.bedrock.client import LAMBDA_HOOK_MODEL_ID

        assert chat_models.LAMBDA_HOOK_MODEL == LAMBDA_HOOK_MODEL_ID
