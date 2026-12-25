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


#: Every operation class whose methods reach `ConfigOperation._configure_config_env`.
#: A class that calls it and is not decorated would leave the binding in its
#: caller's context after the call.
def _binding_classes():
    from idp_sdk.operations.config import ConfigOperation
    from idp_sdk.operations.discovery import DiscoveryOperation
    from idp_sdk.operations.fit_check import FitCheckOperation
    from idp_sdk.operations.terraform import GenaiIdpTerraformMigration

    return (
        ConfigOperation,
        DiscoveryOperation,
        FitCheckOperation,
        GenaiIdpTerraformMigration,
    )


@pytest.mark.unit
def test_every_public_method_of_a_binding_class_runs_in_its_own_context():
    import inspect

    def function_of(member):
        if isinstance(member, (staticmethod, classmethod)):
            return member.__func__
        return member

    unwrapped = [
        f"{cls.__name__}.{name}"
        for cls in _binding_classes()
        for name, member in vars(cls).items()
        if not name.startswith("_")
        and inspect.isfunction(function_of(member))
        and not hasattr(function_of(member), "__wrapped__")
    ]
    assert not unwrapped, unwrapped
    # Static methods included: `ConfigOperation.parse_features` is one.
    from idp_sdk.operations.config import ConfigOperation

    assert hasattr(vars(ConfigOperation)["parse_features"].__func__, "__wrapped__")


@pytest.mark.unit
def test_every_class_that_binds_is_decorated():
    """Every class in ``idp_sdk/operations/`` that calls the binding, found from
    the source, so a new one there is covered. A private caller outside that
    package (the CLI's ``bootstrap`` command) binds in its own context by design."""
    import ast
    import inspect

    import idp_sdk.operations as operations_package

    root = os.path.dirname(operations_package.__file__)
    callers = set()
    for filename in sorted(os.listdir(root)):
        if not filename.endswith(".py"):
            continue
        with open(os.path.join(root, filename), encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            calls = {
                inner.func.attr
                for inner in ast.walk(node)
                if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute)
            }
            if "_configure_config_env" in calls:
                callers.add(node.name)
    decorated = {cls.__name__ for cls in _binding_classes()}
    assert callers, "no class calls _configure_config_env; the probe is broken"
    assert callers <= decorated, sorted(callers - decorated)
    for cls in _binding_classes():
        assert any(
            hasattr(member, "__wrapped__")
            for name, member in vars(cls).items()
            if not name.startswith("_") and inspect.isfunction(member)
        ), cls.__name__


@pytest.mark.unit
def test_a_public_generator_or_coroutine_is_refused():
    from idp_sdk._core.call_scope import isolated_calls

    with pytest.raises(TypeError, match="generator or coroutine"):

        @isolated_calls
        class _Streams:
            def items(self):
                yield 1

    with pytest.raises(TypeError, match="generator or coroutine"):

        @isolated_calls
        class _Async:
            async def fetch(self):
                return 1


@pytest.mark.unit
def test_stack_mode_discovery_reaches_the_stacks_region_not_the_shells(
    ambient, monkeypatch, tmp_path
):
    """No ``--region``: the stack is found in boto3's Region, and discovery uses it.

    ``AWS_REGION`` names one Region and the session (``AWS_DEFAULT_REGION``)
    another. The SDK finds the stack through the session's, so discovery must read
    and write the configuration there too, not in the Region the shell exports.
    """
    import boto3

    from idp_common import deployment_env
    from idp_sdk.operations.config import ConfigOperation
    from idp_sdk.operations.discovery import DiscoveryOperation

    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-1")
    monkeypatch.setattr(boto3, "DEFAULT_SESSION", None)
    seen = {}

    class FakeDiscovery:
        def __init__(self, **kwargs):
            seen["region"] = kwargs.get("region")
            seen["bound_region"] = deployment_env.getenv("AWS_REGION")
            seen["table"] = deployment_env.getenv("CONFIGURATION_TABLE_NAME")

        def discovery_classes_with_document_local(self, **kwargs):
            return {"schema": {"$id": "W2", "type": "object", "properties": {}}}

    def lookup(self, stack_name, logical_ids):
        assert self._resolved_region() == "eu-west-1"
        return {"ConfigurationTable": "table-eu", "ConfigurationBucket": "bucket-eu"}

    document = tmp_path / "doc.pdf"
    document.write_bytes(b"%PDF-1.4")
    with (
        patch.object(ConfigOperation, "_lookup_stack_resources", lookup),
        patch.object(DiscoveryOperation, "_hook_staging_bucket", lambda s, n: None),
        patch("idp_common.discovery.classes_discovery.ClassesDiscovery", FakeDiscovery),
    ):
        IDPClient(stack_name="stack-eu").discovery.run(str(document))

    assert seen == {
        "region": "eu-west-1",
        "bound_region": "eu-west-1",
        "table": "table-eu",
    }
    assert os.environ["AWS_REGION"] == "us-east-1"


@pytest.mark.unit
def test_a_public_static_or_class_method_that_binds_is_contained(ambient):
    from idp_common import deployment_env
    from idp_sdk._core.call_scope import isolated_calls

    @isolated_calls
    class _Binds:
        @staticmethod
        def static():
            deployment_env.bind(configuration_table="static-table")
            return deployment_env.getenv("CONFIGURATION_TABLE_NAME")

        @classmethod
        def klass(cls):
            deployment_env.bind(configuration_table="class-table")
            return deployment_env.getenv("CONFIGURATION_TABLE_NAME")

    assert _Binds.static() == "static-table"
    assert _Binds().klass() == "class-table"
    assert deployment_env.getenv("CONFIGURATION_TABLE_NAME") == "ambient-table"
