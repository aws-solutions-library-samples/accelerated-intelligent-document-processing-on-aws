# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The conversation memory the SDK's chat writes expires on its stack's retention.

A chat Lambda gets ``DATA_RETENTION_DAYS`` from its stack's ``DataRetentionInDays``
parameter, and the agent factory gives every memory item it writes an
``ExpiresAfter`` that many days after the write. The SDK's chat binds each stack's
values for its own calls (``deployment_env.agent_scope``), but it did not bind the
retention, and the factory read it from ``os.environ``: memory the SDK wrote took
the calling process's value, which is usually unset, so it never expired.

These tests drive ``IDPClient.chat`` for two stacks with different retention in
one process, through the **real** ``IDPAgentFactory.create_conversational_orchestrator``
and the **real** ``DynamoDBMemoryHookProvider``, writing to moto tables in each
stack's Region, and read each item's ``ExpiresAfter`` back. Only the orchestrator
the factory would build (the model and its tools) is stood in, by a turn that
stores one message through the memory hook the factory gave it.
"""

from __future__ import annotations

import importlib
import re
import sys
import threading
import time
import types
from pathlib import Path
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

DAY = 24 * 60 * 60

#: Two stacks in two Regions with different retention periods.
STACKS = {
    "StackA": {
        "region": "us-east-1",
        "retention": "7",
        "ConfigurationTableName": "a-config",
        "TrackingTableName": "a-tracking",
        "IdHelperChatMemoryTableName": "a-memory",
        "ReportingBucketName": "a-reporting",
        "ReportingDatabaseName": "a_reporting_db",
    },
    "StackB": {
        "region": "eu-west-1",
        "retention": "90",
        "ConfigurationTableName": "b-config",
        "TrackingTableName": "b-tracking",
        "IdHelperChatMemoryTableName": "b-memory",
        "ReportingBucketName": "b-reporting",
        "ReportingDatabaseName": "b_reporting_db",
    },
}


class _Cfn:
    """``DescribeStacks`` of one stack, with the parameters it was deployed with."""

    def __init__(self, stack_name: str, parameters):
        self.stack_name = stack_name
        self.parameters = parameters

    def describe_stacks(self, StackName):
        assert StackName == self.stack_name
        if isinstance(self.parameters, Exception):
            raise self.parameters
        return {"Stacks": [{"StackName": StackName, "Parameters": self.parameters}]}


class _Ssm:
    """``GetParameters`` of one host's ``/idp/<host>/*`` contract parameters."""

    def __init__(self, stack_name: str, published):
        self.stack_name = stack_name
        self.published = published or {}

    def get_parameters(self, Names):
        prefix = f"/idp/{self.stack_name}/"
        return {
            "Parameters": [
                {"Name": name, "Value": self.published[name[len(prefix) :]]}
                for name in Names
                if name.startswith(prefix) and name[len(prefix) :] in self.published
            ]
        }


#: stack name -> the ``Parameters`` its ``DescribeStacks`` answers with, or an
#: exception it raises. Set per test.
PARAMETERS: dict = {}
#: stack name -> the ``/idp/<host>/<name>`` values the host publishes, by name.
#: Empty (no contract) unless a test sets it.
CONTRACT: dict = {}


class _FakeStackInfo:
    """``StackInfo`` for the two stacks: the chat's tables from the contract
    (``contract_values``), and the retention through the real
    ``stack_info.stack_parameter`` against :class:`_Ssm` and :class:`_Cfn`."""

    def __init__(self, stack_name, region=None):
        self.values = STACKS[stack_name]
        self.cfn = _Cfn(stack_name, PARAMETERS[stack_name])
        self.ssm = _Ssm(stack_name, CONTRACT.get(stack_name))

    def get_resources(self):
        return {"LookupFunctionName": "", "SettingsParameter": ""}

    def contract_values(self, names, optional=()):
        return {name: self.values[name] for name in names}


class _Orchestrator:
    """The turn a real orchestrator would run, reduced to one memory write.

    It stores the user's message through the memory hook the factory built, which
    is the write whose ``ExpiresAfter`` is under test.
    """

    def __init__(self, hooks):
        self.hooks = hooks

    def stream_async(self, prompt):
        async def _stream():
            for hook in self.hooks:
                hook._store_message_to_dynamodb({"text": prompt}, "user")
            yield {"data": "stored"}
            yield {"result": "done"}

        return _stream()


def _memory_table(region: str, name: str) -> None:
    boto3.client("dynamodb", region_name=region).create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _expiries(stack: str) -> list[int]:
    v = STACKS[stack]
    items = (
        boto3.resource("dynamodb", region_name=v["region"])
        .Table(v["IdHelperChatMemoryTableName"])
        .scan()["Items"]
    )
    assert items, f"no memory was written for {stack}"
    return [int(item["ExpiresAfter"]) for item in items if "ExpiresAfter" in item]


@pytest.fixture
def chat_world(monkeypatch, aws_credentials):
    """Two stacks' memory tables, the real agent factory, and an environment that
    holds no retention, or another stack's."""
    from idp_common import deployment_env
    from idp_common.agents.common.config import get_environment_config

    factory_module = importlib.import_module("idp_common.agents.factory.agent_factory")
    factory_package = importlib.import_module("idp_common.agents.factory")
    orchestrator_module = importlib.import_module(
        "idp_common.agents.orchestrator.agent"
    )

    factory = factory_module.IDPAgentFactory()
    factory.register_agent(
        agent_id="Analytics-Agent",
        agent_name="Analytics Agent",
        agent_description="stand-in",
        creator_func=lambda **_: None,
    )
    monkeypatch.setattr(factory_package, "agent_factory", factory)
    monkeypatch.setattr(
        orchestrator_module,
        "create_orchestrator_agent",
        lambda *, hooks, **_: _Orchestrator(hooks),
    )
    config_module = types.ModuleType("idp_common.agents.analytics.config")
    config_module.get_analytics_config = lambda: get_environment_config(
        ["ATHENA_DATABASE", "ATHENA_OUTPUT_LOCATION"]
    )
    monkeypatch.setitem(
        sys.modules, "idp_common.agents.analytics.config", config_module
    )
    monkeypatch.delenv("DATA_RETENTION_DAYS", raising=False)
    deployment_env.clear()
    PARAMETERS.clear()
    CONTRACT.clear()
    for stack, v in STACKS.items():
        PARAMETERS[stack] = [
            {"ParameterKey": "AdminEmail", "ParameterValue": "x"},
            {"ParameterKey": "DataRetentionInDays", "ParameterValue": v["retention"]},
        ]
    with (
        mock_aws(),
        patch("idp_sdk._core.chat_processor.StackInfo", _FakeStackInfo),
        patch("idp_sdk._core.chat_processor.resolve_region", lambda region: region),
    ):
        for v in STACKS.values():
            _memory_table(v["region"], v["IdHelperChatMemoryTableName"])
        yield monkeypatch
    PARAMETERS.clear()
    CONTRACT.clear()


def _chat(stack: str) -> None:
    from idp_sdk import IDPClient

    client = IDPClient(stack_name=stack, region=STACKS[stack]["region"])
    client.chat.send_message("remember this")


def _assert_expires_after_days(stack: str, days: int, start: float) -> None:
    expiries = _expiries(stack)
    assert expiries, f"memory written for {stack} carries no ExpiresAfter"
    for expires in expiries:
        assert int(start) + days * DAY <= expires <= int(time.time()) + days * DAY


def test_two_stacks_in_one_process_write_memory_with_their_own_retention(chat_world):
    start = time.time()
    _chat("StackA")
    _chat("StackB")
    _chat("StackA")

    _assert_expires_after_days("StackA", 7, start)
    _assert_expires_after_days("StackB", 90, start)


def test_the_processs_own_retention_is_not_written_for_either_stack(chat_world):
    """A retention in the environment (another stack's Lambda settings, a shell
    export) is not what either stack's memory gets."""
    chat_world.setenv("DATA_RETENTION_DAYS", "1")
    start = time.time()
    _chat("StackA")
    _chat("StackB")

    _assert_expires_after_days("StackA", 7, start)
    _assert_expires_after_days("StackB", 90, start)


def test_two_stacks_chatting_at_once_on_two_threads_keep_their_own(chat_world):
    start = time.time()
    errors: list[BaseException] = []

    def chat(stack):
        try:
            _chat(stack)
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=chat, args=(s,)) for s in STACKS]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert not errors, errors
    _assert_expires_after_days("StackA", 7, start)
    _assert_expires_after_days("StackB", 90, start)


@pytest.mark.parametrize(
    "parameters",
    [
        [],  # a stack without the parameter
        [{"ParameterKey": "DataRetentionInDays", "ParameterValue": ""}],
        [{"ParameterKey": "DataRetentionInDays", "ParameterValue": "soon"}],
        [{"ParameterKey": "DataRetentionInDays", "ParameterValue": "0"}],
        RuntimeError("AccessDenied: cloudformation:DescribeStacks"),
    ],
    ids=["absent", "empty", "not-a-number", "zero", "unreadable"],
)
def test_a_retention_that_cannot_be_read_falls_back_to_the_template_default(
    chat_world, parameters
):
    """Never "no expiry": the template's default period, with a warning."""
    from idp_sdk._core.chat_processor import DEFAULT_DATA_RETENTION_DAYS

    PARAMETERS["StackA"] = parameters
    start = time.time()
    _chat("StackA")

    _assert_expires_after_days("StackA", int(DEFAULT_DATA_RETENTION_DAYS), start)


def test_the_fallback_is_the_templates_default_retention():
    from idp_sdk._core.chat_processor import (
        DATA_RETENTION_PARAMETER,
        DEFAULT_DATA_RETENTION_DAYS,
    )

    template = (Path(__file__).resolve().parents[4] / "template.yaml").read_text()
    match = re.search(
        rf"^  {DATA_RETENTION_PARAMETER}:\n(?:    .*\n)*?    Default: (\S+)$",
        template,
        re.MULTILINE,
    )
    assert match, f"{DATA_RETENTION_PARAMETER} has no Default in template.yaml"
    assert match.group(1) == DEFAULT_DATA_RETENTION_DAYS


def test_a_host_publishing_its_retention_is_read_without_cloudformation(chat_world):
    """A host of contract revision 7 publishes DataRetentionInDays, so a chat
    with a host that has no CloudFormation stack to describe (a Terraform host
    with its label off) still keeps memory for that host's period."""
    for stack, days in (("StackA", "3"), ("StackB", "45")):
        CONTRACT[stack] = {
            "ContractVersion": "1",
            "ContractRevision": "7",
            "DataRetentionInDays": days,
        }
        PARAMETERS[stack] = RuntimeError("DescribeStacks must not be called")
    start = time.time()
    _chat("StackA")
    _chat("StackB")

    _assert_expires_after_days("StackA", 3, start)
    _assert_expires_after_days("StackB", 45, start)


def test_a_host_of_an_earlier_revision_is_read_through_cloudformation(chat_world):
    """Revision 6 does not publish the name, so it is not asked for and the
    stack's parameters answer."""
    CONTRACT["StackA"] = {
        "ContractVersion": "1",
        "ContractRevision": "6",
        "DataRetentionInDays": "3",
    }
    start = time.time()
    _chat("StackA")

    _assert_expires_after_days("StackA", 7, start)
