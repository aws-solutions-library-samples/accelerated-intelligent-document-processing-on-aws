# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""#2873: a section one agent can read whole is not sharded, when asked.

Advanced extraction shards every five pages even when one agent could read the
whole section, so a value that depends on two parts of the document (a total
governed by a rule on another page) has no agent that can work it out.
``extraction.agentic.single_agent_token_limit`` sends a section with no more
OCR text than the limit to one agent. It is opt-in (0, the default, keeps
today's sharding), and it is clamped to what the extraction model's context
window leaves for page text.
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


def test_off_by_default():
    assert AgenticConfig().single_agent_token_limit == 0
    assert IDPConfig().extraction.agentic.single_agent_token_limit == 0
    svc = _service(limit=None)
    _set_pages(svc, _pages(20))
    assert _shards(svc) == 4  # 20 pages at 5 a shard, as before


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


def test_the_shipped_defaults_declare_it_off():
    from pathlib import Path

    import yaml

    path = (
        Path(__file__).resolve().parents[3]
        / "idp_common/config/system_defaults/base-extraction.yaml"
    )
    data = yaml.safe_load(path.read_text())
    assert data["extraction"]["agentic"]["single_agent_token_limit"] == 0


def test_a_200k_context_model_gets_a_much_lower_effective_limit():
    """On a 200K-context model the room left for page text, after the output and
    image reserves, is far below the 150,000 used with a 1M-context model."""
    small = _service(limit=150_000, model="us.anthropic.claude-sonnet-5")
    large = _service(limit=150_000, model="us.anthropic.claude-sonnet-5-5")
    assert small._single_agent_token_limit() < 50_000
    assert large._single_agent_token_limit() == 150_000
