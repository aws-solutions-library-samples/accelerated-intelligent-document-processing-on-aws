# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The save-time check of the functions a profile's model calls go to."""

import pytest

from idp_common.config.configuration_manager import ConfigurationValidationError
from idp_common.config.hook_function_names import (
    HookFunctionNameError,
    check_hook_function_names,
    check_new_profile_hook_function_names,
    hook_function_name_problems,
    new_profile_hook_function_name_problems,
)
from idp_common.config.models import IDPConfig

pytestmark = pytest.mark.unit

GOOD = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-hook"
BAD = "arn:aws:lambda:us-east-1:123456789012:function:other-hook"


def _with(**sections):
    return IDPConfig(**sections)


class TestProblems:
    def test_the_defaults_have_none(self):
        assert hook_function_name_problems(None, IDPConfig()) == []

    @pytest.mark.parametrize("ref", [BAD, f"{BAD}:PROD", "other-hook", "other:3"])
    def test_a_lambda_hook_without_the_prefix_is_named(self, ref):
        after = _with(summarization={"model_lambda_hook_arn": ref})

        (problem,) = hook_function_name_problems(None, after)

        assert problem.startswith("summarization.model_lambda_hook_arn: ")
        assert "GENAIIDP-" in problem

    @pytest.mark.parametrize("ref", [GOOD, f"{GOOD}:PROD", "GENAIIDP-hook"])
    def test_a_lambda_hook_with_the_prefix_passes(self, ref):
        after = _with(summarization={"model_lambda_hook_arn": ref})

        assert hook_function_name_problems(None, after) == []

    def test_a_lambda_decision_model_without_the_prefix_is_named(self):
        after = _with(extraction={"confidence": {"decision_model": {"endpoint": BAD}}})

        (problem,) = hook_function_name_problems(None, after)

        assert problem.startswith("extraction.confidence.decision_model.endpoint: ")

    def test_a_decision_model_on_another_backend_is_not_checked(self):
        after = _with(
            classification={
                "split_then_classify": {
                    "section_classification": {
                        "decision_model": {
                            "backend": "sagemaker",
                            "endpoint": "my-endpoint",
                        }
                    }
                }
            }
        )

        assert hook_function_name_problems(None, after) == []

    def test_an_unchanged_value_is_not_checked(self):
        before = _with(summarization={"model_lambda_hook_arn": BAD})
        after = _with(summarization={"model_lambda_hook_arn": BAD}, notes="edited")

        assert hook_function_name_problems(before, after) == []

    def test_a_changed_value_is_checked(self):
        before = _with(summarization={"model_lambda_hook_arn": GOOD})
        after = _with(summarization={"model_lambda_hook_arn": BAD})

        assert len(hook_function_name_problems(before, after)) == 1


class TestCheck:
    def test_it_raises_a_validation_error_naming_every_problem(self):
        after = _with(
            summarization={"model_lambda_hook_arn": BAD},
            extraction={"model_lambda_hook_arn": "other"},
        )

        with pytest.raises(HookFunctionNameError) as raised:
            check_hook_function_names(None, after)

        assert isinstance(raised.value, ConfigurationValidationError)
        assert "summarization.model_lambda_hook_arn" in str(raised.value)
        assert "extraction.model_lambda_hook_arn" in str(raised.value)

    def test_it_passes_a_valid_configuration(self):
        check_hook_function_names(
            None, _with(summarization={"model_lambda_hook_arn": GOOD})
        )


class TestNewProfile:
    """A save that creates a profile is checked for every function it names."""

    def test_an_unchanged_value_is_named(self):
        after = _with(summarization={"model_lambda_hook_arn": BAD})

        (problem,) = new_profile_hook_function_name_problems(after)

        assert problem.startswith("summarization.model_lambda_hook_arn: ")

    def test_a_valid_configuration_has_none(self):
        after = _with(summarization={"model_lambda_hook_arn": GOOD})

        assert new_profile_hook_function_name_problems(after) == []
        check_new_profile_hook_function_names("copy", after)

    def test_the_refusal_names_the_profile_the_setting_and_why(self):
        after = _with(extraction={"confidence": {"decision_model": {"endpoint": BAD}}})

        with pytest.raises(HookFunctionNameError) as raised:
            check_new_profile_hook_function_names("copy", after)

        message = str(raised.value)
        assert "'copy' was not created" in message
        assert "copied unchanged" in message
        assert "extraction.confidence.decision_model.endpoint" in message
        assert "GENAIIDP-" in message

    def test_a_value_held_by_a_source_profile_names_it(self):
        after = _with(summarization={"model_lambda_hook_arn": BAD})
        source = _with(summarization={"model_lambda_hook_arn": BAD})
        other = _with(summarization={"model_lambda_hook_arn": GOOD})

        (problem,) = new_profile_hook_function_name_problems(
            after, [("default", source), ("other", other), ("gone", None)]
        )

        assert "unchanged from profile 'default'" in problem
        assert "'other'" not in problem
