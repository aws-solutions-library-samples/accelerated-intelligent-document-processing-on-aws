# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Chat operations for IDP SDK."""

from typing import AsyncIterator, Optional

from idp_sdk.exceptions import ChatSessionRefusedError, IDPProcessingError
from idp_sdk.models.chat import ChatResponse, ChatSession


class ChatOperation:
    """Agent Companion Chat operations.

    Provides programmatic access to the multi-agent orchestrator from Python
    code. A session includes the Analytics and Error Analyzer agents; the Code
    Intelligence Agent and the External MCP agents only when the session is
    started with them (``enable_code_intelligence``,
    ``enable_external_mcp_agents``). The Quick Start agent is never included.

    A session started with either opt-in can be continued only through the
    client that started it, in the same process, and only with the same
    opt-ins; anything else raises :class:`ChatSessionRefusedError`. Once the
    Analytics or Error Analyzer agent has returned a result in a session, its
    opt-in agents answer that they are not available.

    Example:
        >>> client = IDPClient(stack_name="IDP")
        >>> resp = client.chat.send_message("How many documents processed today?")
        >>> print(resp.response)

        # Multi-turn conversation
        >>> resp = client.chat.send_message("Break that down by document type",
        ...     session_id=resp.session_id)
    """

    def __init__(self, client):
        self._client = client
        self._processor = None
        self._processor_cache = {}

    def _get_processor(self, stack_name=None):
        name = stack_name or self._client._require_stack()
        if name not in self._processor_cache:
            from idp_sdk._core.chat_processor import ChatProcessor

            self._processor_cache[name] = ChatProcessor(
                stack_name=name, region=self._client._region
            )
        if not stack_name:
            self._processor = self._processor_cache[name]
        return self._processor_cache[name]

    def start_session(
        self,
        *,
        enable_code_intelligence: bool = False,
        enable_external_mcp_agents: bool = False,
        session_prefix: str = "sdk",
        stack_name: Optional[str] = None,
    ) -> ChatSession:
        """Start a new chat session and make it this client's current one.

        Builds the session's agents before any message is sent, so the caller
        can show which agents it has.

        Args:
            enable_code_intelligence: Include the Code Intelligence Agent, which
                sends its question to a public DeepWiki endpoint.
            enable_external_mcp_agents: Include the External MCP agents
                configured for the stack, which send their question to the MCP
                servers named in its External MCP Agents secret.
            session_prefix: Prefix of the generated session ID,
                ``<prefix>-<12 hex characters>``.
            stack_name: Optional stack name override

        Returns:
            ChatSession with the new session_id and the names of its agents
        """
        processor = self._get_processor(stack_name)
        try:
            session_id = processor.open_session(
                enable_code_intelligence=enable_code_intelligence,
                enable_external_mcp_agents=enable_external_mcp_agents,
                new=True,
                session_prefix=session_prefix,
            )
        except Exception as e:
            raise IDPProcessingError(f"Chat session could not start: {e}") from e
        return ChatSession(session_id=session_id, agent_names=processor.agent_names)

    def send_message(
        self,
        prompt: str,
        session_id: Optional[str] = None,
        stack_name: Optional[str] = None,
        *,
        enable_code_intelligence: bool = False,
        enable_external_mcp_agents: bool = False,
    ) -> ChatResponse:
        """Send a message to the Agent Companion Chat.

        Args:
            prompt: Natural language message
            session_id: Session ID for multi-turn conversations.
                        Reuse from a previous ChatResponse.session_id. Omitted,
                        the message continues this client's current session
                        when that session has the same opt-ins, and otherwise
                        starts a new session.
            stack_name: Optional stack name override
            enable_code_intelligence: Include the Code Intelligence Agent.
            enable_external_mcp_agents: Include the External MCP agents.

        Returns:
            ChatResponse with response text, session_id, and agent_names (the
            agents the session's orchestrator was built with)

        Raises:
            ChatSessionRefusedError: ``session_id`` names a session this client
                did not start and the request opts in to an agent, or a session
                this client started with different opt-ins. Nothing is sent.
            IDPProcessingError: the chat request failed.
        """
        processor = self._get_processor(stack_name)

        try:
            return processor.send_message(
                prompt=prompt,
                session_id=session_id,
                enable_code_intelligence=enable_code_intelligence,
                enable_external_mcp_agents=enable_external_mcp_agents,
            )
        except ChatSessionRefusedError:
            raise
        except Exception as e:
            raise IDPProcessingError(f"Chat request failed: {e}") from e

    def stream_message(
        self,
        prompt: str,
        session_id: Optional[str] = None,
        stack_name: Optional[str] = None,
        *,
        enable_code_intelligence: bool = False,
        enable_external_mcp_agents: bool = False,
    ) -> AsyncIterator[dict]:
        """Send a message and stream the orchestrator's events as they arrive.

        Chooses the session exactly as :meth:`send_message` does, and raises
        the same errors before anything is sent. Iterate the result in an event
        loop: an event with ``"data"`` carries response text, which may include
        ``<thinking>`` blocks; one with ``"current_tool_use"`` names the agent
        being called; ``"result"`` ends the turn. An error raised while
        iterating is the orchestrator's own and is not wrapped. To know the
        session ID, start the session with :meth:`start_session` first.

        Args:
            prompt: Natural language message
            session_id: Session ID, as for :meth:`send_message`
            stack_name: Optional stack name override
            enable_code_intelligence: Include the Code Intelligence Agent.
            enable_external_mcp_agents: Include the External MCP agents.

        Returns:
            An async iterator of the turn's orchestrator events
        """
        processor = self._get_processor(stack_name)

        try:
            processor.open_session(
                session_id,
                enable_code_intelligence=enable_code_intelligence,
                enable_external_mcp_agents=enable_external_mcp_agents,
            )
        except ChatSessionRefusedError:
            raise
        except Exception as e:
            raise IDPProcessingError(f"Chat request failed: {e}") from e
        return processor.stream_events(prompt)
