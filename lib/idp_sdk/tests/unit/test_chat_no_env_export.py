# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The SDK's chat keeps each stack's values to its own calls, never ``os.environ``.

The agents' tools read a stack's tables, lookup function, Athena database and
Region by name. The SDK's chat used to write those names into ``os.environ``, so
one process chatting with two stacks (two ``IDPClient`` objects, a per-call
``stack_name``, two threads, the MCP server) had every turn's tools read whichever
stack wrote last. Now ``ChatProcessor`` binds its stack's values with
``idp_common.deployment_env.agent_scope`` around the work it runs.

These tests drive the public ``IDPClient.chat`` operations with a stand-in
orchestrator whose "tool" runs in a worker thread (``asyncio.to_thread``, which is
how Strands runs a tool) and calls the **real** readers in ``idp_common``: the
error analyzer's tracking-table and lookup-function readers, the external MCP
configuration, the agents' environment configuration, the caller-context tracking
table, the Bedrock session, the Step Functions and CloudWatch clients and the log
settings cache. They start from unrelated values in the environment, and check
that each turn reads its own stack's values and that ``os.environ`` is unchanged.

The agent framework's two modules are stood in in ``sys.modules``, as in
``test_search_and_chat_processors.py``, because listing agents through the real
factory calls Secrets Manager.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import types
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.unit

#: Two stacks in two Regions, and the values each one's resources hold.
STACKS = {
    "StackA": {
        "region": "us-east-1",
        "ConfigurationTableName": "a-config",
        "TrackingTableName": "a-tracking",
        "IdHelperChatMemoryTableName": "a-memory",
        "ReportingBucketName": "a-reporting",
        "ReportingDatabaseName": "a_reporting_db",
        "LookupFunctionName": "a-lookup",
        "SettingsParameter": "a-settings",
        "ConfigurationBucket": "a-config-bucket",
        "DataRetentionInDays": "7",
    },
    "StackB": {
        "region": "eu-west-1",
        "ConfigurationTableName": "b-config",
        "TrackingTableName": "b-tracking",
        "IdHelperChatMemoryTableName": "b-memory",
        "ReportingBucketName": "b-reporting",
        "ReportingDatabaseName": "b_reporting_db",
        "LookupFunctionName": "b-lookup",
        "SettingsParameter": "b-settings",
        "ConfigurationBucket": "b-config-bucket",
        "DataRetentionInDays": "90",
    },
}

#: What the process environment holds before any chat: none of either stack's.
AMBIENT = {
    "AWS_REGION": "sa-east-1",
    "AWS_DEFAULT_REGION": "sa-east-1",
    "AWS_STACK_NAME": "ambient-stack",
    "TRACKING_TABLE_NAME": "ambient-tracking",
    "CONFIGURATION_TABLE_NAME": "ambient-config",
    "LOOKUP_FUNCTION_NAME": "ambient-lookup",
    "ATHENA_DATABASE": "ambient_db",
    "ATHENA_OUTPUT_LOCATION": "s3://ambient/athena-results/",
    "ID_HELPER_CHAT_MEMORY_TABLE": "ambient-memory",
    "BEDROCK_REGION": "sa-east-1",
    "SETTINGS_PARAMETER_NAME": "ambient-settings",
    "DATA_RETENTION_DAYS": "1",
}


def expected(stack: str) -> dict:
    """What a turn of ``stack`` must read, through every reader the tool calls."""
    v = STACKS[stack]
    region = v["region"]
    return {
        "stack": stack,
        "tracking_table": v["TrackingTableName"],
        "tracking_table_region": region,
        "caller_context_table": v["TrackingTableName"],
        "caller_context_region": region,
        "lookup_function": v["LookupFunctionName"],
        "external_mcp_secret": f"{stack}/external-mcp-agents/credentials",
        "external_mcp_region": region,
        "agent_region": region,
        "athena_database": v["ReportingDatabaseName"],
        "configuration_table": v["ConfigurationTableName"],
        "configuration_bucket": v["ConfigurationBucket"],
        "settings_parameter": v["SettingsParameter"],
        "bedrock_session_region": region,
        "stepfunctions_region": region,
        "cloudwatch_region": region,
        "settings_cache_region": region,
    }


def read_tool_values() -> dict:
    """What the real ``idp_common`` readers answer, in the calling context."""
    from idp_common import deployment_env
    from idp_common.agents.common import caller_context
    from idp_common.agents.common.config import get_environment_config
    from idp_common.agents.error_analyzer.tools.dynamodb_tool import (
        _get_tracking_table,
    )
    from idp_common.agents.error_analyzer.tools.lambda_tool import (
        get_lookup_function_name,
    )
    from idp_common.agents.external_mcp.config import get_external_mcp_config
    from idp_common.bedrock.session import get_bedrock_session
    from idp_common.metrics import get_cloudwatch_client
    from idp_common.monitoring import cloudwatch_logs_service
    from idp_common.monitoring.stepfunctions_service import _get_sf_client

    table, table_name = _get_tracking_table()
    cc_table = caller_context._tracking_table()
    mcp = get_external_mcp_config()
    agent_config = get_environment_config(["ATHENA_DATABASE"])
    settings = cloudwatch_logs_service._get_settings_cache()
    return {
        "stack": deployment_env.getenv("AWS_STACK_NAME"),
        "tracking_table": table_name,
        "tracking_table_region": table.meta.client.meta.region_name,
        "caller_context_table": cc_table.name,
        "caller_context_region": cc_table.meta.client.meta.region_name,
        "lookup_function": get_lookup_function_name(),
        "external_mcp_secret": mcp["secret_name"],
        "external_mcp_region": mcp["region"],
        "agent_region": agent_config["aws_region"],
        "athena_database": agent_config["athena_database"],
        "configuration_table": deployment_env.getenv("CONFIGURATION_TABLE_NAME"),
        "configuration_bucket": deployment_env.getenv("CONFIGURATION_BUCKET"),
        "settings_parameter": deployment_env.getenv("SETTINGS_PARAMETER_NAME"),
        "bedrock_session_region": get_bedrock_session().region_name,
        "stepfunctions_region": _get_sf_client().meta.region_name,
        "cloudwatch_region": get_cloudwatch_client().meta.region_name,
        "settings_cache_region": settings._get_ssm_client().meta.region_name,
    }


class _FakeStackInfo:
    """``StackInfo`` for the two stacks, answering from the Parameter Store contract."""

    def __init__(self, stack_name, region=None):
        self.values = STACKS[stack_name]
        values = self.values

        class _Cfn:
            @staticmethod
            def describe_stacks(StackName):
                assert StackName == stack_name
                return {
                    "Stacks": [
                        {
                            "Parameters": [
                                {
                                    "ParameterKey": "DataRetentionInDays",
                                    "ParameterValue": values["DataRetentionInDays"],
                                }
                            ]
                        }
                    ]
                }

        self.cfn = _Cfn()

        class _Ssm:
            # No contract value for the retention: DescribeStacks answers it.
            @staticmethod
            def get_parameters(Names):
                return {"Parameters": []}

        self.ssm = _Ssm()

    def get_resources(self):
        return {
            "LookupFunctionName": self.values["LookupFunctionName"],
            "SettingsParameter": self.values["SettingsParameter"],
            "ConfigurationBucket": self.values["ConfigurationBucket"],
        }

    def contract_values(self, names, optional=()):
        return {name: self.values[name] for name in names}


class _Orchestrator:
    """A turn whose one "tool" runs on a worker thread, as Strands runs one.

    ``rendezvous``, when given, is waited on inside the tool, so two turns on two
    threads are both mid-tool at once.
    """

    def __init__(self, built_with: dict, rendezvous: threading.Barrier | None):
        self.built_with = built_with
        self.rendezvous = rendezvous

    def stream_async(self, prompt):
        async def _stream():
            def tool():
                if self.rendezvous is not None:
                    self.rendezvous.wait(timeout=30)
                return read_tool_values()

            # Before and after a yield, and from a worker thread: each must read
            # the turn's own stack.
            yield {"data": json.dumps({"first": read_tool_values()}) + "\n"}
            values = await asyncio.to_thread(tool)
            yield {
                "data": json.dumps({"tool": values, "built_with": self.built_with})
                + "\n"
            }
            yield {"result": "done"}

        return _stream()


class _Factory:
    def __init__(self, rendezvous):
        self.rendezvous = rendezvous

    def list_available_agents(self):
        return [{"agent_id": "Analytics-Agent", "agent_name": "Analytics Agent"}]

    def create_conversational_orchestrator(
        self, *, agent_ids, session_id, config, session, user_id, session_gate
    ):
        from idp_common import deployment_env

        # Read at build time, as the real factory reads its memory table.
        built_with = {
            "memory_table": deployment_env.getenv("ID_HELPER_CHAT_MEMORY_TABLE"),
            "bedrock_region": deployment_env.getenv("BEDROCK_REGION"),
            "session_region": session.region_name,
            "athena_output": config["athena_output_location"],
            "retention_days": deployment_env.getenv("DATA_RETENTION_DAYS"),
        }
        return _Orchestrator(built_with, self.rendezvous)


@pytest.fixture
def chat_world(monkeypatch, aws_credentials):
    """Two stacks, an unrelated environment, and the stand-in agent framework."""
    from idp_common import deployment_env
    from idp_common.agents.common.config import get_environment_config
    from idp_common.bedrock import session as bedrock_session
    from idp_common.monitoring import cloudwatch_logs_service

    for name, value in AMBIENT.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("CONFIGURATION_BUCKET", raising=False)
    monkeypatch.delenv("BEDROCK_ASSUME_ROLE_ARN", raising=False)
    deployment_env.clear()

    state = types.SimpleNamespace(rendezvous=None)
    factory_module = types.ModuleType("idp_common.agents.factory")
    factory_module.agent_factory = _Factory(None)
    config_module = types.ModuleType("idp_common.agents.analytics.config")
    config_module.get_analytics_config = lambda: get_environment_config(
        ["ATHENA_DATABASE", "ATHENA_OUTPUT_LOCATION"]
    )
    monkeypatch.setitem(sys.modules, "idp_common.agents.factory", factory_module)
    monkeypatch.setitem(
        sys.modules, "idp_common.agents.analytics.config", config_module
    )
    bedrock_session.reset_cached_session()
    cloudwatch_logs_service.reset_settings_cache()

    def set_rendezvous(barrier):
        state.rendezvous = barrier
        factory_module.agent_factory.rendezvous = barrier

    state.set_rendezvous = set_rendezvous
    with (
        patch("idp_sdk._core.chat_processor.StackInfo", _FakeStackInfo),
        patch("idp_sdk._core.chat_processor.resolve_region", lambda region: region),
    ):
        yield state
    bedrock_session.reset_cached_session()
    cloudwatch_logs_service.reset_settings_cache()


def _client(stack):
    from idp_sdk import IDPClient

    return IDPClient(stack_name=stack, region=STACKS[stack]["region"])


def _turn(client) -> dict:
    """The turn's two lines, the first read before the tool and the tool's."""
    first, tool = client.chat.send_message("which stack?").response.splitlines()
    return {**json.loads(tool), **json.loads(first)}


def _assert_turn_is(turn: dict, stack: str) -> None:
    v = STACKS[stack]
    if "first" in turn:
        assert turn["first"] == expected(stack)
    assert turn["tool"] == expected(stack)
    assert turn["built_with"] == {
        "memory_table": v["IdHelperChatMemoryTableName"],
        "bedrock_region": v["region"],
        "session_region": v["region"],
        "athena_output": f"s3://{v['ReportingBucketName']}/athena-results/",
        "retention_days": v["DataRetentionInDays"],
    }


def test_two_stacks_in_two_regions_chatting_in_turn_each_read_their_own(chat_world):
    import os

    before = dict(os.environ)
    a, b = _client("StackA"), _client("StackB")

    first_a = _turn(a)
    first_b = _turn(b)
    again_a = _turn(a)

    _assert_turn_is(first_a, "StackA")
    _assert_turn_is(first_b, "StackB")
    _assert_turn_is(again_a, "StackA")
    assert dict(os.environ) == before


def test_two_stacks_chatting_at_once_on_two_threads_each_read_their_own(chat_world):
    import os

    before = dict(os.environ)
    # Both turns are inside their tool at the same moment before either reads.
    chat_world.set_rendezvous(threading.Barrier(2))
    results: dict[str, dict] = {}
    errors: list[BaseException] = []

    def chat(stack):
        try:
            results[stack] = _turn(_client(stack))
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=chat, args=(s,)) for s in STACKS]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert not errors, errors
    _assert_turn_is(results["StackA"], "StackA")
    _assert_turn_is(results["StackB"], "StackB")
    assert dict(os.environ) == before


def test_a_stream_reads_its_stack_whatever_the_consumers_context_holds(chat_world):
    """The binding is entered for each step, so it neither depends on nor leaks
    into the context that iterates the stream."""
    import os

    from idp_common import deployment_env

    before = dict(os.environ)
    a = _client("StackA")

    async def consume():
        events = []
        stream = a.chat.stream_message("which stack?")
        async for event in stream:
            # The consumer's own code between events sees its own context.
            assert deployment_env.getenv("TRACKING_TABLE_NAME") == "consumer-tracking"
            events.append(event)
        return events

    with deployment_env.agent_scope({"TRACKING_TABLE_NAME": "consumer-tracking"}):
        events = asyncio.run(consume())
        assert deployment_env.getenv("TRACKING_TABLE_NAME") == "consumer-tracking"

    data = [json.loads(e["data"]) for e in events if "data" in e]
    assert data[0]["first"] == expected("StackA")
    _assert_turn_is(data[1], "StackA")
    assert dict(os.environ) == before
    assert deployment_env.getenv("TRACKING_TABLE_NAME") == "ambient-tracking"
