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

    def test_a_retired_model_is_refused_even_when_listed(self):
        from idp_common.config.retired_models import RETIRED_MODELS

        retired = next(iter(RETIRED_MODELS))
        with pytest.raises(ValueError):
            check_requested_chat_model(
                retired, offered=lambda: [retired], configured=lambda: ""
            )
