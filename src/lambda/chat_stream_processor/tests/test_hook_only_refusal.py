# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The agent chat processor refuses every turn while the active profile is hook-only.

#2611. Quick Start and the companion chat call Bedrock through Strands agents,
which cannot go through a LambdaHook. Run against both copies of the processor
(the deployed function, reached through the agent_chat resolver, and the copy
vendored into the streaming endpoint), with the real
``idp_common.config.hook_only`` rule; only its reading of the active profile is
replaced. The agent factory is the recorder from ``test_processor_session_owner``,
so "no agent was built" is what proves no model was called.
"""

from __future__ import annotations

import pytest

pytest.importorskip("idp_common.config.hook_only")

from test_processor_session_owner import (  # noqa: E402,F401
    A,
    _event,
    _stored,
    hook_only,
    world,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def turn(world):  # noqa: F811
    """``world``: both processor copies against moto, with the recording factory."""
    return world


@pytest.fixture
def hook_only_active(monkeypatch):
    """Set whether the active profile reads as hook-only."""
    hook_only.reset_cache()
    state = {"on": True}
    monkeypatch.setattr(
        hook_only,
        "active_profile_requires_lambda_hook",
        lambda config_table_name=None: state["on"],
    )
    yield state
    hook_only.reset_cache()


def _admin(sid, **extra):
    event = _event(A, sid, **extra)
    event["identity"]["claims"]["cognito:groups"] = ["Admin"]
    return event


def _assistant_replies(turn, sid):
    return [m["content"] for m in _stored(turn, sid) if m["role"] == "assistant"]


def test_a_rest_chat_turn_is_refused_with_the_message_as_its_reply(
    turn, hook_only_active
):
    # The REST path: the resolver stored the user message and has returned, so
    # the refusal reaches the user only as the stored reply getChatMessages reads.
    result = turn.processor.handler(_event(A, "s-rest", persistUserMessage=False), None)
    message = hook_only.refusal_message("agent_companion_chat")
    assert result == {"statusCode": 409, "body": message}
    assert turn.factory.calls == []
    assert _assistant_replies(turn, "s-rest") == [message]
    assert [m["role"] for m in _stored(turn, "s-rest")] == ["assistant"]


def test_an_unconfirmed_policy_refuses_the_turn_as_a_503_saying_retry(
    turn, monkeypatch
):
    """#2765: the profile could not be read and nothing is known of it. The turn
    does not run, and its reply says to retry rather than that the profile is
    hook-only."""
    hook_only.reset_cache()
    monkeypatch.setattr(
        hook_only,
        "active_profile_hook_only_state",
        lambda config_table_name=None, region=None: hook_only.POLICY_UNCONFIRMED,
    )
    try:
        result = turn.processor.handler(
            _event(A, "s-unc", persistUserMessage=False), None
        )
    finally:
        hook_only.reset_cache()
    message = str(hook_only.HookOnlyPolicyUnconfirmed("agent_companion_chat"))
    assert result == {"statusCode": 503, "body": message}
    assert turn.factory.calls == []
    assert _assistant_replies(turn, "s-unc") == [message]


def test_a_quick_start_turn_is_refused_as_quick_start(turn, hook_only_active):
    result = turn.processor.handler(
        _admin("s-qs", method="quick_start", persistUserMessage=False), None
    )
    message = hook_only.refusal_message("quick_start")
    assert result == {"statusCode": 409, "body": message}
    assert turn.factory.calls == []
    assert _assistant_replies(turn, "s-qs") == [message]
    key = {"userId": A["email"], "sessionId": "s-qs"}
    assert turn.sessions.get_item(Key=key)["Item"]["surface"] == "quick_start"


def test_a_turn_with_a_sink_gets_the_refusal_as_an_error_frame(turn, hook_only_active):
    frames = []

    def sink(session_id, content, method, is_processing=True, tool_metadata=None):
        frames.append((session_id, content, method, is_processing))

    turn.processor.set_sink(sink)
    try:
        turn.processor.handler(_event(A, "s-sink"), None)
    finally:
        turn.processor.set_sink(None)
    message = hook_only.refusal_message("agent_companion_chat")
    assert frames == [("s-sink", message, "assistant_error", False)]
    assert turn.factory.calls == []
    # The stream path stores the user message itself.
    assert [m["role"] for m in _stored(turn, "s-sink")] == ["user", "assistant"]


def test_a_caller_outside_the_groups_is_still_refused_as_unauthorized(
    turn, hook_only_active
):
    event = _event(A, "s-grp")
    event["identity"] = {"claims": {"cognito:groups": ["Reviewer"], "sub": A["sub"]}}
    with pytest.raises(PermissionError):
        turn.processor.handler(event, None)
    assert _stored(turn, "s-grp") == []


def test_with_the_setting_off_the_turn_reaches_the_agents(turn, hook_only_active):
    hook_only_active["on"] = False
    result = turn.processor.handler(_event(A, "s-off"), None)
    assert result["statusCode"] == 200
    assert len(turn.factory.calls) == 1
    assert _assistant_replies(turn, "s-off") == ["the answer"]


def test_with_no_configuration_table_the_turn_reaches_the_agents(turn, monkeypatch):
    # The real reader, unpatched: no table means no hook-only profile is active.
    hook_only.reset_cache()
    monkeypatch.delenv("CONFIGURATION_TABLE_NAME", raising=False)
    try:
        assert turn.processor.handler(_event(A, "s-none"), None)["statusCode"] == 200
    finally:
        hook_only.reset_cache()
    assert len(turn.factory.calls) == 1
