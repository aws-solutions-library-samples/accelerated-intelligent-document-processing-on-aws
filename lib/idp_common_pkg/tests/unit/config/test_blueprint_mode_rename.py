# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``use_bda`` is read as ``use_aws_blueprints`` everywhere a configuration enters.

Profiles, revisions and files written before the rename say ``use_bda``. The
case that matters most is a saved *delta*: merged over system defaults that now
say ``use_aws_blueprints: false``, a delta saying ``use_bda: true`` must keep
Blueprint mode. That only holds because the rename is a migration step run on
the delta before the merge (``migrations/blueprint_mode.py``); a rename applied
after the merge would see both keys, let the default win, and silently move the
profile to Pipeline mode.
"""

import pytest

from idp_common.config.flags import blueprint_mode_value, flag_is_true
from idp_common.config.merge_utils import merge_config_with_defaults
from idp_common.config.migrations import migrate_config
from idp_common.config.migrations.blueprint_mode import migrate_blueprint_mode
from idp_common.config.models import IDPConfig


@pytest.mark.unit
class TestTheMigrationStep:
    def test_the_old_key_moves_to_the_new_one(self):
        assert migrate_blueprint_mode({"use_bda": True, "notes": "n"}) == {
            "use_aws_blueprints": True,
            "notes": "n",
        }

    def test_a_stored_string_value_moves_as_it_is(self):
        assert migrate_blueprint_mode({"use_bda": "true"}) == {
            "use_aws_blueprints": "true"
        }

    def test_the_new_key_wins_when_both_are_present(self):
        assert migrate_blueprint_mode(
            {"use_bda": True, "use_aws_blueprints": False}
        ) == {"use_aws_blueprints": False}

    def test_a_disagreement_is_warned_about_and_a_stringified_match_is_not(
        self, caplog
    ):
        with caplog.at_level("WARNING"):
            migrate_blueprint_mode({"use_bda": "true", "use_aws_blueprints": True})
        assert not [r for r in caplog.records if r.levelname == "WARNING"]
        with caplog.at_level("WARNING"):
            migrate_blueprint_mode({"use_bda": True, "use_aws_blueprints": False})
        assert [r for r in caplog.records if r.levelname == "WARNING"]

    def test_it_is_idempotent_and_leaves_other_input_alone(self):
        once = migrate_blueprint_mode({"use_bda": False})
        assert migrate_blueprint_mode(once) == once
        assert migrate_blueprint_mode({"x": 1}) == {"x": 1}
        assert migrate_blueprint_mode(None) is None

    def test_the_input_is_not_mutated(self):
        original = {"use_bda": True}
        migrate_blueprint_mode(original)
        assert original == {"use_bda": True}

    def test_the_full_chain_applies_it_without_restamping(self):
        out = migrate_config({"config_format_version": "0.10", "use_bda": True})
        assert out["use_aws_blueprints"] is True
        assert "use_bda" not in out
        assert out["config_format_version"] == "0.10"


@pytest.mark.unit
class TestEveryEntryPoint:
    @pytest.mark.parametrize("pattern", ["pattern-1", "pattern-2"])
    def test_a_saved_delta_keeps_blueprint_mode_over_the_defaults(self, pattern):
        merged = merge_config_with_defaults({"use_bda": True}, pattern=pattern)
        assert merged["use_aws_blueprints"] is True
        assert "use_bda" not in merged

    def test_a_saved_delta_keeps_pipeline_mode_over_blueprint_defaults(self):
        merged = merge_config_with_defaults({"use_bda": False}, pattern="pattern-1")
        assert merged["use_aws_blueprints"] is False

    def test_the_model_accepts_the_old_key(self):
        assert IDPConfig.model_validate({"use_bda": True}).use_aws_blueprints is True

    def test_the_model_does_not_write_the_old_key_back(self):
        dumped = IDPConfig.model_validate({"use_bda": True}).model_dump()
        assert dumped["use_aws_blueprints"] is True
        assert "use_bda" not in dumped

    def test_the_old_attribute_name_still_reads(self):
        assert IDPConfig(use_aws_blueprints=True).use_bda is True

    @pytest.mark.parametrize(
        "row,expected",
        [
            ({"use_aws_blueprints": "true"}, True),
            ({"use_bda": "true"}, True),
            ({"use_aws_blueprints": "false", "use_bda": "true"}, False),
            ({}, False),
        ],
    )
    def test_a_raw_row_is_read_under_either_name(self, row, expected):
        assert flag_is_true(blueprint_mode_value(row)) is expected


@pytest.mark.unit
class TestTheServiceSetting:
    def test_it_defaults_to_bedrock_data_automation(self):
        assert IDPConfig().blueprint_service == "bedrock-data-automation"

    @pytest.mark.parametrize(
        "given,stored",
        [
            ("textract", "textract-insights"),
            ("Textract_Insights", "textract-insights"),
            ("bda", "bedrock-data-automation"),
            ("", "bedrock-data-automation"),
        ],
    )
    def test_spellings_are_normalized(self, given, stored):
        assert IDPConfig(blueprint_service=given).blueprint_service == stored

    def test_an_unknown_service_is_refused(self):
        with pytest.raises(Exception):
            IDPConfig(blueprint_service="sagemaker")


@pytest.mark.unit
def test_a_configuration_model_is_read_by_its_attribute():
    assert blueprint_mode_value(IDPConfig(use_aws_blueprints=True)) is True
    assert blueprint_mode_value(IDPConfig()) is False
