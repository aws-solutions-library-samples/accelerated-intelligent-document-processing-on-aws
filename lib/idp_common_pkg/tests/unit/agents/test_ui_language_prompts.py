# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The web UI's language in the Quick Start and Agent Chat prompts.

Each agent is built for real with the model and ``strands.Agent`` replaced, and the
system prompt it was given is read back. English, and anything that is not a
translated UI language, must leave the prompt exactly as it was.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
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


def _sub_agent_kwargs(monkeypatch, **kwargs):
    import asyncio

    captured, created = _orchestrator(monkeypatch, **kwargs)
    tool = captured["tools"][0]

    async def run():
        async for _ in tool("q"):
            pass

    asyncio.run(run())
    assert created
    return created


@pytest.mark.parametrize("ui_locale", ["fr-CA", "ko"])
def test_a_translated_language_is_forwarded_to_sub_agents(monkeypatch, ui_locale):
    # So the text a sub-agent streams into the tool-activity block is in it too.
    created = _sub_agent_kwargs(monkeypatch, ui_locale=ui_locale)
    assert all(kwargs["ui_locale"] == ui_locale for kwargs in created)


@pytest.mark.parametrize(
    "kwargs", [{}, {"ui_locale": None}, {"ui_locale": "en"}, {"ui_locale": "fr-ca"}]
)
def test_english_sub_agents_are_built_as_before(monkeypatch, kwargs):
    created = _sub_agent_kwargs(monkeypatch, **kwargs)
    assert all("ui_locale" not in sub for sub in created)


# The analytics prompt embeds the current time to the minute, so two builds that
# straddle a minute boundary differ. Every build here reads this one instant.
_FIXED_NOW = datetime(2026, 4, 9, 15, 14, 59, tzinfo=timezone.utc)


class _FrozenDatetime(datetime):
    """`datetime` whose `now` always returns `_FIXED_NOW`, in the zone asked."""

    @classmethod
    def now(cls, tz=None):
        return _FIXED_NOW if tz is None else _FIXED_NOW.astimezone(tz)


def _analytics_prompt(**kwargs) -> str:
    from idp_common.agents.analytics.agent import create_analytics_agent

    with (
        patch("idp_common.agents.analytics.agent.datetime", _FrozenDatetime),
        patch("idp_common.agents.analytics.agent.strands.Agent") as agent,
    ):
        create_analytics_agent(
            {
                "aws_region": "us-east-1",
                "athena_database": "db",
                "athena_output_location": "s3://b/r/",
            },
            MagicMock(),
            **kwargs,
        )
    return agent.call_args.kwargs["system_prompt"]


def _error_analyzer_prompt(**kwargs) -> str:
    from idp_common.agents.error_analyzer import agent as error_analyzer
    from idp_common.config.models import IDPConfig

    with (
        patch.object(error_analyzer, "get_config", return_value=IDPConfig()),
        patch.object(error_analyzer, "get_error_analyzer_model_id", return_value="m"),
        patch.object(
            error_analyzer, "create_strands_bedrock_model", return_value=MagicMock()
        ),
        patch.object(error_analyzer.strands, "Agent") as agent,
    ):
        error_analyzer.create_error_analyzer_agent(session=MagicMock(), **kwargs)
    return agent.call_args.kwargs["system_prompt"]


# A programmatic caller (the idp-monitor extension, the SDK) passes no ui_locale.
_ENGLISH_CALLS = [
    {},
    {"ui_locale": None},
    {"ui_locale": "en"},
    {"ui_locale": "fr-ca"},
    {"ui_locale": "<b>"},
]


@pytest.mark.parametrize("kwargs", _ENGLISH_CALLS)
def test_analytics_prompt_is_unchanged_for_english_and_unknown_values(kwargs):
    english = _analytics_prompt()
    assert _analytics_prompt(**kwargs) == english
    assert "# Language" not in english


def test_analytics_prompt_reads_the_pinned_clock():
    # If the agent stops reading the clock through its module's ``datetime``, the
    # pin above no longer applies and the comparisons here become flaky again.
    assert "3:14 PM (UTC) on April 9, 2026" in _analytics_prompt()


@pytest.mark.parametrize("locale", ["fr-CA", "ko"])
def test_analytics_in_a_translated_language_adds_the_tool_agent_block(locale):
    from idp_common.ui_language import tool_agent_language_instruction

    assert _analytics_prompt(ui_locale=locale) == (
        _analytics_prompt() + tool_agent_language_instruction(locale)
    )


@pytest.mark.parametrize("kwargs", _ENGLISH_CALLS)
def test_error_analyzer_prompt_is_the_configured_one_for_english_and_unknown_values(
    kwargs,
):
    from idp_common.config.models import IDPConfig

    configured = IDPConfig().agents.error_analyzer.system_prompt
    assert _error_analyzer_prompt(**kwargs) == configured


def test_error_analyzer_in_french_adds_the_tool_agent_block():
    from idp_common.config.models import IDPConfig
    from idp_common.ui_language import tool_agent_language_instruction

    configured = IDPConfig().agents.error_analyzer.system_prompt
    assert _error_analyzer_prompt(ui_locale="fr-CA") == (
        configured + tool_agent_language_instruction("fr-CA")
    )
