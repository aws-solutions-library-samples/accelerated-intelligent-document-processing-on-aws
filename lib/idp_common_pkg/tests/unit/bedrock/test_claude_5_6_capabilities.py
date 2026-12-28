# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Claude Sonnet 5.6 and Claude Opus 5.6: the capability answers this package gates on.

Every fact asserted here was measured against ``us.anthropic.claude-sonnet-5-6`` and
``us.anthropic.claude-opus-5-6`` on bedrock-runtime Converse in us-east-1 on
2026-12-21, and checked against the two Bedrock model cards the same day. Both models
gave the same answer to every request below:

==========================================  =====================================
Request                                     Result (both models)
==========================================  =====================================
plain Converse                              ``stopReason: end_turn``
``inferenceConfig.temperature`` 0.5         rejected (generic ValidationException)
``inferenceConfig.topP`` 0.9                rejected
``additionalModelRequestFields.top_k`` 5    rejected
``inferenceConfig.maxTokens`` 128001        rejected, "model limit of 128000"
``inferenceConfig.maxTokens`` 128000        accepted
``output_config.effort`` low..max           all five accepted; ``max`` spent more
``output_config.effort`` unknown value      rejected
``thinking: {"type": "disabled"}``          **rejected**
``thinking: {"type": "between_tools"}``     **rejected** (unlike Sonnet 5.5)
``thinking: {"type": "adaptive"}``          accepted
``toolChoice: {"auto": {}}``                ``stopReason: tool_use``, toolUse emitted
``toolChoice: {"any": {}}`` / ``tool``      **rejected**
``outputConfig.textFormat`` json_schema     accepted, schema-conforming JSON
explicit ``cachePoint``                     floor bracketed at (511, 513]
``document`` content block (PDF)            accepted
one 2550x3301 image                         4,774 input tokens (high-resolution)
271,013-token text body                     accepted (so the window is not 200K)
``<id>:1m``, ``eu.<id>``, ``ca.<id>``       **not model ids** - "The provided
                                            model identifier is invalid"
==========================================  =====================================

**Sonnet 5.6 is not Sonnet 5.5 with a higher number.** It shares Sonnet 5.5's
forcing rejection, cache minimum and 1M window, but not its thinking answer: Sonnet
5.5 turns thinking off with ``{"type": "between_tools"}``, and Sonnet 5.6 rejects
that payload as well as ``{"type": "disabled"}``. Its model card says adaptive
thinking "is always on and cannot be disabled", which is Opus 5.5's answer. Inheriting
Sonnet 5.5's override would hand a caller a payload that 400s.

**Opus 5.6 is not Opus 5.5 either, on the window.** Opus 5.5 has a ``:1m`` id and a
200K sizing budget on its base id; Opus 5.6 has no ``:1m`` id, so its base id states
the real 1M window, as Sonnet 5.5's does.

Both rejections of sampling parameters and forcing now come back as the generic
"The provided request is not valid", rather than the descriptive messages the 5.5
models give, so nothing at runtime can distinguish these causes from the message -
the gates below are the only place the answer lives.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from idp_common.bedrock.client import (
    _CLAUDE_4_7_BASE_NAMES,
    _CLAUDE_EFFORT_BASE_NAMES,
    _THINKING_ALWAYS_ON_BASE_NAMES,
    _THINKING_DISABLE_PAYLOAD_OVERRIDES,
    CACHEPOINT_SUPPORTED_MODELS,
    FORCED_TOOL_CHOICE_UNSUPPORTED,
    STRUCTURED_OUTPUT_BASE_NAMES,
    is_claude_4_7_model,
    is_claude_effort_model,
    strips_sampling_params,
    supports_document_blocks,
    supports_forced_tool_choice,
    supports_structured_output,
    supports_tool_config,
    thinking_can_be_disabled,
    thinking_disable_payload,
)
from idp_common.bedrock.model_utils import (
    get_model_max_input_tokens,
    get_model_max_output_tokens,
    visual_token_cap_for_model,
)
from idp_common.bedrock.prompt_cache import min_cacheable_prefix_tokens

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[5]

SONNET_5_6 = "anthropic.claude-sonnet-5-6"
OPUS_5_6 = "anthropic.claude-opus-5-6"
BASES = (SONNET_5_6, OPUS_5_6)


def _forms(base: str) -> list[str]:
    """Every form a configuration can name: the two shipped profiles, and the
    inference-profile ARN in both partitions (the GovCloud ARN reduces to a
    ``us-gov.`` id, which is the prefix a missing REGION_PREFIXES entry breaks)."""
    return [
        f"us.{base}",
        f"global.{base}",
        f"arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.{base}",
        (
            "arn:aws-us-gov:bedrock:us-gov-west-1:123456789012:inference-profile/"
            f"us-gov.{base}"
        ),
    ]


ALL_FORMS = [form for base in BASES for form in _forms(base)]


class TestRequestSurface:
    @pytest.mark.parametrize("model_id", ALL_FORMS)
    def test_sampling_parameters_are_stripped(self, model_id):
        """Live: temperature, top_p and top_k are each rejected. IDP's default
        decoding config sets top_k=5 and top_p=0.0, so without the strip every
        request fails rather than degrades."""
        assert is_claude_4_7_model(model_id) is True
        assert strips_sampling_params(model_id) is True

    def test_the_exact_entries_carry_the_strip(self):
        """``_CLAUDE_4_7_BASE_NAMES`` is matched on the whole base name, so the
        Sonnet 5 and Opus 5 entries do nothing for the 5.6 ids. Pin both entries."""
        assert SONNET_5_6 in _CLAUDE_4_7_BASE_NAMES
        assert OPUS_5_6 in _CLAUDE_4_7_BASE_NAMES

    @pytest.mark.parametrize("model_id", ALL_FORMS)
    def test_reasoning_effort_is_accepted(self, model_id):
        """Live at all five levels, with ``max`` spending more output tokens."""
        assert is_claude_effort_model(model_id) is True

    def test_effort_is_decided_explicitly(self):
        """Redundant by prefix, and pinned so a future 5.x that does not take effort
        cannot inherit the answer from ``anthropic.claude-sonnet-5``."""
        assert SONNET_5_6 in _CLAUDE_EFFORT_BASE_NAMES
        assert OPUS_5_6 in _CLAUDE_EFFORT_BASE_NAMES

    @pytest.mark.parametrize("model_id", ALL_FORMS)
    def test_a_forced_toolchoice_is_refused(self, model_id):
        """Live: ``auto`` emitted a toolUse block, ``any`` and ``tool`` were
        rejected. Tool-capable, forcing-incapable."""
        assert supports_tool_config(model_id) is True
        assert supports_forced_tool_choice(model_id) is False

    def test_the_forcing_denylist_names_both_and_not_their_5_0_siblings(self):
        """A denylist answers "supported" for anything it does not name, so pin the
        registry, paired with the 5.0 siblings that DO accept forcing and whose ids
        are substrings of these."""
        assert SONNET_5_6 in FORCED_TOOL_CHOICE_UNSUPPORTED
        assert OPUS_5_6 in FORCED_TOOL_CHOICE_UNSUPPORTED
        assert supports_forced_tool_choice("us.anthropic.claude-sonnet-5") is True
        assert supports_forced_tool_choice("us.anthropic.claude-opus-5") is True

    @pytest.mark.parametrize(
        ("model_id", "name"),
        [
            ("us.anthropic.claude-sonnet-5-6", "Sonnet 5.6"),
            ("global.anthropic.claude-opus-5-6", "Opus 5.6"),
        ],
    )
    def test_the_forced_tool_path_falls_back_with_a_reason(self, model_id, name):
        """The user-visible half: forced-tool extraction falls back to the prose
        schema and records why, instead of sending a request that 400s."""
        from idp_common.extraction.forced_tool import should_force_tool

        schema = {"type": "object", "properties": {"a": {"type": "string"}}}
        force, reason = should_force_tool(model_id, True, schema)
        assert force is False
        assert reason and name in reason

    @pytest.mark.parametrize("model_id", ALL_FORMS)
    def test_structured_outputs_are_offered(self, model_id):
        """Both cards list Structured outputs, and a live textFormat request
        returned schema-conforming JSON on each. The allowlist is a prefix match,
        so pin the explicit entries too."""
        assert supports_structured_output(model_id) is True

    def test_structured_output_entries_are_explicit(self):
        assert SONNET_5_6 in STRUCTURED_OUTPUT_BASE_NAMES
        assert OPUS_5_6 in STRUCTURED_OUTPUT_BASE_NAMES

    @pytest.mark.parametrize("model_id", ALL_FORMS)
    def test_document_blocks_are_accepted(self, model_id):
        """Live: a one-page PDF ``document`` block was accepted on both."""
        assert supports_document_blocks(model_id) is True


class TestThinking:
    @pytest.mark.parametrize("model_id", ALL_FORMS)
    def test_thinking_cannot_be_turned_off(self, model_id):
        """Live: ``disabled`` and ``between_tools`` both rejected, ``adaptive``
        accepted; both cards say thinking is always on."""
        assert thinking_can_be_disabled(model_id) is False
        assert thinking_disable_payload(model_id) is None

    def test_membership_is_pinned_and_sonnet_5_6_has_no_override(self):
        """The trap is inheriting Sonnet 5.5's ``between_tools`` spelling, which
        Sonnet 5.6 rejects. Pin both halves, and the Sonnet 5.5 answer beside them so
        the two cannot be merged."""
        assert SONNET_5_6 in _THINKING_ALWAYS_ON_BASE_NAMES
        assert OPUS_5_6 in _THINKING_ALWAYS_ON_BASE_NAMES
        assert SONNET_5_6 not in _THINKING_DISABLE_PAYLOAD_OVERRIDES
        assert thinking_disable_payload("us.anthropic.claude-sonnet-5-5") == {
            "type": "between_tools"
        }


class TestCachingWindowsAndVision:
    @pytest.mark.parametrize("model_id", ALL_FORMS)
    def test_the_minimum_cacheable_prefix_is_512(self, model_id):
        """Bracketed live on unique text: 509-511 token prefixes wrote nothing and
        513-514 token prefixes wrote that many tokens, on both models."""
        assert min_cacheable_prefix_tokens(model_id) == 512

    def test_sonnet_5_stays_a_tier_above(self):
        """The pair for the substring: without a ``sonnet-5-6`` alternative ahead of
        the 1,024 tier, Sonnet 5.6 resolves to Sonnet 5's minimum."""
        assert min_cacheable_prefix_tokens("us.anthropic.claude-sonnet-5") == 1024

    @pytest.mark.parametrize("prefix", ["us", "global"])
    @pytest.mark.parametrize("base", BASES)
    def test_explicit_cachepoints_are_sent(self, prefix, base):
        assert f"{prefix}.{base}" in CACHEPOINT_SUPPORTED_MODELS

    @pytest.mark.parametrize("variant", ["eu.{b}", "us.{b}:1m", "global.{b}:1m"])
    @pytest.mark.parametrize("base", BASES)
    def test_ids_bedrock_does_not_know_are_not_listed(self, variant, base):
        """Measured: ``eu.`` and ``:1m`` forms are invalid identifiers for both."""
        assert variant.format(b=base) not in CACHEPOINT_SUPPORTED_MODELS

    @pytest.mark.parametrize("model_id", ALL_FORMS)
    def test_the_vision_tier_is_high_resolution(self, model_id):
        """One 2550x3301 page cost 4,774 input tokens on both models."""
        assert visual_token_cap_for_model(model_id) == 4784

    @pytest.mark.parametrize("model_id", ALL_FORMS)
    def test_output_and_window(self, model_id):
        """128000 accepted, 128001 refused; a 271,013-token request accepted, and
        the cards publish a 1M window with no ``:1m`` id to opt into."""
        assert get_model_max_output_tokens(model_id) == 128000
        assert get_model_max_input_tokens(model_id) == 1000000

    def test_the_limits_entries_precede_their_5_0_siblings(self):
        """First-match-wins substring patterns: an entry below ``claude-sonnet-5`` or
        ``claude-opus-5`` is dead and the model silently reports 200,000."""
        data = yaml.safe_load(
            (_ROOT / "config_library" / "model_config_limits.yaml").read_text()
        )
        patterns = [entry["pattern"] for entry in data["model_limits"]]
        assert patterns.index("claude-sonnet-5-6") < patterns.index("claude-sonnet-5")
        assert patterns.index("claude-opus-5-6") < patterns.index("claude-opus-5")
        assert get_model_max_input_tokens("us.anthropic.claude-sonnet-5") == 200000
        assert get_model_max_input_tokens("us.anthropic.claude-opus-5") == 200000
