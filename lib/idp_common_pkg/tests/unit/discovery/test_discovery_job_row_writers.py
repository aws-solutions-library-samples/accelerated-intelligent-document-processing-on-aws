# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every Lambda that writes a discovery job's status updates an existing row only.

A deleted job's row must stay deleted: an unconditional UpdateItem would create it
again holding only the status fields, with no owner, profile, source or expiry.
Each writer is run against a moto table, once for a job whose row exists and once
for one whose row does not.
"""

import importlib.util
import sys
import types
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

TABLE = "DiscoveryJobs"


def _repo_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "src" / "lambda" / "multi_doc_discovery").is_dir():
            return parent
    raise RuntimeError("repo root not found")


def _load(name: str, relative: str, monkeypatch):
    stub = types.ModuleType("aws_requests_auth.aws_auth")
    stub.AWSRequestsAuth = object  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "aws_requests_auth", types.ModuleType("x"))
    monkeypatch.setitem(sys.modules, "aws_requests_auth.aws_auth", stub)
    spec = importlib.util.spec_from_file_location(name, _repo_root() / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def table(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("DISCOVERY_TRACKING_TABLE", TABLE)
    monkeypatch.delenv("APPSYNC_API_URL", raising=False)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        created = ddb.create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "jobId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "jobId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        created.put_item(Item={"jobId": "live", "status": "QUEUED", "version": "v1"})
        yield created


def _multi_doc(monkeypatch):
    mod = _load(
        "mdd_appsync_status",
        "src/lambda/multi_doc_discovery/appsync_status.py",
        monkeypatch,
    )
    return lambda job_id: mod.update_status(job_id, "CLUSTERING")


def _processor(monkeypatch):
    mod = _load(
        "discovery_processor_writer",
        "src/lambda/discovery_processor/index.py",
        monkeypatch,
    )
    return lambda job_id: mod.update_job_status_direct(job_id, "COMPLETED")


def _optimizer(monkeypatch):
    mod = _load(
        "blueprint_optimization_writer",
        "src/lambda/blueprint_optimization/index.py",
        monkeypatch,
    )
    return lambda job_id: mod.update_job_status_direct(job_id, "OPTIMIZATION_COMPLETED")


WRITERS = [_multi_doc, _processor, _optimizer]


@pytest.mark.parametrize("writer", WRITERS, ids=lambda w: w.__name__.strip("_"))
def test_a_status_write_for_a_deleted_job_does_not_recreate_its_row(
    writer, table, monkeypatch
):
    write = writer(monkeypatch)
    write("deleted")
    assert "Item" not in table.get_item(Key={"jobId": "deleted"})


@pytest.mark.parametrize("writer", WRITERS, ids=lambda w: w.__name__.strip("_"))
def test_a_status_write_for_a_live_job_updates_it(writer, table, monkeypatch):
    write = writer(monkeypatch)
    write("live")
    item = table.get_item(Key={"jobId": "live"})["Item"]
    assert item["status"] != "QUEUED"
    assert item["version"] == "v1"


def test_the_multi_document_save_step_reads_whether_its_job_was_deleted(
    table, monkeypatch
):
    mod = _load(
        "mdd_appsync_status_deleted",
        "src/lambda/multi_doc_discovery/appsync_status.py",
        monkeypatch,
    )
    assert mod.job_was_deleted("live") is False
    assert mod.job_was_deleted("deleted") is True


def _update_item_tasks(states):
    for name, state in states.items():
        if str(state.get("Resource", "")).endswith(":dynamodb:updateItem"):
            yield name, state
        for branch in state.get("Branches", []):
            yield from _update_item_tasks(branch["States"])
        iterator = state.get("Iterator") or state.get("ItemProcessor")
        if iterator:
            yield from _update_item_tasks(iterator["States"])


def test_the_multi_document_state_machine_writes_an_existing_row_only():
    import json

    path = _repo_root() / "src/lambda/multi_doc_discovery/statemachine.asl.json"
    definition = json.loads(path.read_text())
    tasks = dict(_update_item_tasks(definition["States"]))
    assert tasks, "the state machine writes the job row directly"
    for name, task in tasks.items():
        assert (
            task["Parameters"].get("ConditionExpression") == "attribute_exists(jobId)"
        ), name
        caught = [
            catch
            for catch in task.get("Catch", [])
            if "DynamoDB.ConditionalCheckFailedException" in catch["ErrorEquals"]
        ]
        assert caught, name
        assert definition["States"][caught[0]["Next"]]["Type"] == "Succeed", name
