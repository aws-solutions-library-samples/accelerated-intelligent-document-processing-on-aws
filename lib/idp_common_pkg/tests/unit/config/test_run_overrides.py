# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The settings a routing rule's run_from action can override (``run_overrides``).

The allowlist is checked against the configuration models, so a key that names
no field fails here. The checks a save and a run apply, and the application the
configuration loader makes, are covered key by key.
"""

import typing

import pytest

from idp_common.config.configuration_manager import ConfigurationValidationError
from idp_common.config.models import IDPConfig
from idp_common.config.run_overrides import (
    KIND_COUNT,
    KIND_FLAG,
    KIND_MODEL,
    KIND_NUMBER,
    MAX_OVERRIDES,
    OVERRIDE_KEYS,
    _owner,
    apply_overrides,
    key_names,
    override_key,
    override_problem,
    schema_model_choices,
)
from idp_common.run_plan.steps import (
    ASSESSMENT,
    CLASSIFICATION,
    EXTRACTION,
    POLICY_RULE_VALIDATION,
    SUMMARIZATION,
    position,
)

pytestmark = pytest.mark.unit

LARGE = "us.anthropic.claude-sonnet-4-6"


class TestTheAllowlist:
    def test_it_is_this_list_in_pipeline_order(self):
        """A change to the list is a change to what a saved rule may hold."""
        assert [(entry.key, entry.step) for entry in OVERRIDE_KEYS] == [
            ("classification.combined.llm.model", CLASSIFICATION),
            ("classification.combined.llm.temperature", CLASSIFICATION),
            ("classification.combined.llm.top_p", CLASSIFICATION),
            ("classification.combined.llm.top_k", CLASSIFICATION),
            ("classification.combined.llm.max_tokens", CLASSIFICATION),
            ("extraction.model", EXTRACTION),
            ("extraction.temperature", EXTRACTION),
            ("extraction.top_p", EXTRACTION),
            ("extraction.top_k", EXTRACTION),
            ("extraction.confidence.model", ASSESSMENT),
            ("extraction.confidence.temperature", ASSESSMENT),
            ("extraction.confidence.top_p", ASSESSMENT),
            ("extraction.confidence.top_k", ASSESSMENT),
            ("summarization.model", SUMMARIZATION),
            ("summarization.temperature", SUMMARIZATION),
            ("summarization.top_p", SUMMARIZATION),
            ("summarization.top_k", SUMMARIZATION),
            ("summarization.max_tokens", SUMMARIZATION),
            ("summarization.enabled", SUMMARIZATION),
        ]

    @pytest.mark.parametrize("entry", OVERRIDE_KEYS, ids=lambda entry: entry.key)
    def test_each_key_names_a_field_of_the_configuration_models(self, entry):
        model, leaf = _owner(entry.key)

        annotation = model.model_fields[leaf].annotation
        types = {arg for arg in (annotation, *typing.get_args(annotation))}
        expected = {
            KIND_MODEL: str,
            KIND_NUMBER: float,
            KIND_COUNT: int,
            KIND_FLAG: bool,
        }[entry.kind]
        assert expected in types, (entry.key, annotation)

    @pytest.mark.parametrize("entry", OVERRIDE_KEYS, ids=lambda entry: entry.key)
    def test_each_key_reads_back_from_a_configuration(self, entry):
        """The dotted path walks the configuration as the step reads it."""
        node = IDPConfig()
        for part in entry.key.split("."):
            node = getattr(node, part)

    def test_the_keys_are_in_pipeline_order(self):
        positions = [position(entry.step) for entry in OVERRIDE_KEYS]

        assert positions == sorted(positions)

    def test_a_key_off_the_list_has_no_entry(self):
        assert override_key("extraction.model").step == EXTRACTION
        assert override_key("extraction.system_prompt") is None
        assert override_key("ocr.model_id") is None

    def test_the_log_names_the_keys_only(self):
        assert key_names(
            {"summarization.enabled": False, "extraction.model": LARGE}
        ) == ("extraction.model,summarization.enabled")
        assert key_names({}) == "-"
        assert key_names(None) == "-"


class TestTheCheck:
    def test_settings_of_the_start_and_later_steps_pass(self):
        assert override_problem({"extraction.model": LARGE}, EXTRACTION) == ""
        assert override_problem({"summarization.enabled": False}, EXTRACTION) == ""
        assert (
            override_problem({"summarization.max_tokens": 2048}, POLICY_RULE_VALIDATION)
            == ""
        )

    def test_the_start_rule_compares_pipeline_positions(self):
        """Assessment comes after extraction: its settings pass a start at extraction,
        and extraction's are refused at a start at assessment."""
        assert (
            override_problem({"extraction.confidence.model": LARGE}, EXTRACTION) == ""
        )
        assert "comes before assessment" in override_problem(
            {"extraction.model": LARGE}, ASSESSMENT
        )

    def test_an_unknown_start_skips_the_start_rule(self):
        """A save refuses the start itself first; the values are still checked."""
        assert override_problem({"extraction.model": LARGE}, "nowhere") == ""
        assert "takes a model id" in override_problem(
            {"extraction.model": 1}, "nowhere"
        )

    def test_not_a_mapping(self):
        assert override_problem(["extraction.model"], EXTRACTION) == (
            "overrides map setting keys to values"
        )

    def test_the_limit_counts_keys(self):
        too_many = {f"k{n}": 0 for n in range(MAX_OVERRIDES + 1)}

        assert override_problem(too_many, EXTRACTION) == (
            "the action has 21 overrides; the limit is 20"
        )

    def test_the_model_choices_are_asked_for_model_settings_only(self):
        asked = []

        def choices(key):
            asked.append(key)
            return [LARGE]

        assert (
            override_problem(
                {"extraction.model": LARGE, "extraction.temperature": 0.2},
                EXTRACTION,
                model_choices=choices,
            )
            == ""
        )
        assert asked == ["extraction.model"]


class TestApplying:
    def test_the_values_replace_the_profiles(self):
        config = IDPConfig()

        applied = apply_overrides(
            config,
            {
                "extraction.model": LARGE,
                "extraction.confidence.temperature": 0.4,
                "classification.combined.llm.max_tokens": 4096,
                "summarization.enabled": False,
            },
        )

        assert applied.extraction.model == LARGE
        assert applied.extraction.confidence.temperature == 0.4
        assert applied.classification.combined.llm.max_tokens == 4096
        assert applied.summarization.enabled is False
        # Everything else is the profile's.
        assert applied.extraction.temperature == config.extraction.temperature
        assert applied.summarization.model == config.summarization.model

    def test_the_input_is_not_changed(self):
        config = IDPConfig()
        model = config.extraction.model

        apply_overrides(config, {"extraction.model": LARGE})

        assert config.extraction.model == model

    @pytest.mark.parametrize("overrides", [None, {}])
    def test_no_overrides_return_the_configuration_itself(self, overrides):
        config = IDPConfig()

        assert apply_overrides(config, overrides) is config

    def test_a_key_off_the_list_is_refused_without_its_value(self):
        with pytest.raises(ConfigurationValidationError) as raised:
            apply_overrides(IDPConfig(), {"extraction.system_prompt": "SECRET-TEXT"})

        assert str(raised.value) == (
            "'extraction.system_prompt' is not a setting an override can change"
        )

    def test_a_value_out_of_range_is_refused(self):
        with pytest.raises(ConfigurationValidationError, match="less than or equal"):
            apply_overrides(IDPConfig(), {"extraction.top_p": 4})


class TestAHookOnlyProfile:
    """``model_routing.require_lambda_hook``: every model call goes through a hook."""

    def _config(self):
        return IDPConfig.model_validate(
            {
                "model_routing": {"require_lambda_hook": True},
                "extraction": {
                    "model": "LambdaHook",
                    "model_lambda_hook_arn": (
                        "arn:aws:lambda:us-east-1:111122223333:function:GENAIIDP-m"
                    ),
                },
            }
        )

    def test_a_bedrock_model_is_not_applied(self):
        with pytest.raises(ConfigurationValidationError, match="is hook-only"):
            apply_overrides(self._config(), {"extraction.model": LARGE})

    def test_settings_that_keep_the_hook_are_applied(self):
        applied = apply_overrides(
            self._config(),
            {"extraction.model": "LambdaHook", "extraction.temperature": 0.3},
        )

        assert applied.extraction.temperature == 0.3


class TestTheSchemaModelList:
    _SCHEMA = {
        "properties": {
            "extraction": {
                "properties": {
                    "model": {"type": "string", "enum": [LARGE, "LambdaHook"]},
                    "confidence": {
                        "properties": {"model": {"type": "string", "enum": [LARGE]}}
                    },
                    "temperature": {"type": "number"},
                }
            }
        }
    }

    def test_the_enum_of_the_setting_is_read(self):
        assert schema_model_choices(self._SCHEMA, "extraction.model") == [
            LARGE,
            "LambdaHook",
        ]
        assert schema_model_choices(self._SCHEMA, "extraction.confidence.model") == [
            LARGE
        ]

    @pytest.mark.parametrize(
        "key", ["extraction.temperature", "summarization.model", "extraction.x.y"]
    )
    def test_a_setting_with_no_list_has_none(self, key):
        assert schema_model_choices(self._SCHEMA, key) is None

    def test_an_empty_schema_has_none(self):
        assert schema_model_choices({}, "extraction.model") is None


SMALL = "us.anthropic.claude-haiku-4-5-20251001-v1:0"


class TestTheLoader:
    """``get_config`` applies a run's overrides after the pinned revision loads."""

    @pytest.fixture
    def reads(self, monkeypatch):
        reads = []

        class _Manager:
            def __init__(self, *args, **kwargs):
                pass

            def get_merged_configuration(self, version=None, revision=None):
                reads.append((version, revision))
                return IDPConfig(
                    extraction={
                        "model": SMALL,
                        "system_prompt": "Read the invoice.{# for authors #}",
                    }
                )

        monkeypatch.setattr("idp_common.config.ConfigurationManager", _Manager)
        return reads

    def test_the_overrides_are_applied_to_the_pinned_revision(self, reads):
        from idp_common.config import get_config

        config = get_config(
            as_model=True,
            version="lending",
            revision=4,
            overrides={"extraction.model": LARGE},
        )

        assert reads == [("lending", 4)]
        assert config.extraction.model == LARGE
        # Prompt comments are still stripped from what the step reads.
        assert config.extraction.system_prompt == "Read the invoice."

    def test_the_dict_form_carries_them_too(self, reads):
        from idp_common.config import get_config

        config = get_config(
            version="lending", revision=4, overrides={"extraction.model": LARGE}
        )

        assert config["extraction"]["model"] == LARGE

    @pytest.mark.parametrize("overrides", [None, {}])
    def test_without_overrides_the_revision_is_read_as_it_is(self, reads, overrides):
        from idp_common.config import get_config

        config = get_config(
            as_model=True, version="lending", revision=4, overrides=overrides
        )

        assert config.extraction.model == SMALL

    def test_the_log_names_the_keys_and_not_the_values(self, reads, caplog):
        import logging

        from idp_common.config import get_config

        with caplog.at_level(logging.INFO):
            get_config(
                as_model=True,
                version="lending",
                revision=4,
                overrides={"extraction.model": LARGE, "extraction.top_k": 3},
            )

        logged = [record.getMessage() for record in caplog.records]
        assert (
            "event=config_overrides_applied profile=lending revision=4 "
            "keys=extraction.model,extraction.top_k"
        ) in logged
        assert not [message for message in logged if LARGE in message]

    def test_an_override_that_does_not_apply_fails_the_read(self, reads):
        from idp_common.config import get_config

        with pytest.raises(ConfigurationValidationError, match="extraction.top_p"):
            get_config(
                as_model=True,
                version="lending",
                revision=4,
                overrides={"extraction.top_p": 7},
            )
