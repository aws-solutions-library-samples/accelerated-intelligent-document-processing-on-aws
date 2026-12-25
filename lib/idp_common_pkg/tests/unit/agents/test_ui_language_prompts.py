# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The web UI's language in the Quick Start and Agent Chat prompts.

Each agent is built for real with the model and ``strands.Agent`` replaced, and the
system prompt it was given is read back. English, and anything that is not a
translated UI language, must leave the prompt exactly as it was.
"""

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from idp_common.ui_language import language_instruction

pytestmark = pytest.mark.unit


def _quick_start_prompt(**kwargs) -> str:
    from idp_common.agents.quick_start import agent as quick_start

    with (
        patch.object(
            quick_start, "create_strands_bedrock_model", return_value=MagicMock()
        ),
        patch.object(quick_start.strands, "Agent") as agent_class,
    ):
        quick_start.create_quick_start_agent(
            session=MagicMock(), model_id="model", **kwargs
        )
    return agent_class.call_args.kwargs["system_prompt"]


def _orchestrator(monkeypatch, **kwargs):
    """The orchestrator's prompt, and the kwargs its sub-agent is created with."""
    from idp_common.agents.factory import agent_factory
    from idp_common.agents.orchestrator import agent as orch

    created = []

    @contextmanager
    def create_agent(agent_id, **sub_kwargs):
        created.append(sub_kwargs)

        class _Sub:
            async def stream_async(self, _query):
                yield {"result": "42 documents"}

        yield _Sub()

    captured = {}

    def fake_agent(**agent_kwargs):
        captured.update(agent_kwargs)
        return object()

    monkeypatch.setattr(agent_factory, "create_agent", create_agent)
    with (
        patch.object(orch, "tool", lambda f: f),
        patch.object(orch, "create_strands_bedrock_model", lambda **_: object()),
        patch.object(orch, "get_chat_companion_model_id", lambda: "model"),
        patch.object(orch.strands, "Agent", fake_agent),
    ):
        orch.create_orchestrator_agent(
            config={}, session=None, agent_ids=["Analytics-Agent"], **kwargs
        )
    return captured, created


@pytest.mark.parametrize("ui_locale", [None, "en", "en-XA", "fr-ca", "<b>"])
def test_quick_start_prompt_is_unchanged_for_english_and_unknown_values(ui_locale):
    from idp_common.agents.quick_start import agent as quick_start

    assert _quick_start_prompt(ui_locale=ui_locale) == quick_start.SYSTEM_PROMPT


def test_quick_start_in_french_answers_in_french_with_the_french_labels():
    from idp_common.agents.quick_start import agent as quick_start

    prompt = _quick_start_prompt(ui_locale="fr-CA")
    assert prompt == quick_start.SYSTEM_PROMPT + language_instruction("fr-CA")
    assert "Write every reply in Français (Canada) (fr-CA)" in prompt
    assert '"Test Set Generator": "Générateur de jeux de tests"' in prompt
    assert '"Test Studio": "Studio de test"' in prompt


@pytest.mark.parametrize("ui_locale", [None, "en", "ko-KR"])
def test_orchestrator_prompt_is_unchanged_for_english_and_unknown_values(
    monkeypatch, ui_locale
):
    english, _ = _orchestrator(monkeypatch)
    other, _ = _orchestrator(monkeypatch, ui_locale=ui_locale)
    assert other["system_prompt"] == english["system_prompt"]
    assert "# Language" not in english["system_prompt"]


def test_orchestrator_in_korean_answers_in_korean(monkeypatch):
    english, _ = _orchestrator(monkeypatch)
    korean, _ = _orchestrator(monkeypatch, ui_locale="ko")
    assert korean["system_prompt"] == english["system_prompt"] + language_instruction(
        "ko"
    )
    assert '"Agent Chat": "에이전트 채팅"' in korean["system_prompt"]


def test_the_language_is_not_forwarded_to_sub_agents(monkeypatch):
    # The orchestrator writes every reply, so it alone is told the language; a
    # sub-agent creator does not take the argument.
    import asyncio

    captured, created = _orchestrator(monkeypatch, ui_locale="fr-CA")
    tool = captured["tools"][0]

    async def run():
        async for _ in tool("q"):
            pass

    asyncio.run(run())
    assert created and all("ui_locale" not in kwargs for kwargs in created)
