# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The hook-only backstop in ``create_strands_bedrock_model`` (#2611).

While the active configuration profile is hook-only, no Strands agent may build a
Bedrock model, whichever feature asked for it. Off, the factory builds the model
exactly as before. The active-profile reading is patched, so nothing reaches AWS,
and ``BedrockModel`` is replaced so no model client is ever constructed.
"""

from unittest.mock import patch

import pytest

from idp_common.agents.common import strands_bedrock_model as factory
from idp_common.config import hook_only

ACTIVE = "idp_common.config.hook_only.active_profile_requires_lambda_hook"


@pytest.fixture(autouse=True)
def _fresh_cache():
    hook_only.reset_cache()
    yield
    hook_only.reset_cache()


@pytest.mark.unit
def test_a_hook_only_active_profile_refuses_before_any_model_is_built():
    with (
        patch(ACTIVE, return_value=True),
        patch.object(factory, "BedrockModel") as bedrock_model,
    ):
        with pytest.raises(hook_only.HookOnlyFeatureRefused) as refused:
            factory.create_strands_bedrock_model("us.anthropic.claude-sonnet-4-6")
    bedrock_model.assert_not_called()
    assert refused.value.feature_key is None
    assert str(refused.value) == hook_only.AGENT_REFUSAL_MESSAGE


@pytest.mark.unit
def test_with_the_setting_off_the_model_is_built_as_before():
    with (
        patch(ACTIVE, return_value=False),
        patch.object(factory, "BedrockModel") as bedrock_model,
    ):
        result = factory.create_strands_bedrock_model("us.anthropic.claude-sonnet-4-6")
    assert result is bedrock_model.return_value
    assert bedrock_model.call_args.kwargs["model_id"] == (
        "us.anthropic.claude-sonnet-4-6"
    )


@pytest.mark.unit
def test_an_unset_configuration_table_does_not_refuse(monkeypatch):
    # No table to read means no hook-only profile can be active here; the real
    # reader (not patched) must fall back to False rather than refusing.
    monkeypatch.delenv("CONFIGURATION_TABLE_NAME", raising=False)
    with patch.object(factory, "BedrockModel") as bedrock_model:
        factory.create_strands_bedrock_model("us.anthropic.claude-sonnet-4-6")
    bedrock_model.assert_called_once()
