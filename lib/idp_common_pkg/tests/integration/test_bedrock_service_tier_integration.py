# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Integration tests for BedrockClient serviceTier with model ID suffixes.

The global-profile test skips when that profile is unavailable, unless
``IDP_INTEGRATION_REQUIRE_MODEL_ACCESS=1``, which the nightly GitLab job sets
because the CI account has the model enabled.
"""

import os

import pytest

from idp_common.bedrock.client import BedrockClient


def assert_converse_envelope(response):
    """Assert the envelope ``BedrockClient.invoke_model`` actually returns.

    It is ``{"response": <Converse response>, "metering": {...}}``, so the
    Converse payload's ``output`` is nested one level down. Every assertion in
    this file used to look for ``output`` at the top level, which no successful
    call can satisfy — the calls were reaching Bedrock and metering tokens, and
    only the assertion was wrong (#1307). Asserted through one helper so the
    envelope is written down once rather than remembered at six call sites.
    """
    assert response is not None
    assert "response" in response, f"missing 'response' envelope key: {response}"
    assert "metering" in response, f"missing 'metering' envelope key: {response}"
    assert "output" in response["response"], (
        f"missing 'output' in Converse response: {response['response']}"
    )
    assert "message" in response["response"]["output"]


@pytest.mark.integration
class TestBedrockClientServiceTierIntegration:
    """Integration tests for service tier with real Bedrock API calls."""

    @pytest.fixture
    def bedrock_client(self):
        """Create BedrockClient instance for us-west-2."""
        return BedrockClient(region="us-west-2", metrics_enabled=False)

    def test_model_id_with_flex_suffix(self, bedrock_client):
        """Test model ID with :flex suffix."""
        response = bedrock_client.invoke_model(
            model_id="us.amazon.nova-2-lite-v1:0:flex",
            system_prompt="You are a helpful assistant.",
            content=[{"text": "What is 2+2? Answer in one word."}],
            max_tokens=10,
        )

        assert_converse_envelope(response)

    def test_model_id_with_priority_suffix(self, bedrock_client):
        """Test model ID with :priority suffix."""
        response = bedrock_client.invoke_model(
            model_id="us.amazon.nova-2-lite-v1:0:priority",
            system_prompt="You are a helpful assistant.",
            content=[{"text": "Say 'hello' in one word."}],
            max_tokens=5,
        )

        assert_converse_envelope(response)

    def test_model_id_without_suffix(self, bedrock_client):
        """Test model ID without suffix (uses standard/default tier)."""
        response = bedrock_client.invoke_model(
            model_id="us.amazon.nova-2-lite-v1:0",
            system_prompt="You are a helpful assistant.",
            content=[{"text": "Count to 3."}],
            max_tokens=20,
        )

        assert_converse_envelope(response)

    def test_service_tier_parameter_fallback(self, bedrock_client):
        """Test service_tier parameter still works as fallback."""
        response = bedrock_client.invoke_model(
            model_id="us.amazon.nova-2-lite-v1:0",
            system_prompt="You are a helpful assistant.",
            content=[{"text": "Say yes."}],
            service_tier="flex",
            max_tokens=5,
        )

        assert_converse_envelope(response)

    def test_suffix_precedence_over_parameter(self, bedrock_client):
        """Test model ID suffix takes precedence over service_tier parameter."""
        response = bedrock_client.invoke_model(
            model_id="us.amazon.nova-2-lite-v1:0:priority",
            system_prompt="You are a helpful assistant.",
            content=[{"text": "Say no."}],
            service_tier="flex",
            max_tokens=5,
        )

        assert_converse_envelope(response)

    def test_global_model_with_flex_suffix(self, bedrock_client):
        """Test global model ID with :flex suffix.

        The skip covers the *invocation* only. It used to wrap the assertions
        as well, and `except Exception` catches `AssertionError`, so THIS one
        test reported a wrong-envelope response as a skip, which reads as green
        (#1129). The other five asserted the same wrong envelope with nothing
        masking it, so they could only ever fail -- the file had never had a run
        that could pass (#1307).
        """
        try:
            response = bedrock_client.invoke_model(
                model_id="global.amazon.nova-2-lite-v1:0:flex",
                system_prompt="You are a helpful assistant.",
                content=[{"text": "Say hi."}],
                max_tokens=5,
            )
        except Exception as e:
            if os.environ.get("IDP_INTEGRATION_REQUIRE_MODEL_ACCESS") == "1":
                raise
            pytest.skip(f"Global model not available: {e}")

        assert_converse_envelope(response)
