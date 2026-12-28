# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Which session a chat request with an opt-in agent may continue.

The property under test: **an orchestrator built with an opt-in agent (the Code
Intelligence Agent or an External MCP agent) never loads a session's earlier
turns.** Building an orchestrator reads the session's memory back by session id,
and the earlier turns may hold Analytics or Error Analyzer results, which the
opt-in agent would then be asked about. The Agent Chat processors keep a durable
per-session flag for that; the SDK has none, so it builds an opt-in orchestrator
only for a session it has just generated, keeps it for the processor's life, and
refuses (``ChatSessionRefusedError``) any request that would otherwise need one
for a session with history.

The agent framework is replaced by a stand-in that models conversation memory:
a dictionary shared by every processor in the test, so a second processor plays
another process writing to the same memory table. Each orchestrator records the
turns it loaded when it was built, which is what the property is asserted on.
Nothing here reaches AWS; the stand-in modules are put in ``sys.modules`` under
the names the processor imports, as ``test_search_and_chat_processors.py``
explains.
"""

from __future__ import annotations

import asyncio
import random
import sys
import types
from contextlib import contextmanager

import pytest

from idp_sdk import ChatSession, ChatSessionRefusedError, IDPClient, IDPProcessingError

REGION = "us-east-1"
STACK = "idp-stack"

CODE_INTELLIGENCE = "Code-Intelligence-Agent"
REMOTE_TOOLS = "Remote-Tools-Agent"
OPT_IN_AGENT_IDS = frozenset({CODE_INTELLIGENCE, REMOTE_TOOLS})

#: A registry with both data agents and one opt-in agent of each kind. The Code
#: Intelligence Agent is left without ``opt_in`` on purpose: the selection
#: recognises it by id too, and this keeps that path exercised.
REGISTRY = [
    {"agent_id": "Analytics-Agent", "agent_name": "Analytics Agent"},
    {"agent_id": "Error-Analyzer-Agent", "agent_name": "Error Analyzer Agent"},
    {"agent_id": CODE_INTELLIGENCE, "agent_name": "Code Intelligence Agent"},
    {
        "agent_id": REMOTE_TOOLS,
        "agent_name": "Remote Tools Agent",
        "opt_in": "external_mcp",
    },
]

UNKNOWN_WITH_EXTERNAL_MCP = (
    "Session 'elsewhere-1' was not started by this client, so it cannot be "
    "continued with the External MCP agents. A session that includes the Code "
    "Intelligence Agent or External MCP agents can be continued only by the "
    "client that started it, in the same process: the SDK cannot tell whether "
    "earlier turns of a session it did not start returned Analytics or Error "
    "Analyzer results, which would reach the opt-in agent. Omit session_id to "
    "start a new session with these agents."
)


class _Orchestrator:
    """One conversational orchestrator: what it loaded, and what it was asked."""

    def __init__(self, memory, session_id, agent_ids, session_gate):
        self._memory = memory
        self.session_id = session_id
        self.agent_ids = list(agent_ids)
        self.session_gate = session_gate
        #: The session's turns as they were when this orchestrator was built.
        self.loaded = list(memory.get(session_id, []))
        self.prompts: list[str] = []

    @property
    def opt_in(self) -> bool:
        return bool(OPT_IN_AGENT_IDS & set(self.agent_ids))

    def stream_async(self, prompt):
        self.prompts.append(prompt)
        # Every turn is written back to the session's memory, as the memory hook
        # does; any turn may hold a data agent's result.
        self._memory.setdefault(self.session_id, []).append(prompt)

        async def _events():
            yield {"data": f"answer to {prompt}"}
            yield {"result": {"stop_reason": "end_turn"}}

        return _events()


class _Factory:
    def __init__(self):
        self.memory: dict[str, list[str]] = {}
        self.built: list[_Orchestrator] = []

    def list_available_agents(self):
        return [dict(entry) for entry in REGISTRY]

    def create_conversational_orchestrator(
        self, *, agent_ids, session_id, config, session, user_id, session_gate
    ):
        orchestrator = _Orchestrator(self.memory, session_id, agent_ids, session_gate)
        self.built.append(orchestrator)
        return orchestrator


@contextmanager
def _agent_framework(monkeypatch):
    factory = _Factory()
    factory_module = types.ModuleType("idp_common.agents.factory")
    factory_module.agent_factory = factory
    config_module = types.ModuleType("idp_common.agents.analytics.config")
    config_module.get_analytics_config = lambda: object()
    monkeypatch.setitem(sys.modules, "idp_common.agents.factory", factory_module)
    monkeypatch.setitem(
        sys.modules, "idp_common.agents.analytics.config", config_module
    )
    yield factory


def _processor():
    from idp_sdk._core.chat_processor import ChatProcessor

    proc = ChatProcessor(stack_name=STACK, region=REGION)
    proc._env_ready = True
    return proc


def _client(proc):
    """An ``IDPClient`` whose chat operations use ``proc`` for ``STACK``."""
    client = IDPClient(stack_name=STACK, region=REGION)
    client.chat._processor_cache[STACK] = proc
    return client


def _assert_no_opt_in_orchestrator_loaded_history(factory):
    leaked = [
        (o.session_id, o.agent_ids, o.loaded)
        for o in factory.built
        if o.opt_in and o.loaded
    ]
    assert leaked == [], f"opt-in orchestrators built over earlier turns: {leaked}"


@pytest.mark.unit
class TestRefusal:
    def test_an_opt_in_on_an_unknown_session_is_refused_with_its_reason(
        self, aws_credentials, monkeypatch
    ):
        """The session may hold another process's Analytics results."""
        with _agent_framework(monkeypatch) as factory:
            factory.memory["elsewhere-1"] = ["how many documents failed?"]
            proc = _processor()

            with pytest.raises(ChatSessionRefusedError) as refused:
                proc.send_message(
                    "and what does the external tool say?",
                    session_id="elsewhere-1",
                    enable_external_mcp_agents=True,
                )

            assert str(refused.value) == UNKNOWN_WITH_EXTERNAL_MCP
            assert factory.built == []
            assert proc.session_id is None
            assert factory.memory["elsewhere-1"] == ["how many documents failed?"]

    def test_code_intelligence_on_an_unknown_session_is_refused_too(
        self, aws_credentials, monkeypatch
    ):
        with _agent_framework(monkeypatch) as factory:
            with pytest.raises(ChatSessionRefusedError) as refused:
                _processor().send_message(
                    "q", session_id="elsewhere-1", enable_code_intelligence=True
                )

            assert str(refused.value).startswith(
                "Session 'elsewhere-1' was not started by this client, so it "
                "cannot be continued with the Code Intelligence Agent. "
            )
            assert factory.built == []

    def test_a_plain_request_still_continues_an_unknown_session(
        self, aws_credentials, monkeypatch
    ):
        """No opt-in agent, nothing to protect: the SDK's behaviour before."""
        with _agent_framework(monkeypatch) as factory:
            factory.memory["elsewhere-1"] = ["earlier turn"]
            proc = _processor()

            reply = proc.send_message("q", session_id="elsewhere-1")

            assert reply.session_id == "elsewhere-1"
            (built,) = factory.built
            assert built.loaded == ["earlier turn"]
            assert not built.opt_in

    @pytest.mark.parametrize(
        ("started", "requested", "message"),
        [
            (
                {},
                {"enable_external_mcp_agents": True},
                "was started with no opt-in agents, and this request asks for "
                "the External MCP agents.",
            ),
            (
                {"enable_external_mcp_agents": True},
                {},
                "was started with the External MCP agents, and this request "
                "asks for no opt-in agents.",
            ),
            (
                {"enable_code_intelligence": True},
                {"enable_external_mcp_agents": True},
                "was started with the Code Intelligence Agent, and this request "
                "asks for the External MCP agents.",
            ),
            (
                {"enable_code_intelligence": True, "enable_external_mcp_agents": True},
                {"enable_external_mcp_agents": True},
                "was started with the Code Intelligence Agent and the External "
                "MCP agents, and this request asks for the External MCP agents.",
            ),
        ],
    )
    def test_a_session_started_here_is_continued_only_with_its_opt_ins(
        self, aws_credentials, monkeypatch, started, requested, message
    ):
        with _agent_framework(monkeypatch) as factory:
            proc = _processor()
            first = proc.send_message("how many documents failed?", **started)
            built_before = list(factory.built)

            with pytest.raises(ChatSessionRefusedError) as refused:
                proc.send_message(
                    "what does the tool say?",
                    session_id=first.session_id,
                    **requested,
                )

            assert str(refused.value) == (
                f"Session '{first.session_id}' {message} A session keeps the "
                "agents it was started with; omit session_id to start a new "
                "session with these agents."
            )
            assert factory.built == built_before
            assert proc.session_id == first.session_id

    def test_another_client_in_the_same_process_cannot_continue_it(
        self, aws_credentials, monkeypatch
    ):
        """Only the processor that started a session holds its orchestrator."""
        with _agent_framework(monkeypatch) as factory:
            first = _processor().send_message("q", enable_external_mcp_agents=True)

            with pytest.raises(ChatSessionRefusedError):
                _processor().send_message(
                    "q2",
                    session_id=first.session_id,
                    enable_external_mcp_agents=True,
                )

            assert len(factory.built) == 1

    def test_the_client_raises_the_refusal_unwrapped(
        self, aws_credentials, monkeypatch
    ):
        """A refusal is not a failed request: it is its own error type."""
        with _agent_framework(monkeypatch):
            client = _client(_processor())

            with pytest.raises(ChatSessionRefusedError) as refused:
                client.chat.send_message(
                    "q", session_id="elsewhere-1", enable_external_mcp_agents=True
                )

            assert not isinstance(refused.value, IDPProcessingError)
            assert str(refused.value) == UNKNOWN_WITH_EXTERNAL_MCP

    def test_stream_message_refuses_before_anything_is_streamed(
        self, aws_credentials, monkeypatch
    ):
        with _agent_framework(monkeypatch) as factory:
            client = _client(_processor())

            with pytest.raises(ChatSessionRefusedError, match="elsewhere-1"):
                client.chat.stream_message(
                    "q", session_id="elsewhere-1", enable_code_intelligence=True
                )

            assert factory.built == []


@pytest.mark.unit
class TestContinuation:
    def test_a_matching_session_continues_on_the_same_orchestrator(
        self, aws_credentials, monkeypatch
    ):
        with _agent_framework(monkeypatch) as factory:
            proc = _processor()

            first = proc.send_message("q1", enable_external_mcp_agents=True)
            second = proc.send_message(
                "q2", session_id=first.session_id, enable_external_mcp_agents=True
            )

            assert second.session_id == first.session_id
            assert second.response == "answer to q2"
            (built,) = factory.built
            assert built.prompts == ["q1", "q2"]
            assert built.loaded == []
            assert REMOTE_TOOLS in built.agent_ids
            assert "Remote Tools Agent" in second.agent_names

    def test_a_session_returned_to_is_never_rebuilt_and_keeps_its_gate(
        self, aws_credentials, monkeypatch
    ):
        """Rebuilding would load the session's memory behind a fresh, open gate."""
        with _agent_framework(monkeypatch) as factory:
            proc = _processor()
            first = proc.send_message("q1", enable_external_mcp_agents=True)
            (opt_in_orchestrator,) = factory.built
            # Analytics returned a result in that session's first turn.
            opt_in_orchestrator.session_gate.note_data_result("Analytics-Agent")

            proc.send_message("elsewhere", session_id="other-session")
            proc.send_message("plain", session_id="other-session")
            back = proc.send_message(
                "q2", session_id=first.session_id, enable_external_mcp_agents=True
            )

            assert back.session_id == first.session_id
            assert [o.session_id for o in factory.built] == [
                first.session_id,
                "other-session",
            ]
            assert opt_in_orchestrator.prompts == ["q1", "q2"]
            assert not opt_in_orchestrator.session_gate.allows(REMOTE_TOOLS)

    def test_no_session_id_continues_the_current_session_when_opt_ins_match(
        self, aws_credentials, monkeypatch
    ):
        with _agent_framework(monkeypatch) as factory:
            proc = _processor()

            first = proc.send_message("q1", enable_code_intelligence=True)
            second = proc.send_message("q2", enable_code_intelligence=True)

            assert second.session_id == first.session_id
            assert len(factory.built) == 1

    def test_no_session_id_with_other_opt_ins_starts_a_new_session(
        self, aws_credentials, monkeypatch
    ):
        """It must not reuse the current session, whose turns may hold results."""
        with _agent_framework(monkeypatch) as factory:
            proc = _processor()

            plain = proc.send_message("how many failed?")
            opted = proc.send_message("ask the tool", enable_external_mcp_agents=True)

            assert opted.session_id != plain.session_id
            assert opted.session_id.startswith("sdk-")
            assert [o.loaded for o in factory.built] == [[], []]

    def test_start_session_always_starts_a_new_one(self, aws_credentials, monkeypatch):
        with _agent_framework(monkeypatch) as factory:
            client = _client(_processor())

            one = client.chat.start_session(
                enable_external_mcp_agents=True, session_prefix="cli"
            )
            two = client.chat.start_session(enable_external_mcp_agents=True)

            assert isinstance(one, ChatSession)
            assert one.session_id.startswith("cli-")
            assert len(one.session_id) == len("cli-") + 12
            assert two.session_id.startswith("sdk-")
            assert one.session_id != two.session_id
            assert "Remote Tools Agent" in one.agent_names
            assert [o.session_id for o in factory.built] == [
                one.session_id,
                two.session_id,
            ]

    def test_a_started_session_is_streamed_with_its_opt_ins(
        self, aws_credentials, monkeypatch
    ):
        """The route ``idp-cli chat`` takes: start a session, then stream turns."""
        with _agent_framework(monkeypatch) as factory:
            client = _client(_processor())
            session = client.chat.start_session(enable_code_intelligence=True)

            async def _turn(prompt):
                return [
                    event
                    async for event in client.chat.stream_message(
                        prompt,
                        session_id=session.session_id,
                        enable_code_intelligence=True,
                    )
                ]

            events = asyncio.run(_turn("q1"))
            asyncio.run(_turn("q2"))

            assert events[0] == {"data": "answer to q1"}
            (built,) = factory.built
            assert built.prompts == ["q1", "q2"]


@pytest.mark.unit
class TestStreamMessage:
    def test_a_later_call_naming_another_session_or_opt_ins_is_refused(
        self, aws_credentials, monkeypatch
    ):
        """Every call is checked, not only the first one of a client."""
        with _agent_framework(monkeypatch) as factory:
            client = _client(_processor())
            plain = client.chat.start_session()
            opted = client.chat.start_session(enable_external_mcp_agents=True)

            with pytest.raises(ChatSessionRefusedError, match="was started with no"):
                client.chat.stream_message(
                    "q",
                    session_id=plain.session_id,
                    enable_external_mcp_agents=True,
                )
            with pytest.raises(ChatSessionRefusedError, match="asks for no opt-in"):
                client.chat.stream_message("q", session_id=opted.session_id)

            assert len(factory.built) == 2
            assert [o.prompts for o in factory.built] == [[], []]

    def test_the_stream_belongs_to_the_session_checked_when_it_was_called(
        self, aws_credentials, monkeypatch
    ):
        """Iterating later, after another session became current, changes nothing.

        The orchestrator is bound when ``stream_message`` is called, so a plain
        session opened between the call and the first event cannot receive a
        prompt meant for the opt-in session, nor the other way round.
        """
        with _agent_framework(monkeypatch) as factory:
            client = _client(_processor())
            opted = client.chat.start_session(enable_external_mcp_agents=True)
            events = client.chat.stream_message(
                "for the tool",
                session_id=opted.session_id,
                enable_external_mcp_agents=True,
            )
            client.chat.send_message("plain question", session_id="other-session")

            async def _drain():
                return [event async for event in events]

            asyncio.run(_drain())

            by_session = {o.session_id: o.prompts for o in factory.built}
            assert by_session == {
                opted.session_id: ["for the tool"],
                "other-session": ["plain question"],
            }


@pytest.mark.unit
@pytest.mark.parametrize(
    "opt_ins", [{}, {"enable_external_mcp_agents": True}], ids=["plain", "opt-in"]
)
def test_a_session_takes_several_turns_on_a_real_strands_agent(
    aws_credentials, monkeypatch, opt_ins
):
    """Strands holds an agent's invocation lock until its stream is closed.

    ``send_message`` stops reading at the ``result`` event, so unless the stream
    is closed there every turn after the first raises ``ConcurrencyException``,
    which the stand-in orchestrators above cannot show because they have no
    lock. This drives a real ``strands.Agent`` with a text-only model.
    """
    from strands import Agent
    from strands.models import Model

    class _TextModel(Model):
        def update_config(self, **model_config):
            pass

        def get_config(self):
            return {}

        async def structured_output(self, *args, **kwargs):
            raise NotImplementedError
            yield  # pragma: no cover

        async def stream(self, messages, tool_specs=None, system_prompt=None, **kw):
            yield {"messageStart": {"role": "assistant"}}
            yield {"contentBlockStart": {"start": {}}}
            yield {"contentBlockDelta": {"delta": {"text": f"turn {len(messages)}"}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}

    agents = []

    class _StrandsFactory(_Factory):
        def create_conversational_orchestrator(self, **kwargs):
            agent = Agent(model=_TextModel(), callback_handler=None)
            agents.append(agent)
            return agent

    factory = _StrandsFactory()
    factory_module = types.ModuleType("idp_common.agents.factory")
    factory_module.agent_factory = factory
    config_module = types.ModuleType("idp_common.agents.analytics.config")
    config_module.get_analytics_config = lambda: object()
    monkeypatch.setitem(sys.modules, "idp_common.agents.factory", factory_module)
    monkeypatch.setitem(
        sys.modules, "idp_common.agents.analytics.config", config_module
    )
    proc = _processor()

    first = proc.send_message("q1", **opt_ins)
    replies = [
        proc.send_message(f"q{n}", session_id=first.session_id, **opt_ins)
        for n in (2, 3)
    ]

    assert [first.response, *(r.response for r in replies)] == [
        "turn 1",
        "turn 3",
        "turn 5",
    ]
    assert len(agents) == 1


@pytest.mark.unit
def test_streaming_before_a_session_is_open_is_an_error(aws_credentials):
    from idp_sdk._core.chat_processor import ChatProcessor

    with pytest.raises(RuntimeError, match="No chat session is open"):
        ChatProcessor(stack_name=STACK, region=REGION).stream_events("q")


@pytest.mark.unit
def test_the_turn_is_recorded_as_the_operators_and_only_within_each_step(
    aws_credentials, monkeypatch
):
    """The agents' tools refuse a turn with no recorded caller; the SDK runs with
    the operator's own credentials and records that while the orchestrator runs,
    and not while the caller's own code handles an event."""
    from idp_common.agents.common import caller_context

    seen = {}

    class _LimitsReadingOrchestrator:
        def stream_async(self, prompt):
            async def _events():
                seen["inside"] = caller_context.reporting_limits()
                yield {"data": "ok"}

            return _events()

    from idp_sdk._core.chat_processor import ChatProcessor

    proc = ChatProcessor(stack_name=STACK, region=REGION)
    proc._orchestrator = _LimitsReadingOrchestrator()

    async def _consume():
        async for _event in proc.stream_events("q"):
            with pytest.raises(PermissionError):
                caller_context.reporting_limits()
            seen["between"] = True

    asyncio.run(_consume())

    assert seen["inside"].unrestricted
    assert seen["between"]


@pytest.mark.unit
def test_no_sequence_of_requests_builds_an_opt_in_agent_over_earlier_turns(
    aws_credentials, monkeypatch
):
    """The property itself, over a fixed-seed random walk of requests.

    Two processors share one memory, so each is the other process. Every request
    picks a processor, a session (none, one either processor has used, or one
    neither has) and a combination of opt-ins, and either succeeds or is refused.
    After the walk, no orchestrator built with an opt-in agent loaded any turn.
    """
    rng = random.Random(2282)
    opt_in_choices = [
        {},
        {"enable_code_intelligence": True},
        {"enable_external_mcp_agents": True},
        {"enable_code_intelligence": True, "enable_external_mcp_agents": True},
    ]
    with _agent_framework(monkeypatch) as factory:
        factory.memory["foreign"] = ["a result from somewhere else"]
        processors = [_processor(), _processor()]
        seen_ids = ["foreign"]
        outcomes = {"sent": 0, "refused": 0}

        for step in range(400):
            proc = rng.choice(processors)
            session_id = rng.choice([None, None, *seen_ids])
            opt_ins = rng.choice(opt_in_choices)
            try:
                reply = proc.send_message(
                    f"turn {step}", session_id=session_id, **opt_ins
                )
            except ChatSessionRefusedError:
                outcomes["refused"] += 1
                continue
            outcomes["sent"] += 1
            if reply.session_id not in seen_ids:
                seen_ids.append(reply.session_id)

        # The walk exercised both outcomes and built opt-in orchestrators.
        assert outcomes["sent"] > 50
        assert outcomes["refused"] > 50
        assert sum(o.opt_in for o in factory.built) > 10
        _assert_no_opt_in_orchestrator_loaded_history(factory)
