# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Auto-sizing leaves a shard's page images room in the input window, on every model.

``sizing._TOKENS_PER_IMAGE`` books a flat 1,600 tokens per attached page image,
which under-states a page on Claude 4.7+ (4,761 reported for a 300-dpi page),
GPT-6 Astra (9,984) and, as an upper bound, Nova 1 (2,610). On every model in
``model_config_limits.yaml`` the output reserve beside it absorbs that, because it
is subtracted from the input side although Bedrock does not count ``maxTokens``
against the input window (the measurements are in the comment on the constant).
A model the limits file does not know gets fallback limits with almost no output
reserve and the legacy (w*h)/750 image rule, and there a full shard with ten
300-dpi pages came to about 204,000 tokens against a 180,000-token window. The
shard budget is therefore also held under a hard window cap priced by
``estimate_image_tokens`` (``sizing.image_window_tokens``).

The property pinned here: a shard's planned OCR text and prompt overhead, plus up
to ``max_images_per_agent`` page images at the size each request sends them and
priced per family, fit the model's input window.
"""

from __future__ import annotations

import pytest

from idp_common.bedrock.model_utils import estimate_image_tokens
from idp_common.bedrock.sizing import compute_sizing_plan
from idp_common.config.models import IDPConfig
from idp_common.image import max_dimension_for_image_count

pytestmark = pytest.mark.unit

#: US Letter and A4 at the default 300 dpi (``ocr.image.dpi``).
PAGES = ((2550, 3300), (2480, 3508))

#: Models Advanced extraction runs on, one per window and image rule. OpenAI
#: GPT-5.x is absent because Advanced extraction refuses it.
AGENTIC_MODELS = (
    "us.anthropic.claude-sonnet-5",
    "us.anthropic.claude-sonnet-5:1m",
    "us.anthropic.claude-opus-5",
    "us.anthropic.claude-opus-4-8",
    "us.anthropic.claude-sonnet-4-6",
    "us.anthropic.claude-haiku-4-5-20251001-v1:0",
    "us.anthropic.claude-haiku-5-5",
    "us.openai.gpt-6-astra",
    "us.xai.grok-4.6",
    "us.amazon.nova-pro-v1:0",
    "us.amazon.nova-lite-v1:0",
    "us.amazon.nova-2-lite-v1:0",
    None,  # an unknown model takes the fallback limits
)


def _sent_size(page: tuple[int, int], images_in_request: int) -> tuple[int, int]:
    """The page as one request carries it: past the many-image threshold Bedrock
    caps each side, and the loader fits pages to that before sending."""
    cap = max_dimension_for_image_count(images_in_request)
    w, h = page
    if max(w, h) <= cap:
        return w, h
    scale = cap / max(w, h)
    return int(w * scale), int(h * scale)


@pytest.mark.parametrize("model_id", AGENTIC_MODELS)
@pytest.mark.parametrize("prompt_overhead", [0, 10_000])
def test_a_full_shard_with_its_images_fits_the_input_window(model_id, prompt_overhead):
    cap = IDPConfig().extraction.agentic.max_images_per_agent
    assert cap > 0
    plan = compute_sizing_plan(
        model_id=model_id,
        max_images_per_agent=cap,
        prompt_overhead_tokens=prompt_overhead,
    )
    for images in range(1, cap + 1):
        # The loader sizes pages for twice the attached count, because a
        # view_image result can add a copy of a page to the same request.
        for page in PAGES:
            w, h = _sent_size(page, 2 * images)
            request = (
                prompt_overhead
                + plan.shard_token_budget
                + images * estimate_image_tokens(w, h, model_id)
            )
            assert request <= plan.max_input_tokens, (
                f"{model_id}: {images} image(s) of {w}x{h} with a "
                f"{plan.shard_token_budget}-token shard and {prompt_overhead} "
                f"tokens of prompt is ~{request} tokens, over the "
                f"{plan.max_input_tokens}-token window"
            )


def test_the_default_page_box_is_the_ocr_render_ceiling():
    """The box the cap prices is the one the OCR step fits every page into."""
    from idp_common.bedrock.sizing import _MAX_DEFAULT_PAGE_PX
    from idp_common.ocr.service import DEFAULT_TARGET_HEIGHT, DEFAULT_TARGET_WIDTH

    assert _MAX_DEFAULT_PAGE_PX == (DEFAULT_TARGET_WIDTH, DEFAULT_TARGET_HEIGHT)
    for page in PAGES:
        assert page[0] <= DEFAULT_TARGET_WIDTH and page[1] <= DEFAULT_TARGET_HEIGHT


def test_image_window_tokens_takes_the_worst_count_not_the_largest():
    """Ten full-size pages cost more than twenty clamped ones on the legacy rule,
    so the cap must price the worst count, not just the cap's own count."""
    from idp_common.bedrock.sizing import image_window_tokens

    ten_full = 10 * estimate_image_tokens(2600, 3600, None)
    twenty_clamped = 20 * estimate_image_tokens(2000, 2000, None)
    assert ten_full > twenty_clamped
    assert image_window_tokens(None, 20) == ten_full


def test_image_window_tokens_prices_by_family():
    from idp_common.bedrock.sizing import image_window_tokens

    assert image_window_tokens("us.amazon.nova-2-lite-v1:0", 20) == 20 * 232
    assert image_window_tokens("us.amazon.nova-micro-v1:0", 20) == 0
    assert image_window_tokens("us.anthropic.claude-sonnet-5", 0) == 0


@pytest.mark.parametrize("model_id", AGENTIC_MODELS)
def test_image_window_tokens_bounds_every_default_page_as_sent(model_id):
    """The property, not the constant: for every count, every default page at
    the size that request sends it costs no more than the cap books for it."""
    from idp_common.bedrock.sizing import image_window_tokens

    for images in range(1, 21):
        booked = image_window_tokens(model_id, images)
        for page in PAGES:
            w, h = _sent_size(page, 2 * images)
            assert images * estimate_image_tokens(w, h, model_id) <= booked, (
                model_id,
                images,
                (w, h),
            )


def test_an_unknown_model_shards_under_the_window_cap():
    """The fallback plan used to leave 88,399 tokens of page text beside images
    that alone cost ~125,000 there; the cap lowers it so both fit."""
    from idp_common.bedrock.sizing import image_window_tokens

    plan = compute_sizing_plan(model_id=None)
    assert plan.image_window_tokens == image_window_tokens(None, 20)
    assert plan.shard_token_budget == 180_000 - plan.image_window_tokens
    assert plan.to_dict()["image_window_tokens"] == plan.image_window_tokens


@pytest.mark.parametrize(
    "model_id",
    [m for m in AGENTIC_MODELS if m is not None]
    + ["openai.gpt-5.6-sol", "us.amazon.nova-micro-v1:0"],
)
def test_the_cap_changes_no_plan_for_a_model_the_limits_file_knows(model_id):
    """For a known model the flat-reserve derivation is already the tighter one,
    so its shard budget is the pre-cap figure."""
    for overhead in (0, 6_000, 20_000):
        plan = compute_sizing_plan(model_id=model_id, prompt_overhead_tokens=overhead)
        usable = int(plan.max_input_tokens * (1 - plan.context_buffer))
        flat = max(
            2_000,
            usable - plan.output_reserve_tokens - plan.image_reserve_tokens - overhead,
        )
        assert plan.shard_token_budget == flat


def test_the_mirrored_many_image_constants_match_the_image_module():
    """sizing keeps its own copy so it imports no PIL or boto3; they must agree."""
    from idp_common import image
    from idp_common.bedrock import sizing

    assert (
        sizing._MANY_IMAGE_COUNT_THRESHOLD == image.BEDROCK_MANY_IMAGE_COUNT_THRESHOLD
    )
    assert sizing._MANY_IMAGE_MAX_DIMENSION == image.BEDROCK_MANY_IMAGE_MAX_DIMENSION


def test_with_both_ceilings_off_the_cap_still_prices_images():
    """``max_images_per_agent: 0`` and ``max_pages_per_shard: 0`` leave the image
    count unbounded; the cap then prices the many-image threshold, not nothing."""
    from idp_common.bedrock.sizing import image_window_tokens

    plan = compute_sizing_plan(
        model_id=None, max_images_per_agent=0, default_max_pages_per_shard=0
    )
    assert plan.image_window_tokens == image_window_tokens(None, 20) > 0
    assert plan.shard_token_budget == 180_000 - plan.image_window_tokens
