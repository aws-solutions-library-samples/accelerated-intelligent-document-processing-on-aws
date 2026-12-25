# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Image token estimates follow each model family's documented rule.

Every model other than Claude used to be priced at (w*h)/750 per image, which put
a Nova 2 Lite request of 7,750 real input tokens at 116,678 and made Simple-mode
extraction explain a failure as a request too large for the model. The figures
asserted here are the usage Bedrock reported for the same images (us-west-2,
2026-12-25); the rules and their sources are in ``bedrock/model_utils.py``.
"""

from __future__ import annotations

import pytest

from idp_common.bedrock.model_utils import (
    estimate_image_tokens,
    image_token_estimate_is_exact,
    image_token_rule,
)

pytestmark = pytest.mark.unit

PAGE_300_DPI = (2550, 3300)
PAGE_150_DPI = (1275, 1650)


class TestNova2:
    @pytest.mark.parametrize(
        "model_id",
        [
            "us.amazon.nova-2-lite-v1:0",
            "global.amazon.nova-2-lite-v1:0",
            "global.amazon.nova-2-lite-v1:0:flex",
        ],
    )
    @pytest.mark.parametrize("size", [PAGE_300_DPI, PAGE_150_DPI, (900, 450)])
    def test_every_image_costs_the_flat_documented_figure(
        self, model_id: str, size: tuple[int, int]
    ):
        """Measured 232 for each of these sizes; the user guide states 230."""
        assert estimate_image_tokens(*size, model_id) == 232
        assert image_token_rule(model_id) == "nova-2"
        assert image_token_estimate_is_exact(model_id) is True

    def test_the_request_that_reported_116_678_is_now_near_its_real_size(self):
        """Ten 300-dpi pages: the legacy figure was 112,200 for the images alone;
        Bedrock bills 2,320."""
        model_id = "us.amazon.nova-2-lite-v1:0"
        assert (
            sum(estimate_image_tokens(*PAGE_300_DPI, model_id) for _ in range(10))
            < 2500
        )


class TestNova1:
    @pytest.mark.parametrize(
        "model_id",
        [
            "us.amazon.nova-lite-v1:0",
            "us.amazon.nova-pro-v1:0",
            "us.amazon.nova-premier-v1:0",
        ],
    )
    def test_an_image_costs_at_most_the_largest_measured_figure(self, model_id):
        """1300x1300 and 2000x2000 cost 2,610 on Nova Lite and Nova Pro, the most
        of any shape measured; a 300-dpi page costs 1,611."""
        assert estimate_image_tokens(*PAGE_300_DPI, model_id) == 2610
        assert estimate_image_tokens(2000, 2000, model_id) >= 2610
        assert image_token_rule(model_id) == "nova-1"
        assert image_token_estimate_is_exact(model_id) is False


class TestOpenAI:
    @pytest.mark.parametrize(
        "size,measured",
        [
            (PAGE_300_DPI, 9984),
            (PAGE_150_DPI, 2496),
            ((1000, 1294), 1574),
            ((900, 450), 522),
        ],
    )
    def test_gpt_6_astra_matches_the_reported_usage(
        self, size: tuple[int, int], measured: int
    ):
        """`auto` is `original` on gpt-6-astra: 32px patches times 1.2 of the
        image as sent."""
        assert estimate_image_tokens(*size, "us.openai.gpt-6-astra") in (
            measured,
            measured + 1,
        )

    @pytest.mark.parametrize(
        "model_id", ["openai.gpt-5.6-sol", "openai.gpt-5.6-luna-mantle"]
    )
    def test_gpt_5_6_sends_the_original_size(self, model_id):
        assert estimate_image_tokens(*PAGE_300_DPI, model_id) == 9984

    def test_gpt_5_5_is_held_to_its_10_000_patch_budget(self):
        """A page within 6,000 px and 10,000 patches is not resized; one over the
        budget is shrunk to it."""
        assert estimate_image_tokens(*PAGE_300_DPI, "openai.gpt-5.5") == 9984
        big = estimate_image_tokens(4000, 5000, "openai.gpt-5.5")
        assert big <= 10000 * 1.2
        assert big > 9000

    @pytest.mark.parametrize("model_id", ["us.openai.o5-mini", "openai.codex-1"])
    def test_an_openai_model_no_rule_names_takes_the_largest_rule(self, model_id):
        """The router admits any ``openai.`` id; one no row names must still get
        an estimate rather than raise out of the preflight."""
        assert estimate_image_tokens(*PAGE_300_DPI, model_id) == 9984

    @pytest.mark.parametrize(
        "model_id", ["us.openai.o5-mini", "openai.codex-1", "openai.gpt-7"]
    )
    def test_an_openai_model_no_rule_names_is_not_metered_as_exact(self, model_id):
        """Its figure is the largest rule's, which says nothing about what that
        model reports, so a stopped response must not meter it as real usage."""
        assert image_token_rule(model_id) == "openai"
        assert image_token_estimate_is_exact(model_id) is False

    @pytest.mark.parametrize(
        "model_id",
        [
            "openai.gpt-5.4",
            "openai.gpt-5.5",
            "openai.gpt-5.6-sol",
            "openai.gpt-5.6-terra",
            "openai.gpt-5.6-luna-mantle",
            "us.openai.gpt-6-astra",
        ],
    )
    def test_an_openai_model_with_a_documented_rule_is_exact(self, model_id):
        assert image_token_estimate_is_exact(model_id) is True

    def test_gpt_5_4_auto_is_high_detail(self):
        """2,048 px and 2,500 patches: a 300-dpi page costs at most 3,000."""
        est = estimate_image_tokens(*PAGE_300_DPI, "openai.gpt-5.4")
        assert 2500 < est <= 3000
        assert image_token_rule("openai.gpt-5.4") == "openai"
        assert image_token_estimate_is_exact("openai.gpt-5.4") is True


class TestAnthropicIsUnchanged:
    def test_sonnet_5_page_is_capped_at_the_high_resolution_tier(self):
        assert (
            estimate_image_tokens(*PAGE_300_DPI, "us.anthropic.claude-sonnet-5") == 4784
        )
        assert image_token_rule("us.anthropic.claude-sonnet-5") == "anthropic"
        assert image_token_estimate_is_exact("us.anthropic.claude-sonnet-5") is True

    def test_haiku_4_5_page_is_capped_at_the_standard_tier(self):
        """Measured 1,500; the cap is 1,568."""
        model_id = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
        assert estimate_image_tokens(*PAGE_300_DPI, model_id) == 1568
