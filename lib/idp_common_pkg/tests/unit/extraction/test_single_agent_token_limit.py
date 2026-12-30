# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""#2873: a section one agent can read whole is not sharded, when asked.

Advanced extraction shards every five pages even when one agent could read the
whole section, so a value that depends on two parts of the document (a total
governed by a rule on another page) has no agent that can work it out.
``extraction.agentic.single_agent_token_limit`` sends a section with no more
OCR text than the limit to one agent. The default, 12,000 tokens, is below what
every selectable model's context window leaves, and 0 keeps every section
sharded. The limit is clamped to what the extraction model's context window
leaves for page text.
"""

import pytest

from idp_common.config.models import AgenticConfig, IDPConfig
from idp_common.extraction.service import ExtractionService

pytestmark = pytest.mark.unit

PROMPT = "Extract from:\n{DOCUMENT_TEXT}\nEnd."


def _service(limit: int | None, model: str = "us.anthropic.claude-sonnet-5-5"):
    agentic = {"enabled": True, "max_concurrent_batches": 10, "max_pages_per_shard": 5}
    if limit is not None:
        agentic["single_agent_token_limit"] = limit
    cfg = {
        "extraction": {"model": model, "task_prompt": PROMPT, "agentic": agentic},
        "classes": [
            {"$id": "Doc", "type": "object", "properties": {"x": {"type": "string"}}}
        ],
    }
    svc = ExtractionService(region="us-west-2", config=cfg)
    svc._class_label = "Doc"
    svc._class_schema = cfg["classes"][0]
    svc._attribute_descriptions = "x: a field"
    return svc


def _pages(n: int, chars: int = 4000) -> list[str]:
    # ~1,000 tokens a page at the chars/4 estimate.
    return [f"PAGE{i} " + "w" * chars for i in range(n)]


def _set_pages(svc: ExtractionService, pages: list[str]) -> None:
    svc._page_texts = pages
    svc._document_text = "\n".join(pages)
    svc._page_images = []


def _shards(svc: ExtractionService) -> int:
    return len(
        svc._build_shard_payloads(
            prompt_template=PROMPT, send_images=False, max_shards=10
        )
    )


def test_the_default_is_12000_tokens():
    """Measured on ExtractBench Pro (#2873): sections up to about 11,000 tokens
    gained accuracy as one agent on both Sonnet 5 and Sonnet 5.5 and none failed,
    while one agent on sections from about 30,000 tokens up outran the Lambda
    time limit. 12,000 is below every selectable model's clamp."""
    assert AgenticConfig().single_agent_token_limit == 12_000
    assert IDPConfig().extraction.agentic.single_agent_token_limit == 12_000


def test_by_default_a_short_section_goes_to_one_agent():
    svc = _service(limit=None)
    _set_pages(svc, _pages(10))  # ~10,000 tokens over 10 pages
    assert _shards(svc) == 0


def test_by_default_a_longer_section_is_still_sharded():
    svc = _service(limit=None)
    _set_pages(svc, _pages(20))  # ~20,000 tokens
    assert _shards(svc) == 4  # 20 pages at 5 a shard, as before


def test_zero_turns_it_off():
    svc = _service(limit=0)
    _set_pages(svc, _pages(10))
    assert _shards(svc) == 2


def test_the_default_is_not_clamped_on_any_200k_context_model():
    """The default means the same on every model: no clamp lowers it."""
    for model in (
        "us.anthropic.claude-sonnet-5",
        "us.anthropic.claude-opus-5-5",
        "us.anthropic.claude-haiku-4-5-20251001-v1:0",
        "us.anthropic.claude-sonnet-5-5",
    ):
        assert _service(limit=None, model=model)._single_agent_token_limit() == 12_000


def test_a_section_within_the_limit_goes_to_one_agent():
    svc = _service(limit=50_000)
    _set_pages(svc, _pages(20))  # ~20,000 tokens
    assert _shards(svc) == 0  # no shard payloads: the single-agent path


def test_a_section_over_the_limit_is_still_sharded():
    svc = _service(limit=10_000)
    _set_pages(svc, _pages(20))
    assert _shards(svc) == 4


def test_the_limit_is_clamped_to_the_model():
    """A limit larger than the page-text room a model leaves is lowered to it."""
    svc = _service(limit=10_000_000)
    plan = svc._get_sizing_plan()
    room = (
        int(plan.max_input_tokens * (1.0 - plan.context_buffer))
        - plan.output_reserve_tokens
        - plan.image_reserve_tokens
        - plan.prompt_overhead_tokens
    )
    assert 0 < room < 10_000_000
    assert svc._single_agent_token_limit() == room


def test_the_limit_is_clamped_to_the_window_less_the_real_image_cost():
    """On a model the limits file does not know, the flat image reserve leaves
    more page-text room than the window has once the images are priced by their
    real rule; the limit takes the smaller of the two."""
    svc = _service(limit=10_000_000, model="us.example.unlisted-model-v1:0")
    plan = svc._get_sizing_plan()
    flat_room = (
        int(plan.max_input_tokens * (1.0 - plan.context_buffer))
        - plan.output_reserve_tokens
        - plan.image_reserve_tokens
        - plan.prompt_overhead_tokens
    )
    window_room = (
        plan.max_input_tokens - plan.image_window_tokens - plan.prompt_overhead_tokens
    )
    assert 0 < window_room < flat_room
    assert svc._single_agent_token_limit() == window_room


def test_a_shard_budget_override_does_not_clamp_the_limit():
    """``shard_token_budget`` bounds a shard; it says nothing about one agent."""
    svc = _service(limit=50_000)
    svc.config.extraction.agentic.shard_token_budget = 8_000
    assert svc._single_agent_token_limit() == 50_000


def test_the_many_image_estimate_knows_the_section_is_not_sharded():
    """One request may then carry every page up to max_images_per_agent."""
    pages = _pages(18)
    sharded = _service(limit=0)
    assert sharded._agentic_images_per_request(18, pages) == 5
    single = _service(limit=50_000)
    assert single._agentic_images_per_request(18, pages) == 18


def test_the_shipped_defaults_declare_12000():
    from pathlib import Path

    import yaml

    path = (
        Path(__file__).resolve().parents[3]
        / "idp_common/config/system_defaults/base-extraction.yaml"
    )
    data = yaml.safe_load(path.read_text())
    assert data["extraction"]["agentic"]["single_agent_token_limit"] == 12_000


def test_a_200k_context_model_gets_a_much_lower_effective_limit():
    """On a 200K-context model the room left for page text, after the output and
    image reserves, is far below the 150,000 used with a 1M-context model."""
    small = _service(limit=150_000, model="us.anthropic.claude-sonnet-5")
    large = _service(limit=150_000, model="us.anthropic.claude-sonnet-5-5")
    assert small._single_agent_token_limit() < 50_000
    assert large._single_agent_token_limit() == 150_000


class TestThePageCeiling:
    """The token limit counts OCR text only, so a long section of scanned or chart
    pages counts as almost nothing. Two page rules keep such a section sharded."""

    def test_the_default_ceiling_is_30_pages(self):
        assert AgenticConfig().single_agent_page_limit == 30

    def test_a_short_text_rich_section_of_30_pages_goes_to_one_agent(self):
        # The measured sections that gained were 21 to 30 pages of real text.
        svc = _service(limit=None)
        _set_pages(svc, _pages(30, chars=1300))  # ~330 tokens a page, ~9,900 total
        assert _shards(svc) == 0

    def test_a_section_over_the_ceiling_is_sharded_whatever_its_text(self):
        svc = _service(limit=None)
        _set_pages(svc, _pages(40, chars=1000))  # ~10,000 tokens over 40 pages
        assert _shards(svc) == 8

    def test_zero_removes_the_ceiling(self):
        svc = _service(limit=None)
        svc.config.extraction.agentic.single_agent_page_limit = 0
        _set_pages(svc, _pages(40, chars=1000))
        assert _shards(svc) == 0

    def test_more_low_text_pages_than_one_agent_may_open_are_sharded(self):
        # 25 scanned pages with a few words of OCR each: ~250 tokens in all, so the
        # token limit alone sends them to one agent, which may open 20 page images.
        svc = _service(limit=None)
        _set_pages(svc, _pages(25, chars=40))
        assert svc.config.extraction.agentic.max_images_per_agent == 20
        assert _shards(svc) > 0

    def test_low_text_pages_within_the_image_cap_go_to_one_agent(self):
        svc = _service(limit=None)
        _set_pages(svc, _pages(20, chars=40))
        assert _shards(svc) == 0

    def test_an_unlimited_image_cap_does_not_count_low_text_pages(self):
        svc = _service(limit=None)
        svc.config.extraction.agentic.max_images_per_agent = 0
        _set_pages(svc, _pages(25, chars=40))
        assert _shards(svc) == 0
