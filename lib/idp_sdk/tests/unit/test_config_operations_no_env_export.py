# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Configuration operations for two stacks in one process use their own values.

The SDK's configuration operations used to write the stack's configuration table,
configuration bucket and Region into ``os.environ`` on every call
(``CONFIGURATION_TABLE_NAME``, ``CONFIGURATION_BUCKET``, ``AWS_REGION``,
``AWS_DEFAULT_REGION``). One process serving two stacks or two Regions (threads, a
notebook, the MCP server) then had one call read the other call's values: a
manager built for stack A could open stack B's table, cut its revision in B's
bucket, or resolve model defaults for B's Region. They are now bound per call with
``idp_common.deployment_env`` and the environment is never written.

Each test starts with a third, unrelated set of values already in the environment,
so a call that reads the environment instead of its own binding is caught as well
as a call that writes it.
"""

from __future__ import annotations

import os
import threading
from unittest.mock import MagicMock, patch

import pytest

from idp_sdk import IDPClient

SCOPED = (
    "CONFIGURATION_TABLE_NAME",
    "CONFIGURATION_BUCKET",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
)

AMBIENT = {
    "CONFIGURATION_TABLE_NAME": "ambient-table",
    "CONFIGURATION_BUCKET": "ambient-bucket",
    "AWS_REGION": "sa-east-1",
    "AWS_DEFAULT_REGION": "sa-east-1",
}

#: stack name -> (Region, table, bucket). B has no bucket, so it must not inherit
#: one from the environment or from A.
STACKS = {
    "stack-a": ("us-east-1", "table-a", "bucket-a"),
    "stack-b": ("eu-west-1", "table-b", None),
}


def _lookup(self, stack_name, logical_ids):
    """Stand-in for the stack lookup, answering per stack and checking the Region."""
    region, table, bucket = STACKS[stack_name]
    assert self._client._region == region
    found = {"ConfigurationTable": table}
    if bucket:
        found["ConfigurationBucket"] = bucket
    return found


class _Recorder:
    """Replaces ``ConfigurationManager.list_config_versions`` and records what the
    manager, and everything it reads through ``deployment_env``, saw."""

    def __init__(self, barrier: threading.Barrier | None = None):
        self.barrier = barrier
        self.seen: dict[str, dict] = {}
        self.lock = threading.Lock()

    def __call__(self, manager, *args, **kwargs):
        from idp_common import deployment_env
        from idp_common.regional_models import stack_region

        if self.barrier is not None:
            # Both calls are now in flight at once: each has looked its stack up
            # and built its manager, so a process-wide write by either is visible
            # to the other here.
            self.barrier.wait(timeout=10)
        observed = {
            "table": manager.table_name,
            "region": manager.region,
            "bucket": manager.revisions.bucket,
            "scoped_table": deployment_env.getenv("CONFIGURATION_TABLE_NAME"),
            "scoped_bucket": deployment_env.getenv("CONFIGURATION_BUCKET"),
            "stack_region": stack_region(),
        }
        with self.lock:
            self.seen[observed["table"]] = observed
        return []


def _expected(stack: str) -> dict:
    region, table, bucket = STACKS[stack]
    return {
        "table": table,
        "region": region,
        "bucket": bucket or "",
        "scoped_table": table,
        "scoped_bucket": bucket or "",
        "stack_region": region,
    }


@pytest.fixture
def ambient(monkeypatch):
    for name, value in AMBIENT.items():
        monkeypatch.setenv(name, value)
    yield
    # Checked by each test; restored by monkeypatch regardless.


def _environment() -> dict:
    return {name: os.environ.get(name) for name in SCOPED}


def _run(recorder):
    from idp_common.config.configuration_manager import ConfigurationManager
    from idp_sdk.operations.config import ConfigOperation

    return (
        patch.object(ConfigOperation, "_lookup_stack_resources", _lookup),
        patch.object(
            ConfigurationManager,
            "list_config_versions",
            lambda manager, *args, **kwargs: recorder(manager, *args, **kwargs),
        ),
        patch("idp_common.config.configuration_manager.boto3", MagicMock()),
    )


@pytest.mark.unit
def test_two_stacks_in_turn_each_use_their_own_values(ambient):
    recorder = _Recorder()
    clients = {
        stack: IDPClient(stack_name=stack, region=STACKS[stack][0]) for stack in STACKS
    }
    lookup, listing, boto = _run(recorder)
    with lookup, listing, boto:
        for stack, client in clients.items():
            client.config.list()

    assert recorder.seen == {STACKS[stack][1]: _expected(stack) for stack in STACKS}
    assert _environment() == AMBIENT, "a configuration operation wrote os.environ"

    # Nor is anything left bound in the caller's context: a library read after the
    # calls answers from the environment, as it did before them.
    from idp_common import deployment_env

    for name, value in AMBIENT.items():
        assert deployment_env.getenv(name) == value


@pytest.mark.unit
def test_two_stacks_on_two_threads_at_once_each_use_their_own_values(ambient):
    recorder = _Recorder(threading.Barrier(2))
    clients = {
        stack: IDPClient(stack_name=stack, region=STACKS[stack][0]) for stack in STACKS
    }
    errors: list[BaseException] = []

    def work(client):
        try:
            client.config.list()
        except BaseException as e:  # noqa: BLE001 - re-raised below
            errors.append(e)

    lookup, listing, boto = _run(recorder)
    with lookup, listing, boto:
        threads = [
            threading.Thread(target=work, args=(client,)) for client in clients.values()
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

    assert not errors, errors
    assert recorder.seen == {STACKS[stack][1]: _expected(stack) for stack in STACKS}
    assert _environment() == AMBIENT, "a configuration operation wrote os.environ"


@pytest.mark.unit
def test_one_client_shared_by_two_threads_for_two_stacks(ambient):
    """One ``IDPClient`` (one Region) used for two stacks from two threads.

    The operation object is shared, so nothing per call may live on it.
    """
    stacks = {
        "stack-a": ("us-east-1", "table-a", "bucket-a"),
        "stack-c": ("us-east-1", "table-c", "bucket-c"),
    }
    recorder = _Recorder(threading.Barrier(2))
    client = IDPClient(region="us-east-1")
    errors: list[BaseException] = []

    def work(stack):
        try:
            client.config.list(stack_name=stack)
        except BaseException as e:  # noqa: BLE001 - re-raised below
            errors.append(e)

    with patch.dict(STACKS, stacks):
        lookup, listing, boto = _run(recorder)
        with lookup, listing, boto:
            threads = [threading.Thread(target=work, args=(s,)) for s in stacks]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)

        assert not errors, errors
        assert recorder.seen == {stacks[s][1]: _expected(s) for s in stacks}
    assert _environment() == AMBIENT, "a configuration operation wrote os.environ"
