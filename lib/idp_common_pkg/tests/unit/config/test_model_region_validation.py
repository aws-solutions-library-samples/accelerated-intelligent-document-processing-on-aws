# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A model ID whose geography prefix the stack's Region cannot call.

A cross-Region inference profile is callable only from its geography's source
Regions, so an ``eu.`` profile in a configuration for a ``us-east-1`` stack fails
every call with ``ValidationException``. ``validate_config(region=...)`` refuses it,
and the configuration save path warns about it. Which prefixes a Region can call is
``regional_models.CALLABLE_GEOGRAPHIES``, the table the deploy-time picklist filter
applies too.
"""

import boto3
import pytest
from moto import mock_aws

from idp_common.config.configuration_manager import ConfigurationManager
from idp_common.config.constants import CONFIG_TYPE_CONFIG
from idp_common.config.merge_utils import validate_config
from idp_common.config.models import IDPConfig
from idp_common.regional_models import (
    CALLABLE_GEOGRAPHIES,
    geography_prefix,
    uncallable_geography,
)

pytestmark = pytest.mark.unit

_CLASSES = [
    {
        "$id": "Invoice",
        "x-aws-idp-document-type": "Invoice",
        "type": "object",
        "properties": {"total": {"type": "string"}},
    }
]


def _config(**sections):
    return {"classes": [dict(c) for c in _CLASSES], **sections}


class TestTheGeographyTable:
    @pytest.mark.parametrize(
        "model_id, region, expected",
        [
            ("eu.amazon.nova-2-lite-v1:0", "us-east-1", "eu."),
            ("us.amazon.nova-2-lite-v1:0", "eu-west-1", "us."),
            ("ca.amazon.nova-lite-v1:0", "us-west-2", "ca."),
            ("apac.amazon.nova-lite-v1:0", "eu-central-1", "apac."),
            ("jp.anthropic.claude-haiku-5-5", "ca-central-1", "jp."),
            ("us-gov.anthropic.claude-sonnet-4-6", "eu-west-1", "us-gov."),
            ("us.amazon.nova-2-lite-v1:0", "us-east-1", None),
            ("us-gov.anthropic.claude-sonnet-4-6", "us-gov-west-1", None),
            # GovCloud is in the us- family, as the picklist filter has it.
            ("us.amazon.nova-2-lite-v1:0", "us-gov-west-1", None),
            ("eu.amazon.nova-2-lite-v1:0", "eu-west-1", None),
            ("us.amazon.nova-2-lite-v1:0", "ca-central-1", None),
            ("ca.amazon.nova-lite-v1:0", "ca-central-1", None),
            ("global.anthropic.claude-sonnet-5", "eu-west-1", None),
            ("global.anthropic.claude-sonnet-5", "us-gov-west-1", None),
            ("amazon.nova-pro-v1:0", "eu-west-1", None),
            # No verdict outside the recorded families, and none with no Region.
            ("eu.amazon.nova-2-lite-v1:0", "ap-southeast-1", None),
            ("us.amazon.nova-2-lite-v1:0", "sa-east-1", None),
            ("eu.amazon.nova-2-lite-v1:0", None, None),
            ("eu.amazon.nova-2-lite-v1:0", "", None),
        ],
    )
    def test_uncallable_geography(self, model_id, region, expected):
        assert uncallable_geography(model_id, region) == expected

    def test_global_and_bare_ids_carry_no_geography(self):
        assert geography_prefix("global.anthropic.claude-sonnet-5") == ""
        assert geography_prefix("amazon.nova-pro-v1:0") == ""
        assert geography_prefix("us-gov.anthropic.x") == "us-gov."

    def test_every_listed_geography_is_a_known_prefix(self):
        """A typo in the table would make a callable prefix look foreign."""
        from idp_common.bedrock.model_utils import REGION_PREFIXES

        for prefixes in CALLABLE_GEOGRAPHIES.values():
            for prefix in prefixes:
                assert prefix.rstrip(".") in REGION_PREFIXES, prefix


class TestValidateConfig:
    def test_a_foreign_geography_is_an_error_for_the_stack_region(self):
        cfg = _config(extraction={"model": "eu.amazon.nova-2-lite-v1:0"})

        result = validate_config(cfg, region="us-east-1")

        assert result["valid"] is False
        (error,) = [e for e in result["errors"] if "cannot be called" in e]
        assert error.startswith("extraction.model names eu.amazon.nova-2-lite-v1:0")
        assert "us-east-1" in error

    def test_the_same_configuration_passes_without_a_region(self):
        cfg = _config(extraction={"model": "eu.amazon.nova-2-lite-v1:0"})

        result = validate_config(cfg)

        assert result["valid"] is True, result["errors"]

    def test_the_same_configuration_passes_in_its_own_geography(self):
        cfg = _config(extraction={"model": "eu.amazon.nova-2-lite-v1:0"})

        result = validate_config(cfg, region="eu-west-1")

        assert result["valid"] is True, result["errors"]

    def test_defaults_the_file_does_not_name_are_not_judged(self):
        """The shipped defaults are ``us.`` ids; an EU stack's are ``eu.``.

        Locally the merge uses the shipped ones, so judging the merged config in
        full would refuse every configuration validated for an EU Region.
        """
        result = validate_config(_config(), region="eu-west-1")

        assert result["valid"] is True, result["errors"]

    @pytest.mark.parametrize(
        "model_id",
        ["global.anthropic.claude-sonnet-5", "us.anthropic.claude-sonnet-5"],
    )
    def test_global_and_matching_ids_pass(self, model_id):
        cfg = _config(extraction={"model": model_id})

        result = validate_config(cfg, region="us-east-1")

        assert result["valid"] is True, result["errors"]

    def test_a_per_class_override_is_judged_too(self):
        classes = [
            dict(
                _CLASSES[0],
                **{"x-aws-idp-extraction-model": "eu.amazon.nova-2-lite-v1:0"},
            )
        ]

        result = validate_config({"classes": classes}, region="us-west-2")

        assert result["valid"] is False
        assert any(
            e.startswith("Class 'Invoice' x-aws-idp-extraction-model names eu.")
            for e in result["errors"]
        ), result["errors"]

    def test_only_the_field_the_file_sets_is_judged(self):
        """A value equal to a shipped default judges that field, not every default.

        ``us.amazon.nova-2-lite-v1:0`` is also the shipped OCR, classification and
        evaluation model. An EU stack's defaults are ``eu.`` ids, so naming those
        fields here would send the author to fix settings the file never wrote.
        """
        cfg = _config(extraction={"model": "us.amazon.nova-2-lite-v1:0"})

        result = validate_config(cfg, region="eu-west-1")

        labels = [e.split(" names ")[0] for e in result["errors"] if "cannot be" in e]
        assert labels == ["extraction.model"], result["errors"]

    def test_model_text_outside_a_model_field_is_not_judged(self):
        classes = [dict(_CLASSES[0], description="like us.amazon.nova-2-lite-v1:0")]
        cfg = {
            "classes": classes,
            "discovery": {"rules": {"description": "us.amazon.nova-2-lite-v1:0"}},
        }

        result = validate_config(cfg, region="eu-west-1")

        assert result["valid"] is True, result["errors"]

    @pytest.mark.parametrize(
        "section",
        [
            {
                "discovery": {
                    "multi_document": {"embedding_model_id": "eu.cohere.embed-v4:0"}
                }
            },
            {
                "classification": {
                    "strategy": "split_then_classify",
                    "split_then_classify": {
                        "section_classification": {
                            "embeddings": {"model": "eu.cohere.embed-v4:0"}
                        }
                    },
                }
            },
        ],
    )
    def test_an_embedding_model_is_judged_too(self, section):
        result = validate_config(_config(**section), region="us-east-1")

        assert any(
            "eu.cohere.embed-v4:0" in e and "cannot be called" in e
            for e in result["errors"]
        ), result["errors"]

    def test_a_field_named_under_a_pre_0_6_key_is_the_files_own(self):
        """``assessment.model`` is migrated to ``extraction.confidence.model``.

        The file is judged in the current format; judged as submitted, its only
        model field would match no current label and escape the check.
        """
        cfg = _config(assessment={"model": "eu.amazon.nova-2-lite-v1:0"})

        result = validate_config(cfg, region="us-east-1")

        labels = [e.split(" names ")[0] for e in result["errors"] if "cannot be" in e]
        assert labels == ["extraction.confidence.model"], result["errors"]

    def test_an_inference_profile_arn_is_judged_by_the_id_it_names(self):
        arn = (
            "arn:aws:bedrock:us-east-1:123456789012:inference-profile/"
            "eu.amazon.nova-2-lite-v1:0"
        )
        cfg = _config(extraction={"model": arn})

        result = validate_config(cfg, region="us-east-1")

        assert any("cannot be called from us-east-1" in e for e in result["errors"])


TABLE = "model-region-config"
BUCKET = "model-region-config-bucket"
PROFILE = "lending"


@pytest.fixture
def manager(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", TABLE)
    monkeypatch.setenv("CONFIGURATION_BUCKET", BUCKET)
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
        mgr = ConfigurationManager()
        mgr.save_configuration(CONFIG_TYPE_CONFIG, IDPConfig(), version="default")
        yield mgr


class TestTheSavePath:
    def test_a_delta_naming_a_foreign_profile_is_saved_with_a_warning(self, manager):
        warnings = []

        manager.handle_update_custom_configuration(
            {"extraction": {"model": "eu.amazon.nova-2-lite-v1:0"}},
            version=PROFILE,
            warnings=warnings,
        )

        saved = manager.get_configuration(CONFIG_TYPE_CONFIG, PROFILE)
        assert saved.extraction.model == "eu.amazon.nova-2-lite-v1:0"
        (warning,) = warnings
        assert warning.startswith("extraction.model names eu.amazon.nova-2-lite-v1:0")
        assert warning.endswith("The configuration was saved.")

    def test_a_new_profile_is_warned_about_too(self, manager):
        warnings = []

        manager.handle_update_custom_configuration(
            {
                "extraction": {"model": "eu.amazon.nova-2-lite-v1:0"},
                "saveAsVersion": True,
            },
            version="new-profile",
            warnings=warnings,
        )

        assert [w for w in warnings if "cannot be called" in w], warnings

    def test_save_as_default_is_warned_about_too(self, manager):
        full = IDPConfig().model_dump(mode="python", exclude={"config_type"})
        full["extraction"]["model"] = "eu.amazon.nova-2-lite-v1:0"
        warnings = []

        manager.handle_update_custom_configuration(
            {**full, "saveAsDefault": True}, version=PROFILE, warnings=warnings
        )

        labels = [w.split(" names ")[0] for w in warnings if "cannot be" in w]
        assert labels == ["extraction.model"], warnings

    def test_a_delta_that_does_not_name_the_strategy_is_judged_by_path(self, manager):
        """The stored profile selects the strategy; the delta sets only its model."""
        manager.handle_update_custom_configuration(
            {"classification": {"strategy": "split_then_classify"}}, version=PROFILE
        )
        warnings = []
        delta = {
            "classification": {
                "split_then_classify": {
                    "splitting": {"llm": {"model": "eu.amazon.nova-2-lite-v1:0"}}
                }
            }
        }

        manager.handle_update_custom_configuration(
            delta, version=PROFILE, warnings=warnings
        )

        labels = [w.split(" names ")[0] for w in warnings if "cannot be" in w]
        assert labels == ["classification.split_then_classify.splitting.llm.model"], (
            warnings
        )

    def test_an_unrelated_save_does_not_repeat_a_stored_finding(self, manager):
        manager.handle_update_custom_configuration(
            {"extraction": {"model": "eu.amazon.nova-2-lite-v1:0"}}, version=PROFILE
        )
        warnings = []

        manager.handle_update_custom_configuration(
            {"notes": "an unrelated change"}, version=PROFILE, warnings=warnings
        )

        assert warnings == []

    def test_a_callable_profile_adds_no_warning(self, manager):
        warnings = []

        manager.handle_update_custom_configuration(
            {"extraction": {"model": "global.anthropic.claude-sonnet-5"}},
            version=PROFILE,
            warnings=warnings,
        )

        assert warnings == []


def test_a_new_profile_on_a_stack_with_no_default_is_warned_about(monkeypatch):
    """The Save as branch taken when no ``default`` profile is stored."""
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", TABLE)
    monkeypatch.setenv("CONFIGURATION_BUCKET", BUCKET)
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
        mgr = ConfigurationManager()
        warnings = []

        mgr.handle_update_custom_configuration(
            {
                "extraction": {"model": "eu.amazon.nova-2-lite-v1:0"},
                "saveAsVersion": True,
            },
            version="new-profile",
            warnings=warnings,
        )

    labels = [w.split(" names ")[0] for w in warnings if "cannot be" in w]
    assert labels == ["extraction.model"], warnings
