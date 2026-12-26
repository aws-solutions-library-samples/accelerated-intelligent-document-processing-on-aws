# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``idp_common.deployment_env``: per-call deployment values, and their readers.

A process that serves several stacks (the SDK, a notebook, the MCP server) binds
one stack's configuration table, bucket and Region per call instead of writing
them into ``os.environ``. These tests pin what the binding means for the readers
in this library, starting each time from unrelated values in the environment.
"""

from __future__ import annotations

import threading
from unittest.mock import MagicMock, patch

import pytest

from idp_common import deployment_env

AMBIENT = {
    "CONFIGURATION_TABLE_NAME": "ambient-table",
    "CONFIGURATION_BUCKET": "ambient-bucket",
    "AWS_REGION": "sa-east-1",
    "AWS_DEFAULT_REGION": "sa-east-1",
}


@pytest.fixture
def ambient(monkeypatch):
    for name, value in AMBIENT.items():
        monkeypatch.setenv(name, value)


@pytest.mark.unit
def test_outside_a_scope_getenv_is_the_environment(ambient):
    for name, value in AMBIENT.items():
        assert deployment_env.getenv(name) == value
    assert deployment_env.bound_region() is None


@pytest.mark.unit
def test_a_scope_wins_and_ends_with_the_block(ambient):
    import os

    with deployment_env.deployment_scope(
        configuration_table="t", configuration_bucket="b", region="eu-west-1"
    ):
        assert deployment_env.getenv("CONFIGURATION_TABLE_NAME") == "t"
        assert deployment_env.getenv("CONFIGURATION_BUCKET") == "b"
        assert deployment_env.getenv("AWS_REGION") == "eu-west-1"
        assert deployment_env.getenv("AWS_DEFAULT_REGION") == "eu-west-1"
        assert deployment_env.bound_region() == "eu-west-1"
        assert {n: os.environ[n] for n in AMBIENT} == AMBIENT
    for name, value in AMBIENT.items():
        assert deployment_env.getenv(name) == value


@pytest.mark.unit
def test_a_stack_without_a_bucket_does_not_read_the_environments(ambient):
    """An empty bound bucket means "none", not "fall through to the environment"."""
    with deployment_env.deployment_scope(configuration_table="t"):
        assert deployment_env.getenv("CONFIGURATION_BUCKET") == ""
        # No Region bound: the environment's is read, as before.
        assert deployment_env.getenv("AWS_REGION") == "sa-east-1"
        assert deployment_env.bound_region() is None


@pytest.mark.unit
def test_a_binding_is_private_to_its_thread(ambient):
    barrier = threading.Barrier(2)
    seen: dict[str, tuple] = {}

    def work(table, region):
        with deployment_env.deployment_scope(configuration_table=table, region=region):
            barrier.wait(timeout=10)
            from idp_common.regional_models import stack_region

            seen[table] = (
                deployment_env.getenv("CONFIGURATION_TABLE_NAME"),
                stack_region(),
            )

    threads = [
        threading.Thread(target=work, args=("table-a", "us-east-1")),
        threading.Thread(target=work, args=("table-b", "eu-central-1")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert seen == {
        "table-a": ("table-a", "us-east-1"),
        "table-b": ("table-b", "eu-central-1"),
    }


@pytest.mark.unit
def test_configuration_manager_reads_the_scope(ambient):
    from idp_common.config import configuration_manager as cm

    with patch.object(cm, "boto3", MagicMock()) as boto3:
        with deployment_env.deployment_scope(
            configuration_table="t", configuration_bucket="b", region="eu-west-1"
        ):
            manager = cm.ConfigurationManager()
        assert manager.table_name == "t"
        assert manager.region == "eu-west-1"
        assert manager.revisions.bucket == "b"
        assert boto3.resource.call_args.kwargs["region_name"] == "eu-west-1"

        # Outside a scope: the environment's table and bucket, and boto3's own
        # Region resolution (region_name=None), exactly as a Lambda has it.
        manager = cm.ConfigurationManager()
        assert manager.table_name == "ambient-table"
        assert manager.region is None
        assert manager.revisions.bucket == "ambient-bucket"

        # Explicit arguments win over both.
        with deployment_env.deployment_scope(
            configuration_table="t", configuration_bucket="b", region="eu-west-1"
        ):
            manager = cm.ConfigurationManager(
                table_name="x", region="ap-south-1", bucket="y"
            )
        assert (manager.table_name, manager.region, manager.revisions.bucket) == (
            "x",
            "ap-south-1",
            "y",
        )


@pytest.mark.unit
def test_model_limits_are_cached_per_table_and_region(ambient, monkeypatch):
    """The effective-limits cache must not answer one stack with another's limits."""
    from idp_common.bedrock import model_utils

    reads: list[tuple] = []

    def fake_ddb():
        key = (
            deployment_env.getenv("CONFIGURATION_TABLE_NAME"),
            deployment_env.bound_region(),
        )
        reads.append(key)
        return [{"pattern": key[0], "max_output_tokens": 1}]

    monkeypatch.setattr(model_utils, "_load_model_limits_from_dynamodb", fake_ddb)
    model_utils._clear_model_limits_cache()
    try:
        with deployment_env.deployment_scope(
            configuration_table="a", region="us-east-1"
        ):
            first = model_utils._get_effective_model_limits()
            again = model_utils._get_effective_model_limits()
        with deployment_env.deployment_scope(
            configuration_table="b", region="eu-west-1"
        ):
            second = model_utils._get_effective_model_limits()
    finally:
        model_utils._clear_model_limits_cache()

    assert first == again and first[0]["pattern"] == "a"
    assert second[0]["pattern"] == "b"
    assert reads == [("a", "us-east-1"), ("b", "eu-west-1")]


@pytest.mark.unit
def test_the_bootstrap_test_set_upload_uses_the_bound_region(ambient, monkeypatch):
    """boto3 cannot see a scope, so the upload passes the bound Region itself."""
    from idp_common.synthesis import packet_io

    monkeypatch.delenv("AWS_DEFAULT_REGION")
    built = []

    def client(service, **kwargs):
        built.append((service, kwargs.get("region_name")))
        return MagicMock()

    with patch("boto3.client", client):
        with deployment_env.deployment_scope(
            configuration_table="t", region="eu-west-1"
        ):
            packet_io.upload_packet_to_test_set([], "ts", "bucket")
        packet_io.upload_packet_to_test_set([], "ts", "bucket")

    assert built == [("s3", "eu-west-1"), ("s3", None)]


@pytest.mark.unit
def test_clear_drops_a_binding_left_in_the_current_context(ambient):
    token = deployment_env.bind(configuration_table="left-behind", region="eu-west-1")
    try:
        deployment_env.clear()
        assert deployment_env.getenv("CONFIGURATION_TABLE_NAME") == "ambient-table"
        assert deployment_env.bound_region() is None
    finally:
        deployment_env.reset(token)


@pytest.mark.unit
def test_isolated_undoes_a_bind_and_restored_carries_a_binding_to_a_thread(ambient):
    with deployment_env.deployment_scope(
        configuration_table="outer", region="us-east-1"
    ):
        with deployment_env.isolated():
            deployment_env.bind(configuration_table="inner", region="eu-west-1")
            assert deployment_env.getenv("CONFIGURATION_TABLE_NAME") == "inner"
        assert deployment_env.getenv("CONFIGURATION_TABLE_NAME") == "outer"

        binding = deployment_env.current()
        seen = []

        def worker():
            seen.append(deployment_env.getenv("CONFIGURATION_TABLE_NAME"))
            with deployment_env.restored(binding):
                seen.append(deployment_env.getenv("CONFIGURATION_TABLE_NAME"))

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(timeout=10)
    assert seen == ["ambient-table", "outer"]


@pytest.mark.unit
def test_an_agent_scope_binds_a_stacks_agent_values_and_ends_with_the_block(ambient):
    import os

    values = {
        "AWS_STACK_NAME": "StackA",
        "TRACKING_TABLE_NAME": "a-tracking",
        "ATHENA_DATABASE": "",
        "LOOKUP_FUNCTION_NAME": None,
        "AWS_REGION": "eu-west-1",
    }
    with deployment_env.agent_scope(values):
        assert deployment_env.getenv("AWS_STACK_NAME") == "StackA"
        assert deployment_env.getenv("TRACKING_TABLE_NAME") == "a-tracking"
        # Bound empty: this stack has none, not the environment's.
        assert deployment_env.getenv("ATHENA_DATABASE", "default") == ""
        # Given as None: left to the environment.
        assert deployment_env.getenv("LOOKUP_FUNCTION_NAME", "fallback") == "fallback"
        # Either Region spelling binds both.
        assert deployment_env.getenv("AWS_DEFAULT_REGION") == "eu-west-1"
        assert deployment_env.bound_region() == "eu-west-1"
        # Not bound: the environment's.
        assert deployment_env.getenv("CONFIGURATION_TABLE_NAME") == "ambient-table"
        assert {n: os.environ[n] for n in AMBIENT} == AMBIENT
    assert deployment_env.current() is None
    assert deployment_env.getenv("AWS_REGION") == "sa-east-1"


@pytest.mark.unit
def test_an_agent_scope_refuses_a_name_that_is_not_a_deployment_variable():
    with pytest.raises(ValueError, match="PATH"):
        deployment_env.bind_values({"PATH": "/tmp"})
    assert set(deployment_env.AGENT_VARIABLES).isdisjoint(
        deployment_env.SCOPED_VARIABLES
    )
