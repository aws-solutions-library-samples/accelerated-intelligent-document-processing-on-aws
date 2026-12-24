# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The view_image tool can open any page, at most ``max_distinct_pages`` of them (#2872).

Before #2872 the tool was handed only the first ``max_images_per_agent`` pages,
so a drawing on page 22 of a 27-page section was out of reach. The tool now gets
every page, and the setting bounds how many DIFFERENT pages it may open.
"""

import io
from typing import Any

import pytest
from PIL import Image

agentic = pytest.importorskip(
    "idp_common.extraction.agentic_idp",
    reason="strands-agents not installed (a stub does not count)",
)

pytestmark = pytest.mark.unit


def _png(shade: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (2, 2), (shade, shade, shade)).save(buf, format="PNG")
    return buf.getvalue()


def _pages(n: int) -> list[bytes]:
    return [_png(i) for i in range(n)]


def _view(tool: Any, index: int) -> dict:
    return tool(image_index=index, agent=None)


def _returned_bytes(result: dict) -> bytes:
    return result["content"][0]["image"]["source"]["bytes"]


def test_a_page_past_the_limit_can_be_opened():
    pages = _pages(25)
    tool = agentic.create_view_image_tool(pages, max_distinct_pages=20)
    assert _returned_bytes(_view(tool, 21)) == pages[21]


def test_no_more_than_the_limit_of_different_pages():
    pages = _pages(10)
    tool = agentic.create_view_image_tool(pages, max_distinct_pages=3)
    for index in (7, 2, 9):
        assert _view(tool, index)["status"] == "success"
    with pytest.raises(ValueError, match="at most 3 different pages"):
        _view(tool, 4)


def test_a_page_already_opened_can_be_opened_again_at_the_limit():
    pages = _pages(10)
    tool = agentic.create_view_image_tool(pages, max_distinct_pages=2)
    _view(tool, 8)
    _view(tool, 1)
    assert _returned_bytes(_view(tool, 8)) == pages[8]


def test_zero_means_no_limit():
    pages = _pages(30)
    tool = agentic.create_view_image_tool(pages, max_distinct_pages=0)
    for index in range(30):
        assert _returned_bytes(_view(tool, index)) == pages[index]


def test_an_index_outside_the_section_is_refused_without_using_the_budget():
    pages = _pages(3)
    tool = agentic.create_view_image_tool(pages, max_distinct_pages=1)
    with pytest.raises(ValueError, match="Valid range: 0-2"):
        _view(tool, 3)
    with pytest.raises(ValueError, match="Valid range"):
        _view(tool, -1)
    assert _view(tool, 2)["status"] == "success"


def test_the_agent_gets_the_limit_from_max_images_per_agent(monkeypatch):
    """structured_output_async registers the tool with the configured bound."""
    from idp_common.config.models import IDPConfig

    seen: dict[str, Any] = {}
    real = agentic.create_view_image_tool

    def spy(page_images, max_distinct_pages=0):
        seen["pages"] = len(page_images)
        seen["limit"] = max_distinct_pages
        return real(page_images, max_distinct_pages=max_distinct_pages)

    monkeypatch.setattr(agentic, "create_view_image_tool", spy)

    class _Stop(Exception):
        pass

    def _no_agent(*args, **kwargs):
        raise _Stop

    monkeypatch.setattr(agentic, "Agent", _no_agent)
    config = IDPConfig.model_validate(
        {"extraction": {"agentic": {"max_images_per_agent": 7}}}
    )
    from pydantic import BaseModel

    class _M(BaseModel):
        a: str | None = None

    import asyncio

    with pytest.raises(_Stop):
        asyncio.run(
            agentic.structured_output_async(
                model_id="us.anthropic.claude-sonnet-5",
                data_format=_M,
                prompt="x",
                config=config,
                page_images=_pages(30),
                attach_page_images=False,
            )
        )
    assert seen == {"pages": 30, "limit": 7}
