# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""TestSetBucketAutoDeleteFunction: empty the test-set bucket on stack delete only.

Only a Delete in a destroy row of the custom-resource contract's table empties the
bucket (every object version). A Delete sent because an update renamed or removed the
resource, or because an update rolls back, leaves every test set in place. A failed
emptying is answered with success, so a cleanup problem never blocks a stack delete.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path

import pytest

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
_spec = importlib.util.spec_from_file_location(
    "test_set_bucket_auto_delete_index", _HERE / "index.py"
)
assert _spec and _spec.loader
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


class _Versions:
    def __init__(self, state):
        self.state = state

    def all(self):
        return self

    def delete(self):
        if self.state.get("error"):
            raise RuntimeError(self.state["error"])
        self.state["emptied"].append(self.state["bucket"])


class _Bucket:
    def __init__(self, state, name):
        state["bucket"] = name
        self.object_versions = _Versions(state)


class _S3Resource:
    def __init__(self, state):
        self.state = state

    def Bucket(self, name):  # noqa: N802 - boto3's resource API
        return _Bucket(self.state, name)


@pytest.fixture
def world(monkeypatch):
    state = {"emptied": []}

    def resource(name, *args, **kwargs):
        assert name == "s3"
        return _S3Resource(state)

    monkeypatch.setattr(mod.boto3, "resource", resource)
    return state


PROPS = {"BucketName": "idp1-testset"}


def test_delete_on_a_stack_delete_empties_every_version(monkeypatch, world):
    harness = testing.Harness(monkeypatch, "DELETE_IN_PROGRESS")
    response = harness.invoke(
        mod.handler,
        testing.event(
            "Delete", PROPS, physical_id="test-stack-TestSetBucketAutoDelete"
        ),
    )
    assert world["emptied"] == ["idp1-testset"]
    assert response.status == cr.SUCCESS
    assert response.physical_id == "test-stack-TestSetBucketAutoDelete"


@pytest.mark.parametrize("request_type", ["Create", "Update"])
def test_create_and_update_touch_nothing(monkeypatch, world, request_type):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(
        mod.handler,
        testing.event(
            request_type,
            PROPS,
            physical_id=None if request_type == "Create" else "p",
            logical_id="TestSetBucketAutoDelete",
        ),
    )
    assert world["emptied"] == []
    assert response.status == cr.SUCCESS
    if request_type == "Create":
        # Nothing to adopt, and an id that is stable across runs.
        assert response.physical_id == "test-stack-TestSetBucketAutoDelete"


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_delete_follows_the_table(monkeypatch, world, row, adopted):
    status, stack_id, kind = row
    harness = testing.Harness(monkeypatch, status)
    pid = cr.physical_id_with("test-stack-R", adopted=adopted)
    response = harness.invoke(
        mod.handler, testing.event("Delete", PROPS, physical_id=pid, stack_id=stack_id)
    )
    assert response.status == cr.SUCCESS
    action = testing.expected_action(kind, adopted, cr.DeleteAction.KEEP)
    # remove_created is None: only DESTROY empties the bucket.
    emptied = action is cr.DeleteAction.DESTROY
    assert world["emptied"] == (["idp1-testset"] if emptied else []), (kind, action)


def test_the_cleanup_delete_of_a_renamed_resource_keeps_every_test_set(
    monkeypatch, world
):
    """What the old code did: it emptied the bucket on this Delete."""
    harness = testing.Harness(monkeypatch, "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS")
    harness.invoke(mod.handler, testing.event("Delete", PROPS, physical_id="old"))
    assert world["emptied"] == []


def test_a_failed_emptying_still_succeeds_and_says_so(monkeypatch, world):
    world["error"] = "AccessDenied"
    harness = testing.Harness(monkeypatch, "DELETE_IN_PROGRESS")
    response = harness.invoke(
        mod.handler, testing.event("Delete", PROPS, physical_id="p")
    )
    assert response.status == cr.SUCCESS
    assert "AccessDenied" in response.reason


@pytest.fixture
def root_level():
    root = logging.getLogger()
    before = root.level
    yield root
    root.setLevel(before)


@pytest.mark.parametrize(
    "value, expected",
    [("WARN", logging.WARNING), ("DEBUG", logging.DEBUG), (None, logging.INFO)],
)
def test_the_log_level_comes_from_log_level(monkeypatch, root_level, value, expected):
    """The function's LogLevel parameter, not a hardcoded INFO."""
    if value is None:
        monkeypatch.delenv("LOG_LEVEL", raising=False)
    else:
        monkeypatch.setenv("LOG_LEVEL", value)
    spec = importlib.util.spec_from_file_location(
        "test_set_auto_delete_level", _HERE / "index.py"
    )
    assert spec and spec.loader
    spec.loader.exec_module(importlib.util.module_from_spec(spec))

    assert root_level.level == expected
