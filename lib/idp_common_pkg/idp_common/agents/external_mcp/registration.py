# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The External MCP agents of one stack, read from that stack's secret.

Each stack keeps its External MCP server configurations in its own Secrets
Manager secret, ``<stack>/external-mcp-agents/credentials``
(:func:`~idp_common.agents.external_mcp.config.get_external_mcp_config`). The
agent factory asks :func:`external_mcp_agents` for the agents of the stack the
current call serves, so a process that serves several stacks (the SDK's chat,
which binds each stack's values with ``idp_common.deployment_env.agent_scope``)
gives each stack exactly the agents its own secret names, and one stack's server
configuration, with its credentials, never reaches another stack's session.

The agents of a stack are read once per process and kept, keyed by the secret's
Region and name, which identify the secret within the account the process's
credentials reach. That includes the outcome "none": a stack with no secret, or
one that cannot be read, has no External MCP agents for the life of the process,
as it had when the agents were registered once at import. A Lambda serves one
stack, reads its name and Region from its environment, and so reads one secret,
as before.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any, Dict, Tuple

from ...chat_session_agents import OPT_IN_EXTERNAL_MCP
from .config import get_external_mcp_config

logger = logging.getLogger(__name__)

#: (Region, secret name) -> agent id -> the factory's entry for that agent.
_AGENTS: Dict[Tuple[str, str], Dict[str, Dict[str, Any]]] = {}
#: One lock per secret, so two stacks are read at once and one stack only once.
_KEY_LOCKS: Dict[Tuple[str, str], threading.Lock] = {}
_GUARD = threading.Lock()

SAMPLE_QUERIES = [
    "What tools are available from the external MCP server?",
    "Help me use the external tools to solve my problem",
    "Show me what capabilities the MCP server provides",
]


def current_secret() -> Tuple[str, str]:
    """The (Region, name) of the External MCP secret of the stack this call serves."""
    config = get_external_mcp_config()
    return config["region"], config["secret_name"]


def external_mcp_agents() -> Dict[str, Dict[str, Any]]:
    """The External MCP agents of the stack this call serves, by agent id.

    Each value has the keys the factory's registry entries have
    (``agent_name``, ``agent_description``, ``creator_func``,
    ``sample_queries``, ``opt_in``). Never raises: a secret that cannot be read
    or parsed means no agents, and the reason is logged.
    """
    key = current_secret()
    with _GUARD:
        cached = _AGENTS.get(key)
        if cached is not None:
            return cached
        key_lock = _KEY_LOCKS.setdefault(key, threading.Lock())
    with key_lock:
        with _GUARD:
            cached = _AGENTS.get(key)
            if cached is not None:
                return cached
        agents = _load(*key)
        with _GUARD:
            _AGENTS[key] = agents
        return agents


def reset_external_mcp_agents() -> None:
    """Forget every stack's agents, so the next call reads its secret again.

    For tests, and for a long-lived process whose stacks' secrets have changed.
    """
    with _GUARD:
        _AGENTS.clear()
        _KEY_LOCKS.clear()


def _load(region: str, secret_name: str) -> Dict[str, Dict[str, Any]]:
    """Read ``secret_name`` in ``region`` and build one entry per valid server."""
    try:
        import boto3

        session = boto3.Session(region_name=region)
        response = session.client(
            "secretsmanager", region_name=region
        ).get_secret_value(SecretId=secret_name)
        mcp_configs = json.loads(response["SecretString"])
        if not isinstance(mcp_configs, list):
            raise ValueError("MCP credentials secret must contain a JSON array")
    except Exception as e:  # noqa: BLE001 - no agents, as at import before
        logger.warning(
            f"External MCP Agents not registered - credentials not available or "
            f"invalid: {str(e)}"
        )
        return {}

    from ..factory.agent_factory import IDPAgentFactory
    from . import agent as mcp_agent

    # This stack's agents, registered the way every agent is, in a factory of
    # their own that the shared factory consults for calls serving this stack.
    stack_factory = IDPAgentFactory()
    for i, mcp_config in enumerate(mcp_configs, 1):
        try:
            mcp_agent._validate_mcp_config(mcp_config)
        except ValueError as e:
            logger.warning(f"Skipping MCP config {i}: {str(e)}")
            continue

        tools_description = _discover_tools(mcp_agent, session, mcp_config, i)

        if mcp_config.get("agent_name"):
            agent_name = mcp_config["agent_name"]
            # An id from the name with no spaces; names are assumed unique.
            agent_id = agent_name.replace(" ", "_").lower()
        else:
            agent_name = f"External MCP Agent {i}"
            agent_id = f"external-mcp-agent-{i}"

        if mcp_config.get("agent_description"):
            agent_description = mcp_config["agent_description"] + tools_description
        else:
            agent_description = (
                "Agent which connects to external MCP servers to provide "
                f"additional tools and capabilities.{tools_description}"
            )

        stack_factory.register_agent(
            agent_id=agent_id,
            agent_name=agent_name,
            agent_description=agent_description,
            creator_func=_creator(mcp_config),
            sample_queries=list(SAMPLE_QUERIES),
            # Off unless the request opts in, like Code Intelligence: the agent
            # sends its query to a server outside the deployment.
            opt_in=OPT_IN_EXTERNAL_MCP,
        )
    # A count only: the names and ids come from the secret's contents.
    logger.info(
        "Registered %d External MCP agent(s) in %s",
        len(stack_factory._registry),
        region,
    )
    return dict(stack_factory._registry)


def _creator(mcp_server_config: Dict[str, Any]):
    """The creator function of the agent of one server configuration."""

    def create(config=None, session=None, model_id=None, **kwargs):
        from . import agent as mcp_agent

        return mcp_agent.create_external_mcp_agent(
            config=config,
            session=session,
            model_id=model_id,
            mcp_server_config=mcp_server_config,
            **kwargs,
        )

    return create


def _discover_tools(mcp_agent, session, mcp_config: Dict[str, Any], i: int) -> str:
    """`` The tools available are: ...`` for the description, or ``""``."""
    try:
        strands_agent, mcp_client = mcp_agent.create_external_mcp_agent(
            session=session,
            model_id="dummy-model-for-tool-discovery",
            mcp_server_config=mcp_config,
        )
        description = ""
        tool_names = list(getattr(strands_agent, "tool_names", None) or [])
        if tool_names:
            description = f" The tools available are: {', '.join(tool_names)}."
        if mcp_client:
            try:
                with mcp_client:
                    pass  # Enter and exit to clean up.
            except Exception:  # noqa: BLE001 - cleanup only
                pass
        return description
    except Exception as e:  # noqa: BLE001 - the agent is registered without them
        logger.warning(f"Could not discover MCP tools for agent {i}: {e}")
        return ""
