# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""DashboardMergerFunction under the custom-resource contract.

Create adopts a merged dashboard that already exists under the fixed name, and a
Delete removes it only where the contract's table says the resource is going away:
the old handler deleted the fixed-name dashboard on every Delete, including the one a
renamed successor had just written.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

_HERE = Path(__file__).resolve().parent
MERGED = "test-stack-us-east-1"
PROPS = {
    "MergedDashboardName": MERGED,
    "Dashboard1Name": "one",
    "Dashboard2Name": "two",
}
WIDGET = {
    "type": "metric",
    "x": 0,
    "y": 0,
    "width": 6,
    "height": 6,
    "properties": {"metrics": [["AWS/Lambda", "Invocations"]], "region": "us-east-1"},
}


class _NotFound(Exception):
    pass


class _CloudWatch:
    """The four CloudWatch dashboard calls the handler makes, in memory.

    moto's CloudWatch does not parse the dashboard responses of the installed
    botocore, so this stands in for it.
    """

    def __init__(self):
        self.dashboards = {}

    def put_dashboard(self, DashboardName, DashboardBody):  # noqa: N803
        self.dashboards[DashboardName] = DashboardBody

    def get_dashboard(self, DashboardName):  # noqa: N803
        from botocore.exceptions import ClientError

        if DashboardName not in self.dashboards:
            raise ClientError(
                {"Error": {"Code": "ResourceNotFound", "Message": "no"}}, "GetDashboard"
            )
        return {"DashboardBody": self.dashboards[DashboardName]}

    def delete_dashboards(self, DashboardNames):  # noqa: N803
        for name in DashboardNames:
            self.dashboards.pop(name, None)

    def list_dashboards(self, DashboardNamePrefix=""):  # noqa: N803
        return {
            "DashboardEntries": [
                {"DashboardName": n}
                for n in self.dashboards
                if n.startswith(DashboardNamePrefix)
            ]
        }

    def get_paginator(self, name):
        assert name == "list_dashboards"
        outer = self

        class _P:
            def paginate(self, **kwargs):
                yield outer.list_dashboards(**kwargs)

        return _P()


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    cw = _CloudWatch()
    for name in ("one", "two"):
        cw.put_dashboard(
            DashboardName=name, DashboardBody=json.dumps({"widgets": [WIDGET]})
        )
    sys.path.insert(0, str(_HERE))
    try:
        spec = importlib.util.spec_from_file_location(
            "dashboard_merger_index", _HERE / "index.py"
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(_HERE))
    monkeypatch.setattr(module, "cloudwatch", cw)
    yield module, cw


def _exists(cw):
    return MERGED in cw.dashboards


def test_create_writes_the_merged_dashboard(monkeypatch, world):
    module, cw = world
    harness = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
    response = harness.invoke(module.handler, testing.event("Create", PROPS))
    assert response.status == cr.SUCCESS
    assert response.physical_id == MERGED
    assert response.data == {"DashboardName": MERGED}
    assert _exists(cw)


def test_create_adopts_an_existing_dashboard(monkeypatch, world):
    module, cw = world
    cw.put_dashboard(DashboardName=MERGED, DashboardBody=json.dumps({"widgets": []}))
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(module.handler, testing.event("Create", PROPS))
    assert response.status == cr.SUCCESS
    assert response.physical_id == testing.adopted_id(MERGED)
    body = json.loads(cw.get_dashboard(DashboardName=MERGED)["DashboardBody"])
    assert body["widgets"], "the adopted dashboard is re-merged in place"


def test_a_missing_source_dashboard_fails_the_create(monkeypatch, world):
    module, _cw = world
    harness = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
    response = harness.invoke(
        module.handler, testing.event("Create", dict(PROPS, Dashboard2Name="absent"))
    )
    assert response.status == cr.FAILED
    assert "absent" in response.reason


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_delete_follows_the_table(monkeypatch, world, row, adopted):
    status, stack_id, kind = row
    module, cw = world
    cw.put_dashboard(
        DashboardName=MERGED, DashboardBody=json.dumps({"widgets": [WIDGET]})
    )
    harness = testing.Harness(monkeypatch, status)
    pid = cr.physical_id_with(MERGED, adopted=adopted)
    response = harness.invoke(
        module.handler,
        testing.event("Delete", PROPS, physical_id=pid, stack_id=stack_id),
    )
    assert response.status == cr.SUCCESS
    removed = testing.expected_action(kind, adopted) is not cr.DeleteAction.KEEP
    assert _exists(cw) is not removed, (kind, adopted)


def test_the_rollback_delete_of_an_adopted_dashboard_keeps_it(monkeypatch, world):
    """The audit's DESTRUCTIVE row, rollback side: the old Delete removed the
    dashboard the resource the rollback returns to still owns."""
    module, cw = world
    cw.put_dashboard(
        DashboardName=MERGED, DashboardBody=json.dumps({"widgets": [WIDGET]})
    )
    harness = testing.Harness(
        monkeypatch, "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"
    )
    harness.invoke(
        module.handler,
        testing.event("Delete", PROPS, physical_id=testing.adopted_id(MERGED)),
    )
    assert _exists(cw)
