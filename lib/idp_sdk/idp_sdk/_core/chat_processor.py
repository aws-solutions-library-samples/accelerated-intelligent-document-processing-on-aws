# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Chat Processor Module

Runs the Agent Companion Chat orchestrator locally, against one stack.

The agents' tools read the stack's tables, buckets, Athena database and Region
the way a Lambda's do, by name (``TRACKING_TABLE_NAME``, ``ATHENA_DATABASE``,
``AWS_REGION``, ...), through ``idp_common.deployment_env.getenv``. A Lambda
serves one stack and sets them in its environment. This process may chat with
several stacks, or with stacks in several Regions, at once on different threads,
so a :class:`ChatProcessor` never writes them into ``os.environ``: it binds its
own stack's values with ``deployment_env.agent_scope`` around each piece of
agent work it runs (building a session's orchestrator, and each step of a turn's
stream), and a thread or task a tool starts inherits the binding through its
copied context (Strands runs a tool with a copy of the invoking context).
"""

from __future__ import annotations

import contextlib
import logging
import re
import uuid
from typing import TYPE_CHECKING, Any, AsyncGenerator, Optional

import boto3

from idp_sdk._core.region import resolve_region
from idp_sdk._core.stack_info import StackInfo
from idp_sdk.exceptions import ChatSessionRefusedError

if TYPE_CHECKING:
    from idp_sdk.models.chat import ChatResponse

logger = logging.getLogger(__name__)

#: What ``_setup_env`` reads, by the logical id or output the CloudFormation path
#: reads it from -> the contract name that carries the same value (revision 3 for
#: IdHelperChatMemoryTableName and ReportingDatabaseName, revision 1 for the rest).
CHAT_CONTRACT = {
    "ConfigurationTable": "ConfigurationTableName",
    "TrackingTable": "TrackingTableName",
    "IdHelperChatMemoryTable": "IdHelperChatMemoryTableName",
    "S3ReportingBucketName": "ReportingBucketName",
    "ReportingDatabase": "ReportingDatabaseName",
}

#: Owner of the conversation memory the SDK's local chat writes and reads.
SDK_MEMORY_OWNER = "sdk-local"

#: Prefix of a generated session id, ``<prefix>-<12 hex>``.
DEFAULT_SESSION_PREFIX = "sdk"

#: The main stack's parameter whose value the chat Lambdas get as
#: ``DATA_RETENTION_DAYS``, the period chat memory is kept after its last write.
DATA_RETENTION_PARAMETER = "DataRetentionInDays"

#: ``DataRetentionInDays``'s default in ``template.yaml``, bound when the stack's
#: own value cannot be read, so memory the SDK writes still expires
#: (``tests/unit/test_chat_memory_retention.py`` ties it to the template).
DEFAULT_DATA_RETENTION_DAYS = "365"


def _stack_retention_days(
    stack_name: str, region: Optional[str], cfn: Any, ssm: Any
) -> str:
    """The stack's ``DataRetentionInDays``, or the template's default.

    From the host's Parameter Store contract, which publishes it from revision 7
    (``stack_info.DATA_RETENTION_REVISION``), otherwise from the stack's
    parameters (``DescribeStacks``; a Terraform host's label stack shows the
    module's parameters the same way). When neither answers, or the value is not a
    positive whole number, the template's default is returned with a warning
    naming the cause, never an empty value: an empty value would write memory
    that never expires.
    """
    from idp_sdk._core.stack_info import stack_parameter

    try:
        value = stack_parameter(
            stack_name, region, DATA_RETENTION_PARAMETER, cfn=cfn, ssm=ssm
        )
    except Exception as error:  # noqa: BLE001 - fail safe to the default below
        logger.warning(
            "Could not read %s of stack %s (%s); chat memory will expire after "
            "the template's default of %s days",
            DATA_RETENTION_PARAMETER,
            stack_name,
            error,
            DEFAULT_DATA_RETENTION_DAYS,
        )
        return DEFAULT_DATA_RETENTION_DAYS
    try:
        if isinstance(value, str) and int(value) > 0:
            return str(int(value))
    except ValueError:
        pass
    logger.warning(
        "Stack %s has no usable %s (%r); chat memory will expire after the "
        "template's default of %s days",
        stack_name,
        DATA_RETENTION_PARAMETER,
        value,
        DEFAULT_DATA_RETENTION_DAYS,
    )
    return DEFAULT_DATA_RETENTION_DAYS


class ChatProcessor:
    """Runs the agent orchestrator locally for chat interactions."""

    def __init__(self, stack_name: str, region: Optional[str] = None):
        self.stack_name = stack_name
        self.region = region
        self._orchestrator = None
        self._session_id = None
        self._agent_ids: list[str] = []
        self._agent_names: list[str] = []
        self._env_ready = False
        #: The stack's values the agents read, bound around their work
        #: (``deployment_env.agent_scope``), never written to ``os.environ``.
        self._env: dict[str, str] = {}
        #: The opt-ins of every session this processor started or continued.
        self._session_opt_ins: dict[str, frozenset] = {}
        #: The orchestrator of every session started with an opt-in agent, kept
        #: for the processor's life and never rebuilt (see `open_session`).
        self._opt_in_sessions: dict[str, _LiveSession] = {}

    def _setup_env(self):
        """Discover the stack's resources and record the values its agents read.

        The values are held on this processor (``_env``) and bound with
        ``idp_common.deployment_env.agent_scope`` around the agent work it runs;
        ``os.environ`` is not changed. A value the stack has none of is recorded
        as ``""``, which the agents read as "none" rather than falling through to
        whatever the environment holds for another stack.
        """
        if self._env_ready:
            return

        info = StackInfo(self.stack_name, self.region)
        resources = info.get_resources()

        # From the host's Parameter Store contract when it publishes all of these
        # (revision 3), otherwise from the stack's resources and outputs, whole.
        contract = info.contract_values(CHAT_CONTRACT.values(), optional=())
        if contract is not None:
            table_map = {
                lid: contract[CHAT_CONTRACT[lid]]
                for lid in (
                    "ConfigurationTable",
                    "TrackingTable",
                    "IdHelperChatMemoryTable",
                )
            }
            reporting_bucket = contract[CHAT_CONTRACT["S3ReportingBucketName"]]
            reporting_db = contract[CHAT_CONTRACT["ReportingDatabase"]]
        else:
            outputs = info._get_stack_outputs()

            # Discover DynamoDB tables by logical ID
            table_map = {}
            paginator = info.cfn.get_paginator("list_stack_resources")
            for page in paginator.paginate(StackName=self.stack_name):
                for r in page.get("StackResourceSummaries", []):
                    lid = r.get("LogicalResourceId", "")
                    pid = r.get("PhysicalResourceId", "")
                    if lid in (
                        "ConfigurationTable",
                        "TrackingTable",
                        "IdHelperChatMemoryTable",
                    ):
                        table_map[lid] = pid

            reporting_bucket = outputs.get("S3ReportingBucketName", "")
            reporting_db = outputs.get("ReportingDatabase", "")
        # The Region the stack was just found in (the client `info` used), so the
        # agents' clients reach the same stack rather than a hard-coded Region's.
        resolved_region = resolve_region(self.region)

        env = {
            "AWS_STACK_NAME": self.stack_name,
            "CONFIGURATION_TABLE_NAME": table_map.get("ConfigurationTable", ""),
            "CONFIGURATION_BUCKET": resources.get("ConfigurationBucket", ""),
            "TRACKING_TABLE_NAME": table_map.get("TrackingTable", ""),
            "LOOKUP_FUNCTION_NAME": resources.get("LookupFunctionName", ""),
            "SETTINGS_PARAMETER_NAME": resources.get("SettingsParameter", ""),
            "ATHENA_DATABASE": reporting_db,
            "ATHENA_OUTPUT_LOCATION": (
                f"s3://{reporting_bucket}/athena-results/" if reporting_bucket else ""
            ),
            "ID_HELPER_CHAT_MEMORY_TABLE": table_map.get("IdHelperChatMemoryTable", ""),
            "CLOUDWATCH_LOG_GROUP_PREFIX": f"/aws/lambda/{self.stack_name}",
            "ENABLE_AGENT_MONITORING": "false",
            "STRANDS_LOG_LEVEL": "CRITICAL",
            # How long the conversation memory this chat writes is kept, as the
            # chat Lambdas get it from the stack (DataRetentionInDays).
            "DATA_RETENTION_DAYS": _stack_retention_days(
                self.stack_name, self.region, info.cfn, info.ssm
            ),
        }

        if resolved_region:
            env["AWS_REGION"] = resolved_region
            env["BEDROCK_REGION"] = resolved_region

        self._env = env
        self._env_ready = True

    def _scope(self):
        """Bind this processor's stack values for the block (see the module doc)."""
        from idp_common import deployment_env

        if not self._env:
            return contextlib.nullcontext()
        return deployment_env.agent_scope(self._env)

    def open_session(
        self,
        session_id: Optional[str] = None,
        *,
        enable_code_intelligence: bool = False,
        enable_external_mcp_agents: bool = False,
        new: bool = False,
        session_prefix: str = DEFAULT_SESSION_PREFIX,
    ) -> str:
        """Make a session the current one, starting it if need be; return its id.

        The agents are chosen, and the session gate is built, the way the Agent
        Chat processors do it (``idp_common.chat_session_agents``): the Quick
        Start agent is never included, the Code Intelligence Agent and External
        MCP agents only when asked for, and once a data agent (Analytics, Error
        Analyzer) has returned a result in a session an opt-in agent answers
        that it is not available instead of running.

        The SDK keeps no durable record of whether a session holds data-agent
        results (the Agent Chat processors keep one per signed-in user, in
        ``idp_common.chat_session_owner``, and the SDK has no such user).
        Building an orchestrator reads the session's memory back by session id,
        so one built with an opt-in agent for a session that already has turns
        would put any earlier Analytics or Error Analyzer results in front of
        that agent, behind a gate that believes there are none. So:

        * an orchestrator with an opt-in agent is built only for a new session,
          whose id is generated here as ``<session_prefix>-<12 hex>``;
        * it is kept for the life of this processor and never rebuilt, so its
          gate keeps what the session has returned;
        * a session is continued only with the opt-ins it was started with.

        Which session a call uses:

        * ``session_id`` omitted: the current session if its opt-ins match the
          request's and ``new`` is not set; otherwise a new session.
        * ``session_id`` names a session this processor started or continued:
          that session if the opt-ins match; refused if they do not.
        * ``session_id`` names any other session: with no opt-in, that session,
          built from its memory, as the SDK always has; with an opt-in, refused.

        Raises:
            ChatSessionRefusedError: the request may not continue ``session_id``.
                Nothing is built and the current session is unchanged.
        """
        from idp_common.chat_session_agents import requested_opt_ins

        opt_ins = requested_opt_ins(
            enable_code_intelligence=enable_code_intelligence,
            enable_external_mcp_agents=enable_external_mcp_agents,
        )

        if session_id is None:
            current = self._session_id
            if (
                not new
                and current is not None
                and self._session_opt_ins.get(current) == opt_ins
            ):
                return current
            generated = f"{session_prefix}-{uuid.uuid4().hex[:12]}"
            self._start(generated, opt_ins)
            return generated

        started_with = self._session_opt_ins.get(session_id)
        if started_with is None:
            if opt_ins:
                raise ChatSessionRefusedError(
                    f"Session '{session_id}' was not started by this client, so "
                    f"it cannot be continued with {_describe(opt_ins)}. A session "
                    "that includes the Code Intelligence Agent or External MCP "
                    "agents can be continued only by the client that started it, "
                    "in the same process: the SDK cannot tell whether earlier "
                    "turns of a session it did not start returned Analytics or "
                    "Error Analyzer results, which would reach the opt-in agent. "
                    "Omit session_id to start a new session with these agents."
                )
        elif started_with != opt_ins:
            raise ChatSessionRefusedError(
                f"Session '{session_id}' was started with "
                f"{_describe(started_with)}, and this request asks for "
                f"{_describe(opt_ins)}. A session keeps the agents it was "
                "started with; omit session_id to start a new session with "
                "these agents."
            )

        if session_id == self._session_id:
            return session_id
        live = self._opt_in_sessions.get(session_id)
        if live is not None:
            self._activate(session_id, live)
            return session_id
        # Only a session with no opt-in agent reaches this: built from its memory.
        self._start(session_id, opt_ins)
        return session_id

    def _start(self, session_id: str, opt_ins: frozenset) -> None:
        """Build an orchestrator for ``session_id`` and make it the current one.

        :meth:`open_session` calls this with opt-ins only for a session id it
        has just generated, so the memory the orchestrator loads is empty.
        """
        self._setup_env()
        with self._scope():
            self._build(session_id, opt_ins)

    def _build(self, session_id: str, opt_ins: frozenset) -> None:
        """:meth:`_start`'s work, inside this processor's stack binding."""
        from idp_common.agents.analytics.config import get_analytics_config
        from idp_common.agents.factory import agent_factory
        from idp_common.chat_session_agents import orchestrator_selection

        config = get_analytics_config()
        session = boto3.Session(region_name=self._env.get("AWS_REGION") or self.region)

        registered = agent_factory.list_available_agents()
        agent_ids, session_gate = orchestrator_selection(
            registered,
            opt_ins=opt_ins,
            # True of every orchestrator built here: one with an opt-in agent is
            # built only for a new session, so its memory is empty, and one
            # without has no agent for the gate to close. From then on the gate
            # records any data result the session returns, for as long as the
            # orchestrator lives, which for an opt-in session is the life of this
            # processor (`open_session`).
            holds_data_results=False,
        )
        names = {
            a["agent_id"]: a.get("agent_name") or a["agent_id"] for a in registered
        }

        orchestrator = agent_factory.create_conversational_orchestrator(
            agent_ids=agent_ids,
            session_id=session_id,
            config=config,
            session=session,
            # Memory is stored per user and session. This runs with the
            # operator's own AWS credentials rather than as a signed-in web user,
            # so its conversations get an owner of their own, which no Cognito
            # sub (a UUID) can equal.
            user_id=SDK_MEMORY_OWNER,
            session_gate=session_gate,
        )
        live = _LiveSession(
            orchestrator=orchestrator,
            agent_ids=list(agent_ids),
            agent_names=[names[agent_id] for agent_id in agent_ids],
        )
        self._session_opt_ins[session_id] = opt_ins
        if opt_ins:
            self._opt_in_sessions[session_id] = live
        self._activate(session_id, live)

    def _activate(self, session_id: str, live: _LiveSession) -> None:
        self._session_id = session_id
        self._orchestrator = live.orchestrator
        self._agent_ids = live.agent_ids
        self._agent_names = live.agent_names

    def stream_events(self, prompt: str) -> AsyncGenerator[dict, None]:
        """The orchestrator events of one turn of the current session.

        Each step of the stream runs inside this processor's stack binding
        (``deployment_env.agent_scope``, see the module doc), so the turn's
        tools read this stack's values whatever else the process is doing, and
        inside ``caller_context.operator_scope``:
        the agents' tools run with this process's own AWS credentials, which can
        already read everything those tools read, so the turn is recorded as the
        operator's. No per-user limit applies, and a tool that refuses a turn
        with no recorded caller runs. The scope is entered and left within each
        step rather than held across a ``yield``, so it never covers the
        caller's own code between events. The stack binding is entered and
        left the same way.
        """
        if self._orchestrator is None:
            raise RuntimeError("No chat session is open; call open_session first.")
        return _operator_events(self._orchestrator, prompt, dict(self._env))

    def send_message(
        self,
        prompt: str,
        session_id: Optional[str] = None,
        *,
        enable_code_intelligence: bool = False,
        enable_external_mcp_agents: bool = False,
    ) -> ChatResponse:
        """
        Send a message and get the full response.

        Args:
            prompt: The user's message
            session_id: Optional session ID for conversation continuity
            enable_code_intelligence: Include the Code Intelligence Agent
            enable_external_mcp_agents: Include the External MCP agents

        Returns:
            ChatResponse with response text, session_id, and the names of the
            agents the session's orchestrator was built with

        Raises:
            ChatSessionRefusedError: see :meth:`open_session`.
        """
        from idp_sdk._core.async_utils import run_async
        from idp_sdk.models.chat import ChatResponse

        used = self.open_session(
            session_id,
            enable_code_intelligence=enable_code_intelligence,
            enable_external_mcp_agents=enable_external_mcp_agents,
        )

        text = run_async(_collect_response(self.stream_events(prompt)))

        return ChatResponse(
            response=text,
            session_id=used,
            agent_names=list(self._agent_names),
        )

    @property
    def session_id(self) -> Optional[str]:
        return self._session_id

    @property
    def agent_names(self) -> list[str]:
        """The names of the agents the current orchestrator was built with."""
        return list(self._agent_names)

    @property
    def agent_ids(self) -> list[str]:
        """The agents the current orchestrator was built with."""
        return list(self._agent_ids)


class _LiveSession:
    """An orchestrator and the agents it was built with."""

    __slots__ = ("orchestrator", "agent_ids", "agent_names")

    def __init__(self, *, orchestrator, agent_ids: list[str], agent_names: list[str]):
        self.orchestrator = orchestrator
        self.agent_ids = agent_ids
        self.agent_names = agent_names


def _describe(opt_ins: frozenset) -> str:
    """The opt-in agents of ``opt_ins``, in words, for a refusal message."""
    from idp_common.chat_session_agents import (
        OPT_IN_CODE_INTELLIGENCE,
        OPT_IN_EXTERNAL_MCP,
    )

    parts = []
    if OPT_IN_CODE_INTELLIGENCE in opt_ins:
        parts.append("the Code Intelligence Agent")
    if OPT_IN_EXTERNAL_MCP in opt_ins:
        parts.append("the External MCP agents")
    return " and ".join(parts) if parts else "no opt-in agents"


async def _operator_events(
    orchestrator, prompt: str, stack_values: Optional[dict] = None
) -> AsyncGenerator[dict, None]:
    """``orchestrator.stream_async(prompt)``, each step under ``operator_scope``.

    And under ``deployment_env.agent_scope(stack_values)``, the stack's values,
    entered and left within the step like ``operator_scope``: the binding is a
    context variable, so it is not carried across a ``yield`` into the caller's
    code, and it must be entered again for each step because the consumer may
    resume this generator from another context (another task, or a thread
    running its own event loop). A task or thread a step starts copies the
    context it was started in, binding included.

    The orchestrator's stream is closed when this one is, including when the
    caller stops reading early. Strands holds the agent's invocation lock until
    its stream is closed, so a stream left suspended makes every later turn of
    the session fail with ``ConcurrencyException``.
    """
    from idp_common import deployment_env
    from idp_common.agents.common.caller_context import operator_scope

    values = stack_values or {}

    def stack_scope():
        # No recorded values (stack discovery skipped): bind nothing, so the
        # readers see exactly what they would outside a chat.
        return (
            deployment_env.agent_scope(values) if values else contextlib.nullcontext()
        )

    with stack_scope(), operator_scope():
        stream = orchestrator.stream_async(prompt)
    try:
        while True:
            with stack_scope(), operator_scope():
                try:
                    event = await stream.__anext__()
                except StopAsyncIteration:
                    return
            yield event
    finally:
        with stack_scope(), operator_scope():
            await stream.aclose()


async def _collect_response(events: AsyncGenerator[dict, None]) -> str:
    """Join a turn's text events, stopping at its ``result`` event.

    The stream is closed before this returns, so the orchestrator is free for
    the next turn (see :func:`_operator_events`).
    """
    full_text = ""
    async with contextlib.aclosing(events):
        async for event in events:
            if "data" in event:
                full_text += event["data"]
            elif "result" in event:
                break

    return re.sub(r"<thinking>.*?</thinking>", "", full_text, flags=re.DOTALL).strip()
