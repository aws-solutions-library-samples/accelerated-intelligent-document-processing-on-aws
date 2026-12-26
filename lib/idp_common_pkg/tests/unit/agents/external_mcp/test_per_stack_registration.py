# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Each stack a process serves gets the External MCP agents of its own secret.

The agent factory used to register the External MCP agents once, when
``idp_common.agents.factory`` was first imported, from the secret of whatever
stack the environment (or the first chat's binding) named. A process that chats
with two stacks (the SDK, binding each stack's values with
``deployment_env.agent_scope``) then gave the second stack the first stack's
agents, each carrying the first stack's MCP server URL and credentials.

These tests use the shared factory, the real registration and real Secrets
Manager calls under moto, with two stacks in two Regions whose secrets name
different servers, one of them under the same agent name, so a lookup by id that
reached the other stack's entry would return the other stack's server. MCP tool
discovery and agent creation are replaced by a recorder, so the server
configuration each agent would be built with is what is asserted.
"""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

from idp_common import deployment_env

pytestmark = pytest.mark.unit

#: Two stacks in two Regions and the servers their External MCP secrets name.
STACKS = {
    "StackA": {
        "region": "us-east-1",
        "servers": [
            {
                "mcp_url": "https://a.example/mcp",
                "transport": "sse",
                "agent_name": "Remote Tools",
                "cognito_client_secret": "a-secret",
            },
            {"mcp_url": "https://a2.example/mcp", "transport": "sse"},
        ],
    },
    "StackB": {
        "region": "eu-west-1",
        "servers": [
            {
                "mcp_url": "https://b.example/mcp",
                "transport": "sse",
                "agent_name": "Remote Tools",
                "cognito_client_secret": "b-secret",
            },
            {
                "mcp_url": "https://b-only.example/mcp",
                "transport": "sse",
                "agent_name": "B Only",
            },
        ],
    },
}

BUILT_IN = {
    "Analytics-Agent",
    "Error-Analyzer-Agent",
    "Code-Intelligence-Agent",
    "Quick-Start-Agent",
}


def scope(stack: str):
    return deployment_env.agent_scope(
        {"AWS_STACK_NAME": stack, "AWS_REGION": STACKS[stack]["region"]}
    )


def external_ids(agents) -> set:
    return {a["agent_id"] for a in agents} - BUILT_IN


@pytest.fixture
def two_stacks(monkeypatch):
    """Both stacks' secrets under moto, and agent creation recorded."""
    import idp_common.agents.external_mcp.agent as mcp_agent
    from idp_common.agents.external_mcp import registration

    created = []
    lock = threading.Lock()

    def fake_create(*, mcp_server_config, model_id=None, **_kwargs):
        with lock:
            created.append((model_id, mcp_server_config["mcp_url"]))
        return SimpleNamespace(tool_names=[]), None

    monkeypatch.setattr(mcp_agent, "create_external_mcp_agent", fake_create)
    # An ambient stack in the environment that is neither of the two.
    monkeypatch.setenv("AWS_STACK_NAME", "Ambient")
    monkeypatch.setenv("AWS_REGION", "sa-east-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "sa-east-1")
    registration.reset_external_mcp_agents()
    with mock_aws():
        for stack, spec in STACKS.items():
            boto3.client("secretsmanager", region_name=spec["region"]).create_secret(
                Name=f"{stack}/external-mcp-agents/credentials",
                SecretString=json.dumps(spec["servers"]),
            )
        yield created
    registration.reset_external_mcp_agents()


def build_with(stack: str, agent_id: str, created: list) -> str:
    """The MCP server URL ``agent_id`` is built with for ``stack``'s call."""
    from idp_common.agents.factory import agent_factory

    with scope(stack):
        before = len(created)
        # The entry create_agent builds from; IDPAgent needs a real model.
        agent_factory.agent_info(agent_id)["creator_func"](model_id="m")
        return [url for model, url in created[before:] if model == "m"][-1]


def test_two_stacks_in_turn_each_see_only_their_own_agents(two_stacks):
    from idp_common.agents.factory import agent_factory

    with scope("StackA"):
        a_agents = agent_factory.list_available_agents()
    with scope("StackB"):
        b_agents = agent_factory.list_available_agents()
    with scope("StackA"):
        a_again = agent_factory.list_available_agents()

    assert external_ids(a_agents) == {"remote_tools", "external-mcp-agent-2"}
    assert external_ids(b_agents) == {"remote_tools", "b_only"}
    assert external_ids(a_again) == external_ids(a_agents)
    # Every built-in agent is there for both.
    assert BUILT_IN <= {a["agent_id"] for a in b_agents}
    # The same agent id is each stack's own server, never the other stack's.
    assert build_with("StackA", "remote_tools", two_stacks) == "https://a.example/mcp"
    assert build_with("StackB", "remote_tools", two_stacks) == "https://b.example/mcp"
    with scope("StackA"), pytest.raises(ValueError, match="b_only"):
        agent_factory.create_agent(agent_id="b_only")


def test_two_stacks_on_two_threads_at_once_each_see_only_their_own(two_stacks):
    """Both threads ask before either has an answer, so neither can reuse one."""
    from idp_common.agents.external_mcp import registration
    from idp_common.agents.factory import agent_factory

    barrier = threading.Barrier(2, timeout=30)
    real_load = registration._load

    def load_after_both_arrive(region, secret_name):
        barrier.wait()  # both stacks are being read at the same time
        return real_load(region, secret_name)

    registration._load = load_after_both_arrive
    results: dict = {}
    errors: list = []

    def chat(stack):
        try:
            with scope(stack):
                ids = external_ids(agent_factory.list_available_agents())
            results[stack] = (ids, build_with(stack, "remote_tools", two_stacks))
        except BaseException as e:  # noqa: BLE001 - reported below
            errors.append(e)

    try:
        threads = [threading.Thread(target=chat, args=(s,)) for s in STACKS]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
    finally:
        registration._load = real_load

    assert not errors, errors
    assert results["StackA"] == (
        {"remote_tools", "external-mcp-agent-2"},
        "https://a.example/mcp",
    )
    assert results["StackB"] == ({"remote_tools", "b_only"}, "https://b.example/mcp")


def test_a_stack_without_a_secret_gets_no_external_agents(two_stacks):
    from idp_common.agents.factory import agent_factory

    with scope("StackA"):
        agent_factory.list_available_agents()
    with deployment_env.agent_scope(
        {"AWS_STACK_NAME": "StackC", "AWS_REGION": "us-east-1"}
    ):
        assert external_ids(agent_factory.list_available_agents()) == set()


def test_each_secret_is_read_once_per_process(two_stacks, monkeypatch):
    from idp_common.agents.external_mcp import registration
    from idp_common.agents.factory import agent_factory

    reads = []
    real_load = registration._load
    monkeypatch.setattr(
        registration,
        "_load",
        lambda region, name: reads.append(name) or real_load(region, name),
    )
    for stack in ("StackA", "StackB", "StackA", "StackB"):
        with scope(stack):
            agent_factory.list_available_agents()
            agent_factory.agent_info("remote_tools")
    assert sorted(reads) == [
        "StackA/external-mcp-agents/credentials",
        "StackB/external-mcp-agents/credentials",
    ]


def test_outside_a_scope_the_environment_names_the_stack(two_stacks, monkeypatch):
    """A Lambda serves one stack, named by its environment, as before."""
    from idp_common.agents.factory import agent_factory

    monkeypatch.setenv("AWS_STACK_NAME", "StackB")
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    assert external_ids(agent_factory.list_available_agents()) == {
        "remote_tools",
        "b_only",
    }
    assert agent_factory.agent_info("b_only")["opt_in"] == "external_mcp"
