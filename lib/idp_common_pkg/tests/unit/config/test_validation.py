# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Tests for configuration validation functions.
"""

from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from idp_common.config.merge_utils import (
    _load_valid_bedrock_models,
    _validate_agentic_openai,
    _validate_max_tokens,
    _validate_model_ids,
    _validate_schema_fields,
    _validate_task_prompt_placeholders,
    validate_config,
)


class TestLoadValidBedrockModels:
    """Test _load_valid_bedrock_models function."""

    def test_loads_models_from_pricing_yaml(self, tmp_path):
        """Test loading models from pricing.yaml."""
        # Create a mock pricing.yaml
        pricing_yaml = tmp_path / "config_library" / "pricing.yaml"
        pricing_yaml.parent.mkdir(parents=True)
        pricing_yaml.write_text(
            yaml.dump(
                {
                    "pricing": [
                        {"name": "bedrock/us.amazon.nova-lite-v1:0"},
                        {"name": "bedrock/us.anthropic.claude-sonnet-4-6"},
                        {"name": "bedrock/eu.amazon.nova-pro-v1:0"},
                        {"name": "other/not-bedrock"},
                    ]
                }
            )
        )

        # Mock __file__ to point to our test location
        with patch("idp_common.config.merge_utils.Path") as mock_path:
            # Simulate being 5 levels deep from tmp_path
            mock_path.return_value.parent.parent.parent.parent.parent = tmp_path
            mock_path.return_value.__truediv__ = Path.__truediv__

            models = _load_valid_bedrock_models()

        # Should include regional models
        assert "us.amazon.nova-lite-v1:0" in models
        assert "us.anthropic.claude-sonnet-4-6" in models
        assert "eu.amazon.nova-pro-v1:0" in models

        # Should include base models (GovCloud format)
        assert "amazon.nova-lite-v1:0" in models
        assert "anthropic.claude-sonnet-4-6" in models
        assert "amazon.nova-pro-v1:0" in models

        # Should include special cases
        assert "LambdaHook" in models

        # Should NOT include non-bedrock entries
        assert "not-bedrock" not in models

    def test_returns_empty_when_file_not_found(self):
        """Test returns empty set when pricing.yaml not found."""
        with (
            patch("idp_common.config.merge_utils.Path") as mock_path,
            patch("idp_common.config.merge_utils.logger") as mock_logger,
        ):
            # Make exists() return False
            mock_path.return_value.parent.parent.parent.parent.parent.__truediv__().return_value.exists.return_value = False

            models = _load_valid_bedrock_models()

        assert models == set()
        mock_logger.warning.assert_called_once()

    def test_handles_malformed_yaml(self, tmp_path):
        """Test handles malformed pricing.yaml gracefully."""
        pricing_yaml = tmp_path / "config_library" / "pricing.yaml"
        pricing_yaml.parent.mkdir(parents=True)
        pricing_yaml.write_text("invalid: yaml: content: [[[")

        with (
            patch("idp_common.config.merge_utils.Path") as mock_path,
            patch("idp_common.config.merge_utils.logger") as mock_logger,
        ):
            mock_path.return_value.parent.parent.parent.parent.parent = tmp_path
            mock_path.return_value.__truediv__ = Path.__truediv__

            models = _load_valid_bedrock_models()

        assert models == set()
        mock_logger.warning.assert_called()


class TestValidateModelIds:
    """Test _validate_model_ids function."""

    def test_valid_model_ids_pass(self):
        """Test that valid model IDs pass validation."""
        valid_models = {
            "us.amazon.nova-lite-v1:0",
            "us.anthropic.claude-sonnet-4-6",
            "LambdaHook",
        }

        config = {
            "ocr": {"model_id": "us.amazon.nova-lite-v1:0"},
            "extraction": {"model": "us.anthropic.claude-sonnet-4-6"},
            "assessment": {"model": "LambdaHook"},
        }

        result = {"valid": True, "errors": [], "warnings": []}

        with patch(
            "idp_common.config.merge_utils._load_valid_bedrock_models",
            return_value=valid_models,
        ):
            _validate_model_ids(config, result)

        assert result["valid"] is True
        assert len(result["errors"]) == 0

    def test_invalid_model_id_fails(self):
        """Test that invalid model IDs fail validation."""
        valid_models = {"us.amazon.nova-lite-v1:0"}

        config = {
            "extraction": {"model": "us.amazon.nova-2-lite-v1:0"}  # Invalid (typo)
        }

        result = {"valid": True, "errors": [], "warnings": []}

        with patch(
            "idp_common.config.merge_utils._load_valid_bedrock_models",
            return_value=valid_models,
        ):
            _validate_model_ids(config, result)

        assert result["valid"] is False
        assert len(result["errors"]) == 1
        assert "extraction.model" in result["errors"][0]
        assert "nova-2-lite" in result["errors"][0]

    def test_skips_validation_when_no_models_loaded(self):
        """Test skips validation when pricing.yaml not available."""
        config = {"extraction": {"model": "any-model-id"}}
        result = {"valid": True, "errors": [], "warnings": []}

        with patch(
            "idp_common.config.merge_utils._load_valid_bedrock_models",
            return_value=set(),
        ):
            _validate_model_ids(config, result)

        # Should skip validation silently
        assert result["valid"] is True
        assert len(result["errors"]) == 0

    def test_validates_all_sections(self):
        """Test validates model IDs in all sections."""
        valid_models = {"valid-model"}

        config = {
            "ocr": {"model_id": "invalid1"},
            "classification": {"model": "invalid2"},
            "extraction": {"model": "invalid3", "confidence": {"model": "invalid4"}},
            "summarization": {"model": "invalid5"},
        }

        result = {"valid": True, "errors": [], "warnings": []}

        with patch(
            "idp_common.config.merge_utils._load_valid_bedrock_models",
            return_value=valid_models,
        ):
            _validate_model_ids(config, result)

        assert result["valid"] is False
        assert len(result["errors"]) == 5

    def test_govcloud_inference_profile_arn_passes(self):
        """A GovCloud inference-profile ARN resolves to its model ID (issue #648).

        GovCloud Bedrock has no bare cross-region model ID path, so every
        GovCloud config names an account-scoped inference-profile ARN.
        """
        valid_models = {"us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0"}
        arn = (
            "arn:aws-us-gov:bedrock:us-gov-west-1:123456789012"
            ":inference-profile/us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0"
        )

        config = {
            "ocr": {"model_id": arn},
            "classification": {"model": arn},
            "extraction": {"model": arn},
            "summarization": {"model": arn},
        }
        result = {"valid": True, "errors": [], "warnings": []}

        with patch(
            "idp_common.config.merge_utils._load_valid_bedrock_models",
            return_value=valid_models,
        ):
            _validate_model_ids(config, result)

        assert result["valid"] is True
        assert result["errors"] == []
        assert result["warnings"] == []

    def test_foundation_model_arn_passes(self):
        """A commercial foundation-model ARN resolves to its model ID."""
        valid_models = {"anthropic.claude-sonnet-4-6"}
        config = {
            "extraction": {
                "model": (
                    "arn:aws:bedrock:us-east-1::foundation-model/"
                    "anthropic.claude-sonnet-4-6"
                )
            }
        }
        result = {"valid": True, "errors": [], "warnings": []}

        with patch(
            "idp_common.config.merge_utils._load_valid_bedrock_models",
            return_value=valid_models,
        ):
            _validate_model_ids(config, result)

        assert result["valid"] is True
        assert result["errors"] == []

    def test_unresolvable_arn_warns_instead_of_failing(self):
        """An opaque profile ARN is unverifiable, not invalid: warn, don't fail."""
        valid_models = {"us.anthropic.claude-sonnet-4-6"}
        config = {
            "extraction": {
                "model": (
                    "arn:aws:bedrock:us-east-1:123456789012"
                    ":application-inference-profile/abc123uuid"
                )
            }
        }
        result = {"valid": True, "errors": [], "warnings": []}

        with patch(
            "idp_common.config.merge_utils._load_valid_bedrock_models",
            return_value=valid_models,
        ):
            _validate_model_ids(config, result)

        assert result["valid"] is True
        assert result["errors"] == []
        assert len(result["warnings"]) == 1
        assert "extraction.model" in result["warnings"][0]

    def test_bare_typo_still_fails_with_arn_support(self):
        """ARN support must not weaken typo detection for bare model IDs."""
        valid_models = {"us.amazon.nova-lite-v1:0"}
        config = {"extraction": {"model": "us.amazon.nova-lyte-v1:0"}}
        result = {"valid": True, "errors": [], "warnings": []}

        with patch(
            "idp_common.config.merge_utils._load_valid_bedrock_models",
            return_value=valid_models,
        ):
            _validate_model_ids(config, result)

        assert result["valid"] is False
        assert len(result["errors"]) == 1


class TestValidateTaskPromptPlaceholders:
    """Test _validate_task_prompt_placeholders function."""

    def test_extraction_requires_document_placeholder(self):
        """Test extraction requires DOCUMENT_TEXT or DOCUMENT_IMAGE."""
        config = {
            "extraction": {
                "task_prompt": "Extract all fields from the document."  # Missing placeholders
            }
        }

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_task_prompt_placeholders(config, result)

        assert result["valid"] is False
        assert len(result["errors"]) == 1
        assert "extraction.task_prompt" in result["errors"][0]
        assert "{DOCUMENT_TEXT}" in result["errors"][0]

    def test_extraction_passes_with_document_text(self):
        """Test extraction passes with DOCUMENT_TEXT placeholder."""
        config = {"extraction": {"task_prompt": "Extract from: {DOCUMENT_TEXT}"}}

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_task_prompt_placeholders(config, result)

        assert result["valid"] is True
        assert len(result["errors"]) == 0

    def test_extraction_passes_with_document_image(self):
        """Test extraction passes with DOCUMENT_IMAGE placeholder."""
        config = {"extraction": {"task_prompt": "Extract from: {DOCUMENT_IMAGE}"}}

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_task_prompt_placeholders(config, result)

        assert result["valid"] is True
        assert len(result["errors"]) == 0

    def test_skips_ocr_when_backend_is_textract(self):
        """Test skips OCR validation when backend is textract."""
        config = {
            "ocr": {
                "backend": "textract",
                "task_prompt": "Missing placeholder",  # Would fail if bedrock
            }
        }

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_task_prompt_placeholders(config, result)

        # Should skip OCR validation for textract
        assert result["valid"] is True
        assert len(result["errors"]) == 0

    def test_validates_ocr_when_backend_is_bedrock(self):
        """Test validates OCR when backend is bedrock."""
        config = {
            "ocr": {
                "backend": "bedrock",
                "task_prompt": "Extract text",  # Missing {DOCUMENT_IMAGE}
            }
        }

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_task_prompt_placeholders(config, result)

        assert result["valid"] is False
        assert len(result["errors"]) == 1
        assert "ocr.task_prompt" in result["errors"][0]

    def test_skips_confidence_when_mode_is_off(self):
        """The confidence prompt is not checked when scoring is off."""
        config = {
            "extraction": {
                "confidence": {"mode": "off", "task_prompt": "Missing placeholders"}
            }
        }

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_task_prompt_placeholders(config, result)

        assert result["valid"] is True
        assert len(result["errors"]) == 0

    def test_validates_confidence_prompt(self):
        """A confidence prompt with no placeholders is refused, at its real path."""
        config = {
            "extraction": {
                "confidence": {"mode": "separate", "task_prompt": "Assess quality"}
            }
        }

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_task_prompt_placeholders(config, result)

        assert result["valid"] is False
        assert len(result["errors"]) == 1
        assert result["errors"][0].startswith("extraction.confidence.task_prompt")

    @pytest.mark.parametrize(
        "prompt, valid",
        [
            ("{DOCUMENT_IMAGE} {OCR_TEXT_CONFIDENCE} {EXTRACTION_RESULTS}", True),
            # Text-only: dropping {DOCUMENT_IMAGE} is the documented way to make
            # the confidence pass text-only, so it must not be refused.
            ("{OCR_TEXT_CONFIDENCE} {EXTRACTION_RESULTS}", True),
            ("{DOCUMENT_TEXT} {EXTRACTION_RESULTS}", True),
            ("{DOCUMENT_IMAGE} {EXTRACTION_RESULTS}", True),
            # The values to score are missing.
            ("{DOCUMENT_IMAGE} {OCR_TEXT_CONFIDENCE} {DOCUMENT_TEXT}", False),
            # Nothing to score them against.
            ("{EXTRACTION_RESULTS}", False),
        ],
    )
    def test_confidence_prompt_requirements(self, prompt, valid):
        """{EXTRACTION_RESULTS} plus at least one document-content placeholder."""
        config = {"extraction": {"confidence": {"task_prompt": prompt}}}

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_task_prompt_placeholders(config, result)

        assert result["valid"] is valid

    def test_skips_disabled_summarization(self):
        """Test skips summarization validation when disabled."""
        config = {
            "summarization": {
                "enabled": False,
                "task_prompt": "Missing placeholders",
            }
        }

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_task_prompt_placeholders(config, result)

        assert result["valid"] is True

    def test_classification_accepts_either_placeholder(self):
        """Test classification accepts either DOCUMENT_TEXT or DOCUMENT_IMAGE."""
        # With DOCUMENT_TEXT
        config = {"classification": {"task_prompt": "Classify: {DOCUMENT_TEXT}"}}

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_task_prompt_placeholders(config, result)
        assert result["valid"] is True

        # With DOCUMENT_IMAGE
        config = {"classification": {"task_prompt": "Classify: {DOCUMENT_IMAGE}"}}

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_task_prompt_placeholders(config, result)
        assert result["valid"] is True

        # With neither
        config = {"classification": {"task_prompt": "Classify this document"}}

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_task_prompt_placeholders(config, result)
        assert result["valid"] is False


class TestValidateClassExtractionPromptPlaceholders:
    """A class's x-aws-idp-extraction-task-prompt gets the extraction.task_prompt
    placeholder rule, judged on the prompt as sent (comments removed), through
    ``validate_config`` so the comment stripping is the real one (#2311)."""

    @staticmethod
    def _config(class_prompt):
        cls = {
            "$id": "Invoice",
            "x-aws-idp-document-type": "Invoice",
            "type": "object",
            "properties": {"total": {"type": "string", "description": "Total"}},
        }
        if class_prompt is not None:
            cls["x-aws-idp-extraction-task-prompt"] = class_prompt
        return {"classes": [cls]}

    @staticmethod
    def _class_errors(result):
        return [e for e in result["errors"] if "x-aws-idp-extraction-task-prompt" in e]

    def test_a_class_prompt_without_a_document_placeholder_is_an_error(self):
        result = validate_config(self._config("Extract the invoice fields."))
        errors = self._class_errors(result)
        assert result["valid"] is False
        assert len(errors) == 1, result["errors"]
        assert "class Invoice" in errors[0]
        assert "{DOCUMENT_TEXT}" in errors[0]

    @pytest.mark.parametrize(
        "prompt",
        ["Extract from {DOCUMENT_TEXT}", "Extract from {DOCUMENT_IMAGE}"],
    )
    def test_a_class_prompt_with_either_placeholder_passes(self, prompt):
        result = validate_config(self._config(prompt))
        assert self._class_errors(result) == []
        assert result["valid"] is True, result["errors"]

    def test_a_placeholder_only_inside_a_comment_does_not_count(self):
        result = validate_config(
            self._config("{# put {DOCUMENT_TEXT} here #}\nExtract the fields.")
        )
        errors = self._class_errors(result)
        assert len(errors) == 1, result["errors"]
        assert "class Invoice" in errors[0]

    def test_a_class_prompt_that_is_only_a_comment_falls_back_and_passes(self):
        # Stripped to empty, the runtime uses the configured prompt instead, which
        # the configured-prompt rule judges.
        result = validate_config(self._config("{# TODO: class prompt #}"))
        assert self._class_errors(result) == []

    def test_a_class_without_a_prompt_is_not_judged(self):
        result = validate_config(self._config(None))
        assert self._class_errors(result) == []
        assert result["valid"] is True, result["errors"]

    def test_each_failing_class_is_named(self):
        config = self._config("No placeholder")
        second = dict(config["classes"][0])
        second["$id"] = "Receipt"
        second["x-aws-idp-document-type"] = "Receipt"
        config["classes"].append(second)
        errors = self._class_errors(validate_config(config))
        assert len(errors) == 2, errors
        assert any("class Invoice" in e for e in errors)
        assert any("class Receipt" in e for e in errors)


class TestValidateSchemaFields:
    """Test _validate_schema_fields function."""

    def test_allows_standard_json_schema_keywords(self):
        """Test allows standard JSON Schema keywords."""
        classes = [
            {
                "properties": {
                    "field1": {
                        "type": "string",
                        "description": "A field",
                        "minLength": 1,
                        "pattern": "^[A-Z]",
                    }
                }
            }
        ]

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_schema_fields(classes, result)

        assert result["valid"] is True
        assert len(result["warnings"]) == 0

    def test_warns_about_data_type_field(self):
        """Test warns about non-standard data_type field."""
        classes = [
            {
                "properties": {
                    "field1": {
                        "type": "string",
                        "data_type": "string",  # Non-standard
                    }
                }
            }
        ]

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_schema_fields(classes, result)

        assert result["valid"] is True
        assert len(result["warnings"]) == 1
        assert "data_type" in result["warnings"][0]

    def test_allows_x_aws_idp_extensions(self):
        """Test allows x-aws-idp-* extension fields."""
        classes = [
            {
                "properties": {
                    "field1": {
                        "type": "string",
                        "x-aws-idp-evaluation-method": "EXACT",
                        "x-aws-idp-confidence-threshold": "0.8",
                    }
                }
            }
        ]

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_schema_fields(classes, result)

        assert result["valid"] is True
        assert len(result["warnings"]) == 0

    def test_recursively_validates_nested_properties(self):
        """Test recursively validates nested properties."""
        classes = [
            {
                "properties": {
                    "nested": {
                        "type": "object",
                        "properties": {
                            "inner": {
                                "type": "string",
                                "data_type": "string",  # Should be caught
                            }
                        },
                    }
                }
            }
        ]

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_schema_fields(classes, result)

        assert result["valid"] is True
        assert len(result["warnings"]) == 1
        assert "data_type" in result["warnings"][0]

    def test_validates_array_items_schemas(self):
        """Test validates schema in array items."""
        classes = [
            {
                "properties": {
                    "list_field": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "item_prop": {
                                    "type": "string",
                                    "data_type": "string",  # Should be caught
                                }
                            },
                        },
                    }
                }
            }
        ]

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_schema_fields(classes, result)

        assert result["valid"] is True
        assert len(result["warnings"]) == 1
        assert "data_type" in result["warnings"][0]


class TestValidateMaxTokens:
    """Test _validate_max_tokens function."""

    def test_valid_max_tokens_pass(self):
        """Test that valid max_tokens pass validation."""
        config = {
            "extraction": {
                "model": "us.amazon.nova-lite-v1:0",
                "max_tokens": 5000,  # Within limit (10,000)
            }
        }

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_max_tokens(config, result)

        assert result["valid"] is True
        assert len(result["errors"]) == 0

    def test_exceeds_nova_limit(self):
        """Test that max_tokens exceeding Nova limit fails.

        (Uses classification — extraction/confidence no longer carry a max_tokens
        knob; their output is always requested at the model maximum.)
        """
        config = {
            "classification": {
                "model": "us.amazon.nova-lite-v1:0",
                "max_tokens": 16000,  # Exceeds limit (10,000)
            }
        }

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_max_tokens(config, result)

        assert result["valid"] is False
        assert len(result["errors"]) == 1
        assert "classification.combined.llm.max_tokens" in result["errors"][0]
        assert "16000" in result["errors"][0]
        assert "10,000" in result["errors"][0]

    def test_exceeds_claude3_limit(self):
        """Test that max_tokens exceeding Claude 3 limit fails."""
        config = {
            "classification": {
                "model": "us.anthropic.claude-3-haiku-20240307-v1:0",
                "max_tokens": 10000,  # Exceeds limit (8,192)
            }
        }

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_max_tokens(config, result)

        assert result["valid"] is False
        assert len(result["errors"]) == 1
        assert "classification.combined.llm.max_tokens" in result["errors"][0]
        assert "10000" in result["errors"][0]
        assert "8,192" in result["errors"][0]

    def test_claude4_allows_64k(self):
        """Test that Claude 4 models allow 64,000 tokens."""
        config = {
            "extraction": {
                "model": "us.anthropic.claude-sonnet-4-20250514-v1:0",
                "max_tokens": 64000,  # At limit (64,000)
            }
        }

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_max_tokens(config, result)

        assert result["valid"] is True
        assert len(result["errors"]) == 0

    def test_claude4_exceeds_limit(self):
        """Test that exceeding Claude 4 limit fails.

        (Uses classification — extraction no longer carries a max_tokens knob.)
        """
        config = {
            "classification": {
                "model": "us.anthropic.claude-sonnet-4-20250514-v1:0",
                "max_tokens": 70000,  # Exceeds limit (64,000)
            }
        }

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_max_tokens(config, result)

        assert result["valid"] is False
        assert len(result["errors"]) == 1
        assert "classification.combined.llm.max_tokens" in result["errors"][0]
        assert "70000" in result["errors"][0]
        assert "64,000" in result["errors"][0]

    def test_validates_all_sections(self):
        """Test validates max_tokens in all sections that still expose the knob.

        extraction + assessment (confidence) no longer carry a max_tokens knob —
        their output is always requested at the model maximum — so only
        classification and summarization are validated here.
        """
        config = {
            "classification": {
                "model": "us.amazon.nova-lite-v1:0",
                "max_tokens": 11000,  # Exceeds 10,000
            },
            "extraction": {
                "model": "us.amazon.nova-lite-v1:0",
                "max_tokens": 12000,  # Ignored — extraction has no max_tokens knob
            },
            "assessment": {
                "enabled": True,
                "model": "us.amazon.nova-lite-v1:0",
                "max_tokens": 13000,  # Ignored — confidence has no max_tokens knob
            },
            "summarization": {
                "enabled": True,
                "model": "us.amazon.nova-lite-v1:0",
                "max_tokens": 14000,  # Exceeds 10,000
            },
        }

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_max_tokens(config, result)

        assert result["valid"] is False
        # Only classification + summarization are checked now.
        assert len(result["errors"]) == 2

    def test_skips_disabled_sections(self):
        """Test skips validation for disabled sections."""
        config = {
            "assessment": {
                "enabled": False,
                "model": "us.amazon.nova-lite-v1:0",
                "max_tokens": 50000,  # Would fail if enabled
            },
            "summarization": {
                "enabled": False,
                "model": "us.amazon.nova-lite-v1:0",
                "max_tokens": 50000,  # Would fail if enabled
            },
        }

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_max_tokens(config, result)

        assert result["valid"] is True
        assert len(result["errors"]) == 0

    def test_skips_missing_model_or_tokens(self):
        """Test skips validation when model or max_tokens is missing."""
        config = {
            "extraction": {
                "model": "us.amazon.nova-lite-v1:0",
                # max_tokens missing
            },
            "classification": {
                # model missing
                "max_tokens": 5000,
            },
        }

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_max_tokens(config, result)

        # Should skip validation silently
        assert result["valid"] is True
        assert len(result["errors"]) == 0

    def test_string_valued_max_tokens_within_limit(self):
        """Config stores numbers as strings (DynamoDB); a stringified numeric
        max_tokens within the model limit must validate cleanly (regression:
        previously raised 'str > int' and silently skipped the guard)."""
        config = {
            "classification": {
                "model": "us.amazon.nova-lite-v1:0",
                "max_tokens": "5000",  # string, within 10,000
            }
        }
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_max_tokens(config, result)
        assert result["valid"] is True
        assert len(result["errors"]) == 0

    def test_string_valued_max_tokens_over_limit_is_caught(self):
        """A stringified numeric max_tokens over the limit must be flagged
        (regression: the str>int TypeError used to be swallowed as a warning,
        letting an over-limit cap slip through)."""
        config = {
            "classification": {
                "model": "us.amazon.nova-lite-v1:0",
                "max_tokens": "99999",  # string, exceeds 10,000
            }
        }
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_max_tokens(config, result)
        assert result["valid"] is False
        assert len(result["errors"]) == 1
        assert "exceeds model limit" in result["errors"][0]

    def test_empty_string_max_tokens_is_skipped(self):
        """An empty-string max_tokens means 'unset' (use the model max), so it
        must be skipped, not treated as 0 or errored."""
        config = {
            "classification": {
                "model": "us.amazon.nova-lite-v1:0",
                "max_tokens": "",  # unset => model max
            },
            "summarization": {
                "enabled": True,
                "model": "us.amazon.nova-lite-v1:0",
                "max_tokens": None,  # unset => model max
            },
        }
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_max_tokens(config, result)
        assert result["valid"] is True
        assert len(result["errors"]) == 0

    def test_nova2_lite_has_64k_limit(self):
        """Nova 2 Lite's model card gives 64K max output, not Nova's 10,000 (#2048).

        (Uses classification — extraction no longer carries a max_tokens knob.)
        """

        def validate(max_tokens):
            config = {
                "classification": {
                    "model": "us.amazon.nova-2-lite-v1:0",
                    "max_tokens": max_tokens,
                }
            }
            result = {"valid": True, "errors": [], "warnings": []}
            _validate_max_tokens(config, result)
            return result

        # Above the first-generation Nova cap, within Nova 2 Lite's.
        assert validate(11000)["valid"] is True
        over = validate(64001)
        assert over["valid"] is False
        assert len(over["errors"]) == 1
        assert "exceeds model limit (64,000)" in over["errors"][0]


class TestValidateAgenticOpenAI:
    """Test _validate_agentic_openai function (OpenAI + agentic incompatibility).

    These call the helper directly with ``agentic`` already resolved, so they cover
    the model predicate only. How ``agentic`` is resolved from ``extraction.mode``
    and ``extraction.agentic.enabled`` is covered through ``validate_config`` in
    ``test_agentic_openai_mode_matrix.py``, and through the ``config-validate`` CLI,
    which reaches it via the SDK, in
    ``lib/idp_cli_pkg/tests/test_config_validate_agentic_openai.py``.
    """

    def test_openai_with_agentic_errors(self):
        """OpenAI model + agentic.enabled=true is a hard validation error."""
        config = {
            "extraction": {
                "model": "openai.gpt-5.4",
                "agentic": {"enabled": True},
            }
        }
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_agentic_openai(
            config, result, agentic=True, escalates=False, escalation_model=None
        )

        # Hard error — surfaced at config time, not a silent runtime fallback.
        assert result["valid"] is False
        assert len(result["errors"]) == 1
        assert "agentic" in result["errors"][0].lower()
        assert "openai.gpt-5.4" in result["errors"][0]

    def test_gpt_5_6_variant_with_agentic_errors(self):
        """GPT-5.6 suffixed IDs are also rejected for agentic extraction."""
        config = {
            "extraction": {
                "model": "openai.gpt-5.6-terra",
                "agentic": {"enabled": True},
            }
        }
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_agentic_openai(
            config, result, agentic=True, escalates=False, escalation_model=None
        )

        assert result["valid"] is False
        assert "openai.gpt-5.6-terra" in result["errors"][0]

    def test_openai_without_agentic_ok(self):
        """OpenAI model with agentic disabled is fine."""
        config = {
            "extraction": {
                "model": "openai.gpt-5.4",
                "agentic": {"enabled": False},
            }
        }
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_agentic_openai(
            config, result, agentic=False, escalates=False, escalation_model=None
        )

        assert result["valid"] is True
        assert result["errors"] == []

    def test_non_openai_with_agentic_ok(self):
        """Non-OpenAI model + agentic is the normal supported case."""
        config = {
            "extraction": {
                "model": "us.anthropic.claude-opus-4-8",
                "agentic": {"enabled": True},
            }
        }
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_agentic_openai(
            config, result, agentic=True, escalates=False, escalation_model=None
        )

        assert result["valid"] is True
        assert result["errors"] == []

    def test_per_class_openai_override_with_agentic_errors(self):
        """A per-class OpenAI extraction override + agentic is a hard error."""
        config = {
            "extraction": {
                "model": "us.anthropic.claude-opus-4-8",
                "agentic": {"enabled": True},
            },
            "classes": [
                {
                    "x-aws-idp-document-type": "invoice",
                    "x-aws-idp-extraction-model": "openai.gpt-5.5",
                }
            ],
        }
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_agentic_openai(
            config, result, agentic=True, escalates=False, escalation_model=None
        )

        assert result["valid"] is False
        assert len(result["errors"]) == 1
        assert "invoice" in result["errors"][0]
        assert "openai.gpt-5.5" in result["errors"][0]

    def test_grok_with_agentic_extraction_is_allowed(self):
        """The deliberate difference from GPT-5.x: Grok DOES reach Converse and
        accepts a toolConfig (verified live with all three toolChoice modes), so
        agentic/advanced extraction is supported. Guards against someone later
        broadening this validator to reject all third-party models.
        """
        config = {
            "extraction": {
                "model": "us.xai.grok-4.6",
                "agentic": {"enabled": True},
            }
        }
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_agentic_openai(
            config, result, agentic=True, escalates=False, escalation_model=None
        )
        assert result["valid"] is True
        assert result["errors"] == []

    @pytest.mark.parametrize(
        "model_id", ["us.openai.gpt-6-astra", "global.openai.gpt-6-astra"]
    )
    def test_astra_with_agentic_extraction_is_allowed(self, model_id):
        """GPT-6 Astra is an OpenAI model that DOES reach Converse and emits
        toolUse under a forced toolChoice (verified live), so agentic/advanced
        extraction is supported for it. This gate is about the mantle ROUTE, not
        the vendor — pinned here because "openai" in the model ID makes the
        opposite assumption very easy to make.
        """
        config = {
            "extraction": {
                "model": model_id,
                "agentic": {"enabled": True},
            }
        }
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_agentic_openai(
            config, result, agentic=True, escalates=False, escalation_model=None
        )
        assert result["valid"] is True
        assert result["errors"] == []

    def test_astra_per_class_override_with_agentic_is_allowed(self):
        """Same rule on the per-class override path."""
        config = {
            "extraction": {"agentic": {"enabled": True}},
            "classes": [
                {
                    "x-aws-idp-document-type": "invoice",
                    "x-aws-idp-extraction-model": "us.openai.gpt-6-astra",
                }
            ],
        }
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_agentic_openai(
            config, result, agentic=True, escalates=False, escalation_model=None
        )
        assert result["valid"] is True
        assert result["errors"] == []


class TestValidateDiscoveryOpenAI:
    """Test _validate_discovery_openai (OpenAI unsupported for discovery)."""

    def test_without_ground_truth_openai_errors(self):
        from idp_common.config.merge_utils import _validate_discovery_openai

        config = {"discovery": {"without_ground_truth": {"model_id": "openai.gpt-5.4"}}}
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_discovery_openai(config, result)
        assert result["valid"] is False
        assert len(result["errors"]) == 1
        assert "discovery.without_ground_truth.model_id" in result["errors"][0]

    def test_rules_openai_errors(self):
        from idp_common.config.merge_utils import _validate_discovery_openai

        config = {"discovery": {"rules": {"model": "openai.gpt-5.5"}}}
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_discovery_openai(config, result)
        assert result["valid"] is False
        assert "discovery.rules.model" in result["errors"][0]

    @pytest.mark.parametrize(
        ("section", "field"),
        [
            ("without_ground_truth", "model_id"),
            ("with_ground_truth", "model_id"),
            ("auto_split", "model_id"),
            ("rules", "model"),
        ],
    )
    def test_grok_discovery_errors(self, section, field):
        """xAI Grok rejects Converse ``document`` blocks, so it is invalid for
        every discovery section even though it is a valid Converse model."""
        from idp_common.config.merge_utils import _validate_discovery_openai

        config = {"discovery": {section: {field: "us.xai.grok-4.6"}}}
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_discovery_openai(config, result)
        assert result["valid"] is False
        assert f"discovery.{section}.{field}" in result["errors"][0]
        assert "us.xai.grok-4.6" in result["errors"][0]

    @pytest.mark.parametrize(
        ("section", "field"),
        [
            ("without_ground_truth", "model_id"),
            ("with_ground_truth", "model_id"),
            ("auto_split", "model_id"),
            ("rules", "model"),
        ],
    )
    def test_astra_discovery_errors(self, section, field):
        """GPT-6 Astra rejects Converse ``document`` blocks ("This model doesn't
        support the document field for user messages"), so it is invalid for every
        discovery section even though it IS valid for agentic extraction."""
        from idp_common.config.merge_utils import _validate_discovery_openai

        config = {"discovery": {section: {field: "us.openai.gpt-6-astra"}}}
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_discovery_openai(config, result)
        assert result["valid"] is False
        assert f"discovery.{section}.{field}" in result["errors"][0]
        assert "us.openai.gpt-6-astra" in result["errors"][0]

    def test_gpt_5_6_variant_discovery_errors(self):
        from idp_common.config.merge_utils import _validate_discovery_openai

        config = {
            "discovery": {"without_ground_truth": {"model_id": "openai.gpt-5.6-luna"}}
        }
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_discovery_openai(config, result)
        assert result["valid"] is False
        assert "discovery.without_ground_truth.model_id" in result["errors"][0]

    def test_non_openai_discovery_ok(self):
        from idp_common.config.merge_utils import _validate_discovery_openai

        config = {
            "discovery": {
                "without_ground_truth": {"model_id": "us.amazon.nova-pro-v1:0"},
                "with_ground_truth": {"model_id": "us.anthropic.claude-opus-4-8"},
                "auto_split": {"model_id": "us.amazon.nova-pro-v1:0"},
                "rules": {"model": "us.anthropic.claude-opus-4-8"},
            }
        }
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_discovery_openai(config, result)
        assert result["valid"] is True
        assert result["errors"] == []


class TestValidateMultiDocDiscoveryForcedTool:
    """Cluster analysis is the one path that forces a tool call, indirectly.

    ``discovery_agent`` asks Strands for structured output. Strands sends
    ``toolChoice: auto`` first and, when the model answers in prose rather than
    calling the tool, retries with ``toolChoice: {"any": {}}`` — which Claude Opus 5.5
    rejects with a 400.

    That is a config-time error rather than a runtime fallback for two reasons, and
    both are the point of this class. It is **intermittent by construction**: whether
    a cluster needs the forced retry depends on how the model chose to answer, so the
    model appears to work and then loses one cluster. And there is **nothing to fall
    back to** — unlike extraction's forced tool, which has a prose schema behind it,
    structured output *is* the interface here.
    """

    @staticmethod
    def _check(model_id):
        from idp_common.config.merge_utils import (
            _validate_multi_doc_discovery_forced_tool,
        )

        config = {"discovery": {"multi_document": {"analysis_model_id": model_id}}}
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_multi_doc_discovery_forced_tool(config, result)
        return result

    @pytest.mark.parametrize(
        "model_id",
        [
            "us.anthropic.claude-opus-5-5",
            "us.anthropic.claude-opus-5-5:1m",
            "eu.anthropic.claude-opus-5-5",
            "global.anthropic.claude-opus-5-5",
            "us-gov.anthropic.claude-opus-5-5",
            "arn:aws:bedrock:us-west-2:123456789012:inference-profile/"
            "us.anthropic.claude-opus-5-5",
            # Claude Sonnet 5.6 and Opus 5.6 reject forcing as well (measured live,
            # us-east-1, 2026-12-21).
            "us.anthropic.claude-sonnet-5-6",
            "global.anthropic.claude-sonnet-5-6",
            "us.anthropic.claude-opus-5-6",
            "global.anthropic.claude-opus-5-6",
        ],
    )
    def test_a_model_that_rejects_forcing_is_refused(self, model_id):
        result = self._check(model_id)
        assert result["valid"] is False
        assert len(result["errors"]) == 1
        message = result["errors"][0]
        # The message must name the key, the model and what to do — a bare "not
        # supported" leaves the operator to guess which of several model settings
        # is at fault.
        assert "discovery.multi_document.analysis_model_id" in message
        assert model_id in message
        assert "forced" in message.lower()

    @pytest.mark.parametrize(
        "model_id",
        [
            "us.anthropic.claude-sonnet-4-6",  # the shipped default
            "us.anthropic.claude-opus-5",
            "us.anthropic.claude-opus-5:1m",
            "us.anthropic.claude-sonnet-5",
            "us.amazon.nova-pro-v1:0",
            "us-gov.anthropic.claude-opus-5",
        ],
    )
    def test_every_other_offered_model_is_accepted(self, model_id):
        """Non-vacuity. A validator that refused everything would pass the test
        above while making multi-document discovery unusable."""
        result = self._check(model_id)
        assert result["valid"] is True
        assert result["errors"] == []

    @pytest.mark.parametrize(
        "config",
        [
            {},
            {"discovery": {}},
            {"discovery": {"multi_document": {}}},
            {"discovery": None},
            {"discovery": {"multi_document": None}},
            {"discovery": {"multi_document": {"analysis_model_id": None}}},
        ],
    )
    def test_a_config_that_names_no_model_is_not_an_error(self, config):
        """The key is optional and the section may be absent entirely; refusing an
        absent value would fail every config that does not use multi-doc discovery."""
        from idp_common.config.merge_utils import (
            _validate_multi_doc_discovery_forced_tool,
        )

        result = {"valid": True, "errors": [], "warnings": []}
        _validate_multi_doc_discovery_forced_tool(config, result)
        assert result["valid"] is True
        assert result["errors"] == []

    def test_it_runs_from_validate_config(self):
        """A validator nothing calls is the failure this whole class is about — the
        model reaches the agent regardless and fails at inference."""
        from idp_common.config.merge_utils import validate_config

        result = validate_config(
            {
                "discovery": {
                    "multi_document": {
                        "analysis_model_id": "us.anthropic.claude-opus-5-5"
                    }
                }
            }
        )
        assert result["valid"] is False
        assert any(
            "analysis_model_id" in e and "forced" in e.lower() for e in result["errors"]
        ), result["errors"]

    def test_the_picklist_does_not_offer_it_either(self):
        """Belt and braces, in the other direction: the config-time refusal above is
        for a hand-written config, and the enum is what a UI user sees. Both have to
        agree, or the UI offers a model the backend then refuses."""
        import pathlib

        root = pathlib.Path(__file__).resolve().parents[5]
        text = (root / "patterns" / "unified" / "template.yaml").read_text()
        # Read the enum out of the template rather than restating it: the point is
        # what the deployed ConfigSchema offers. The `in text` assertion first, so a
        # template that stopped mentioning the model at all fails here rather than
        # passing the real check vacuously.
        assert "claude-opus-5-5" in text, "the model is not in this template at all"
        block = text[text.index("analysis_model_id:") :]
        enum_block = block[: block.index("order: 1")]
        assert "claude-opus-5-5" not in enum_block, (
            "Claude Opus 5.5 is offered in the multi-document discovery "
            "analysis_model_id picklist, but the validator refuses it — the UI would "
            "offer a model the backend rejects."
        )
        for model in ("claude-sonnet-5-6", "claude-opus-5-6"):
            assert model in text, f"{model} is not in this template at all"
            assert model not in enum_block, (
                f"{model} is offered in the analysis_model_id picklist, but the "
                "validator refuses it."
            )


def _split_then_classify(**overrides):
    """A nested (0.9) split-then-classify block."""
    section = {
        "model": "us.amazon.nova-lite-v1:0",
        "task_prompt": "{CLASS_NAMES_AND_DESCRIPTIONS} {DOCUMENT_TEXT}",
    }
    splitting = {
        "model": "us.amazon.nova-lite-v1:0",
        "granularity": "page",
        "page": {"task_prompt": "boundaries {DOCUMENT_IMAGE}"},
    }
    section.update(overrides.pop("section", {}))
    splitting.update(overrides.pop("splitting", {}))
    return {
        "classification": {
            "strategy": "split_then_classify",
            "combined": overrides.pop("combined", {}),
            "split_then_classify": {
                "splitting": {"llm": splitting},
                "section_classification": {"llm": section},
            },
        }
    }


class TestNestedClassificationIsValidated:
    """Each classification setting lives inside its call (format 0.9). A
    validator that read `classification.model` would find nothing and pass
    everything, so these assert each call the active strategy makes is checked
    — and only those."""

    def test_each_split_then_classify_model_is_checked_by_its_path(self):
        config = _split_then_classify(section={"model": "not-a-model"})
        result = {"valid": True, "errors": [], "warnings": []}
        with patch(
            "idp_common.config.merge_utils._load_valid_bedrock_models",
            return_value={"us.amazon.nova-lite-v1:0"},
        ):
            _validate_model_ids(config, result)
        assert result["valid"] is False
        assert len(result["errors"]) == 1
        assert result["errors"][0].startswith(
            "classification.split_then_classify.section_classification.llm.model"
        )

    def test_the_inactive_strategy_is_not_checked(self):
        """A model the selected strategy never calls cannot fail a document, so
        it must not block saving an unrelated edit."""
        config = _split_then_classify(combined={"llm": {"model": "not-a-model"}})
        result = {"valid": True, "errors": [], "warnings": []}
        with patch(
            "idp_common.config.merge_utils._load_valid_bedrock_models",
            return_value={"us.amazon.nova-lite-v1:0"},
        ):
            _validate_model_ids(config, result)
        assert result == {"valid": True, "errors": [], "warnings": []}

    def test_a_splitting_max_tokens_over_the_limit_is_caught(self):
        config = _split_then_classify(splitting={"max_tokens": 50000})
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_max_tokens(config, result)
        assert result["valid"] is False
        assert result["errors"][0].startswith(
            "classification.split_then_classify.splitting.llm.max_tokens (50000)"
        )

    def test_a_splitting_prompt_with_no_content_placeholder_is_refused(self):
        config = _split_then_classify(splitting={"page": {"task_prompt": "no content"}})
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_task_prompt_placeholders(config, result)
        assert result["valid"] is False
        assert result["errors"][0].startswith(
            "classification.split_then_classify.splitting.llm.page.task_prompt must include"
        )

    def test_the_combined_packet_prompt_is_the_one_checked_at_packet_granularity(
        self,
    ):
        config = {
            "classification": {
                "strategy": "combined",
                "combined": {
                    "granularity": "packet",
                    "page": {"task_prompt": "page {DOCUMENT_TEXT}"},
                    "packet": {"task_prompt": "packet, no content"},
                },
            }
        }
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_task_prompt_placeholders(config, result)
        assert result["valid"] is False
        assert result["errors"][0].startswith(
            "classification.combined.packet.task_prompt must include"
        )

    def test_a_flat_block_is_still_checked(self):
        """A caller handing over an unmigrated block gets it checked, not
        skipped: the flat model is what every call inherited."""
        result = {"valid": True, "errors": [], "warnings": []}
        with patch(
            "idp_common.config.merge_utils._load_valid_bedrock_models",
            return_value={"us.amazon.nova-lite-v1:0"},
        ):
            _validate_model_ids({"classification": {"model": "bad"}}, result)
        assert [e.split(" ")[0] for e in result["errors"]] == [
            "classification.combined.llm.model"
        ]


class TestValidateReportsTheClassificationConversion:
    """A pre-0.9 file validates, and the user is told it was converted."""

    def test_a_flat_file_is_reported_as_converted(self):
        from idp_common.config.merge_utils import validate_config

        result = validate_config(
            {"classification": {"model": "us.amazon.nova-lite-v1:0"}, "classes": []}
        )
        notices = [w for w in result["warnings"] if "pre-0.9 flat layout" in w]
        assert notices and "model" in notices[0]

    def test_a_page_limit_with_splitting_is_called_out(self):
        from idp_common.config.merge_utils import validate_config

        result = validate_config(
            {
                "classification": {
                    "maxPagesForClassification": "2",
                    "sectionSplitting": "llm_determined",
                },
                "classes": [],
            }
        )
        assert any("one section per document" in w for w in result["warnings"])

    def test_a_nested_file_gets_no_conversion_notice(self):
        from idp_common.config.merge_utils import validate_config

        result = validate_config(
            {"classification": {"combined": {"granularity": "page"}}, "classes": []}
        )
        assert not any("flat layout" in w for w in result["warnings"])


@pytest.mark.unit
class TestTheClassificationPlaceholderRuleReadsTheModality:
    """`modality` and the prompt placeholders decide the same thing together.

    The rule was written before per-call `modality` existed and asks only about the
    prompt, so it reported an error for a configuration that works: `modality.images:
    true` adds an image placeholder to a prompt that has none and
    `modality.text: true` does the same for text, and the service logs the
    normalisation. The result was `idp-cli config-validate` refusing a configuration
    the editor saves without comment and the service runs exactly as intended.

    It also put the rule at odds with `ClassificationModalityConfig`'s own docstring,
    which described such a prompt as legitimate. Both now say the same thing: what is
    refused is a call that is sent **nothing**.
    """

    PROMPTLESS = "Classify this using {CLASS_NAMES_AND_DESCRIPTIONS} alone."

    def _validate(self, llm):
        config = {
            "classification": {
                "strategy": "combined",
                "combined": {"page": {"task_prompt": self.PROMPTLESS}, "llm": llm},
            }
        }
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_task_prompt_placeholders(config, result)
        return result

    def test_neither_placeholder_and_no_modality_is_still_an_error(self):
        """The control. With both flags unset the flags are inferred FROM the
        prompt, so this call really is sent nothing."""
        result = self._validate({})
        assert result["valid"] is False
        assert "classification.combined.page.task_prompt" in result["errors"][0]

    @pytest.mark.parametrize("flag", ["text", "images"])
    @pytest.mark.parametrize("value", [True, "true", "on", "1", "yes"])
    def test_an_explicit_flag_sends_the_content_the_prompt_does_not_ask_for(
        self, flag, value
    ):
        result = self._validate({"modality": {flag: value}})
        assert result["valid"] is True, result["errors"]

    @pytest.mark.parametrize("value", [False, "false", "", None])
    def test_a_flag_that_is_off_or_unset_does_not_rescue_the_prompt(self, value):
        """Empty means "infer from the prompt", which is the case the rule is about,
        and `false` is an explicit refusal of that content."""
        result = self._validate({"modality": {"text": value, "images": value}})
        assert result["valid"] is False

    def test_a_prompt_with_one_placeholder_was_never_the_problem(self):
        """Deleting one placeholder is the documented way to get a single modality."""
        config = {
            "classification": {
                "strategy": "combined",
                "combined": {
                    "page": {"task_prompt": "Classify: {DOCUMENT_TEXT}"},
                    "llm": {},
                },
            }
        }
        result = {"valid": True, "errors": [], "warnings": []}
        _validate_task_prompt_placeholders(config, result)
        assert result["valid"] is True, result["errors"]


class TestConfidencePromptThroughValidateConfig:
    """The confidence-prompt check as ``idp-cli config-validate`` runs it.

    ``validate_config`` merges with the system defaults (running the migration
    chain) and checks the merged result, so these drive it end to end rather than
    handing the validator a hand-built dict.
    """

    @staticmethod
    def _errors(config):
        result = validate_config(config)
        return result["valid"], [
            e for e in result["errors"] if "confidence.task_prompt" in e
        ]

    def test_refuses_a_confidence_prompt_missing_its_placeholders(self):
        valid, errors = self._errors(
            {"extraction": {"confidence": {"task_prompt": "Score these fields."}}}
        )
        assert valid is False
        assert len(errors) == 1
        assert errors[0].startswith("extraction.confidence.task_prompt")

    def test_refuses_a_prompt_missing_only_extraction_results(self):
        valid, errors = self._errors(
            {
                "extraction": {
                    "confidence": {
                        "task_prompt": "{DOCUMENT_IMAGE} {OCR_TEXT_CONFIDENCE}"
                    }
                }
            }
        )
        assert valid is False
        assert len(errors) == 1

    def test_accepts_a_text_only_confidence_prompt(self):
        valid, errors = self._errors(
            {
                "extraction": {
                    "confidence": {
                        "task_prompt": "{OCR_TEXT_CONFIDENCE}\n{EXTRACTION_RESULTS}"
                    }
                }
            }
        )
        assert errors == []

    @pytest.mark.parametrize(
        "confidence", [{"mode": "off"}, {"enabled": False}], ids=["mode", "legacy"]
    )
    def test_skipped_when_confidence_is_off(self, confidence):
        valid, errors = self._errors(
            {"extraction": {"confidence": {**confidence, "task_prompt": "nothing"}}}
        )
        assert errors == []

    def test_still_checked_in_integrated_mode(self):
        # Simple extraction scores a class with list fields in the separate pass
        # even in integrated mode, so the prompt can still be sent.
        valid, errors = self._errors(
            {"extraction": {"confidence": {"mode": "integrated", "task_prompt": "x"}}}
        )
        assert len(errors) == 1

    def test_a_pre_06_assessment_prompt_is_checked_after_migration(self):
        # The migration moves `assessment` under `extraction.confidence`, which
        # is why the validator reads only the current path.
        result = validate_config({"assessment": {"task_prompt": "Score these."}})
        assert "assessment" not in result["merged_config"]
        assert any(
            e.startswith("extraction.confidence.task_prompt") for e in result["errors"]
        )

    def test_the_default_confidence_prompt_passes(self):
        valid, errors = self._errors({})
        assert errors == []


_UNIFIED_PRESETS = sorted(
    (Path(__file__).resolve().parents[5] / "config_library" / "unified").glob(
        "*/*.yaml"
    )
)


def test_the_preset_glob_finds_presets():
    """An empty glob would make the parametrised preset test below collect nothing."""
    assert len(_UNIFIED_PRESETS) > 1


@pytest.mark.parametrize(
    "preset",
    _UNIFIED_PRESETS,
    ids=[f"{p.parent.name}/{p.name}" for p in _UNIFIED_PRESETS],
)
def test_shipped_presets_pass_the_prompt_placeholder_check(preset):
    """Every shipped preset's prompts satisfy the placeholder rules."""
    config = yaml.safe_load(preset.read_text())
    if not isinstance(config, dict):
        pytest.skip("not a configuration document")
    result = validate_config(config)
    assert [e for e in result["errors"] if "task_prompt" in e] == []


def _default_confidence_prompt() -> str:
    from idp_common.config.merge_utils import load_system_defaults

    return load_system_defaults("pattern-2")["extraction"]["confidence"]["task_prompt"]


def _confidence_pass_refuses(merged: dict) -> bool:
    """Whether the separate confidence pass refuses this configuration's prompt.

    Answered by the runtime, not restated: ``AssessmentService`` built from the
    merged configuration, the prompt it selects, and its own content builder,
    which raises on a placeholder it cannot place.
    """
    from idp_common.assessment.service import AssessmentService
    from idp_common.extraction.prompt_assembly import select_confidence_task_prompt

    service = AssessmentService(region="us-east-1", config=merged)
    prompt = select_confidence_task_prompt(service.config.extraction)
    if not prompt:
        # AssessmentService's own guard, ahead of the builder: it raises
        # "Assessment task_prompt is required" (pinned in the test below).
        return True
    try:
        service._build_content_with_or_without_image_placeholder(
            prompt, "text", "cls", "attrs", "{}", "", None
        )
    except ValueError:
        return True
    return False


_IMAGE = "{DOCUMENT_IMAGE}"
_DOUBLE_IMAGE_CASES = {
    # name: (confidence block, geometry block, refused)
    "shipped": ({}, {}, False),
    "image twice": ({"task_prompt": "<p>\n" + _IMAGE}, {}, True),
    "image three times": ({"task_prompt": "<p>\n" + _IMAGE + _IMAGE}, {}, True),
    "text only": (
        {"task_prompt": "{OCR_TEXT_CONFIDENCE}\n{EXTRACTION_RESULTS}"},
        {},
        False,
    ),
    "second image only in a comment": (
        {"task_prompt": "<p>\n{# " + _IMAGE + " #}"},
        {},
        False,
    ),
    "second image from the bbox block": (
        {},
        {"mode": "llm", "task_prompt_bbox": "Boxes for " + _IMAGE},
        True,
    ),
    "bbox block not sent in ocr_only": (
        {},
        {"mode": "ocr_only", "task_prompt_bbox": "Boxes for " + _IMAGE},
        False,
    ),
    "confidence off": ({"mode": "off", "task_prompt": "<p>\n" + _IMAGE}, {}, None),
}


class TestConfidencePromptAsTheRuntimeSendsIt:
    """``validate_config`` refuses exactly the confidence prompts the pass refuses.

    Each case's expectation is checked against the runtime first
    (``_confidence_pass_refuses``), so the table cannot drift from what
    ``AssessmentService`` actually does.
    """

    @staticmethod
    def _config(confidence: dict, geometry: dict) -> dict:
        confidence = {
            k: v.replace("<p>", _default_confidence_prompt())
            if isinstance(v, str)
            else v
            for k, v in confidence.items()
        }
        extraction: dict = {}
        if confidence:
            extraction["confidence"] = confidence
        if geometry:
            extraction["geometry"] = geometry
        return {"extraction": extraction} if extraction else {}

    @pytest.mark.parametrize(
        "confidence,geometry,refused",
        list(_DOUBLE_IMAGE_CASES.values()),
        ids=list(_DOUBLE_IMAGE_CASES),
    )
    def test_document_image_placeholder(self, confidence, geometry, refused):
        result = validate_config(self._config(confidence, geometry))
        errors = [e for e in result["errors"] if "DOCUMENT_IMAGE placeholder" in e]
        if refused is None:
            # The pass never runs, so its prompt is not judged.
            assert errors == []
            return
        assert _confidence_pass_refuses(result["merged_config"]) is refused
        assert bool(errors) is refused
        assert result["valid"] is not refused
        if refused:
            assert errors[0].startswith("extraction.confidence.task_prompt")

    def test_the_cases_include_both_verdicts(self):
        verdicts = {refused for _, _, refused in _DOUBLE_IMAGE_CASES.values()}
        assert {True, False} <= verdicts


_EMPTY_PROMPT_CASES = {
    "empty": ({"task_prompt": ""}, {}, True),
    "comment only": ({"task_prompt": "{# nothing #}"}, {}, True),
    "empty with llm geometry": ({"task_prompt": ""}, {"mode": "llm"}, True),
    "absent uses the default": ({}, {}, False),
    "empty in integrated mode": (
        {"mode": "integrated", "task_prompt": ""},
        {},
        True,
    ),
    "empty with confidence off": ({"mode": "off", "task_prompt": ""}, {}, None),
}


class TestEmptyConfidencePrompt:
    """An explicit empty confidence prompt is refused, as the pass refuses it.

    Consistent with LLM evaluation's empty prompts: an empty value is refused and
    an absent one uses the shipped prompt. Whitespace-only is not covered here; the
    placeholder check already refuses it.
    """

    @pytest.mark.parametrize(
        "confidence,geometry,refused",
        list(_EMPTY_PROMPT_CASES.values()),
        ids=list(_EMPTY_PROMPT_CASES),
    )
    def test_empty_prompt(self, confidence, geometry, refused):
        extraction: dict = {}
        if confidence:
            extraction["confidence"] = confidence
        if geometry:
            extraction["geometry"] = geometry
        result = validate_config({"extraction": extraction} if extraction else {})
        errors = [e for e in result["errors"] if " is empty" in e]
        if refused is None:
            assert errors == []
            return
        assert _confidence_pass_refuses(result["merged_config"]) is refused
        assert bool(errors) is refused
        assert result["valid"] is not refused
        if refused:
            assert errors[0].startswith("extraction.confidence.task_prompt")

    def test_the_service_refuses_an_empty_prompt(self):
        """The runtime guard ``_confidence_pass_refuses`` relies on for this case."""
        import inspect

        from idp_common.assessment.service import AssessmentService

        source = inspect.getsource(AssessmentService)
        assert "if not prompt_template:" in source
        assert "Assessment task_prompt is required" in source

    def test_whitespace_is_left_to_the_placeholder_check(self):
        result = validate_config({"extraction": {"confidence": {"task_prompt": "  "}}})
        assert result["valid"] is False
        assert not any(" is empty" in e for e in result["errors"])
        assert any("must include {EXTRACTION_RESULTS}" in e for e in result["errors"])
