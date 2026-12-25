# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Deleting a stack deletes the Textract Insights projects and blueprints it made.

The blueprint sync records each project it creates in the stack's configuration
table (``TextractInsightsProject#<version>``) and pins one blueprint per class in
it; none is a CloudFormation resource, so a stack delete left them all (#2978).
``delete_stack`` now reads the records before the delete and, once the stack is
``DELETE_COMPLETE``, deletes those projects and then their blueprints, versions
first, and nothing it cannot tie to the stack.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from idp_sdk._core import textract_insights_cleanup as ti

pytestmark = pytest.mark.unit

STACK = "S1"
TABLE = "S1-ConfigurationTable-ABC"


class _ClientError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeCfn:
    def __init__(self, resources: Optional[List[Dict[str, str]]] = None):
        self.resources = (
            resources
            if resources is not None
            else [
                {
                    "LogicalResourceId": "ConfigurationTable",
                    "ResourceType": "AWS::DynamoDB::Table",
                    "PhysicalResourceId": TABLE,
                }
            ]
        )

    def get_paginator(self, name: str):
        assert name == "list_stack_resources"
        resources = self.resources

        class P:
            def paginate(self, StackName: str):  # noqa: N803
                yield {"StackResourceSummaries": resources}

        return P()


class FakeDynamo:
    def __init__(self, rows: List[Dict[str, str]]):
        self.rows = rows
        self.scans: List[Dict[str, Any]] = []

    def get_paginator(self, name: str):
        assert name == "scan"
        outer = self

        class P:
            def paginate(self, **kwargs):
                outer.scans.append(kwargs)
                prefix = kwargs["ExpressionAttributeValues"][":p"]["S"]
                yield {
                    "Items": [
                        {k: {"S": v} for k, v in row.items()}
                        for row in outer.rows
                        if row["Configuration"].startswith(prefix)
                    ]
                }

        return P()


class FakeTextract:
    """Projects pin blueprints; a blueprint has versions 1..n; deleting a
    blueprint while a version exists, or while a project pins it, is refused."""

    def __init__(
        self, projects: Dict[str, Dict[str, Any]], blueprints: Dict[str, Dict[str, Any]]
    ):
        self.projects = projects
        self.blueprints = blueprints
        self.calls: List[str] = []

    def get_project(self, ProjectArn: str):  # noqa: N803
        if ProjectArn not in self.projects:
            raise _ClientError("ResourceNotFoundException")
        p = self.projects[ProjectArn]
        return {
            "ProjectArn": ProjectArn,
            "ProjectName": p["name"],
            "CustomConfiguration": {
                "Blueprints": [
                    {"BlueprintArn": a, "BlueprintVersion": v} for a, v in p["pins"]
                ]
            },
        }

    def delete_project(self, ProjectArn: str):  # noqa: N803
        self.calls.append(f"delete_project:{ProjectArn}")
        self.projects.pop(ProjectArn)

    def list_projects(self, **kwargs):
        return {"Projects": [{"ProjectArn": a} for a in self.projects]}

    def get_blueprint(self, BlueprintArn: str):  # noqa: N803
        if BlueprintArn not in self.blueprints:
            raise _ClientError("ResourceNotFoundException")
        bp = self.blueprints[BlueprintArn]
        return {
            "BlueprintArn": BlueprintArn,
            "BlueprintName": bp["name"],
            "BlueprintVersion": str(max(bp["versions"], default=0) or ""),
        }

    def delete_blueprint(
        self, BlueprintArn: str, BlueprintVersion: Optional[str] = None
    ):  # noqa: N803
        self.calls.append(f"delete_blueprint:{BlueprintArn}:{BlueprintVersion}")
        bp = self.blueprints.get(BlueprintArn)
        if bp is None:
            raise _ClientError("ResourceNotFoundException")
        if BlueprintVersion is not None:
            if int(BlueprintVersion) not in bp["versions"]:
                raise _ClientError("ResourceNotFoundException")
            bp["versions"].remove(int(BlueprintVersion))
            return {}
        if bp["versions"]:
            raise _ClientError("ConflictException")
        if any(
            BlueprintArn in [a for a, _ in p["pins"]] for p in self.projects.values()
        ):
            raise _ClientError("ConflictException")
        del self.blueprints[BlueprintArn]
        return {}


def _row(version: str, arn: str, name: str) -> Dict[str, str]:
    return {
        "Configuration": f"TextractInsightsProject#{version}",
        "ProjectArn": arn,
        "ProjectName": name,
    }


def _world():
    rows = [
        _row("default", "arn:p1", "S1-default"),
        _row("v2", "arn:p2", "S1-v2"),
        {
            "Configuration": "BdaProject#default",
            "ProjectArn": "arn:bda",
            "ProjectName": "S1-default",
        },
        {"Configuration": "Config#default"} | {"ProjectArn": "", "ProjectName": ""},
    ]
    textract = FakeTextract(
        projects={
            "arn:p1": {
                "name": "S1-default",
                "pins": [("arn:b1", "2"), ("arn:shared", "1")],
            },
            "arn:p2": {"name": "S1-v2", "pins": [("arn:b2", "1"), ("arn:user", "1")]},
            # Another stack's project, which pins a blueprint p1 pins too.
            "arn:other": {"name": "S1-TF-default", "pins": [("arn:shared", "1")]},
        },
        blueprints={
            "arn:b1": {"name": "S1-Invoice-aaa", "versions": [1, 2]},
            "arn:b2": {"name": "S1-W2-bbb", "versions": [1]},
            "arn:shared": {"name": "S1-Shared-ccc", "versions": [1]},
            # Pinned by this stack's project, but not named for it.
            "arn:user": {"name": "my-own-blueprint", "versions": [1]},
            "arn:unrelated": {"name": "S1-Orphan-ddd", "versions": [1]},
        },
    )
    return rows, textract


def test_only_the_stacks_recorded_projects_and_their_blueprints_are_deleted():
    rows, textract = _world()
    dynamo = FakeDynamo(rows)
    projects, findings = ti.read_owned_projects(FakeCfn(), lambda: dynamo, STACK)
    assert findings == []
    assert sorted(p.arn for p in projects) == ["arn:p1", "arn:p2"]
    assert dynamo.scans[0]["TableName"] == TABLE

    report = ti.delete_owned_projects(textract, STACK, projects)

    assert sorted(report.projects_deleted) == ["S1-default", "S1-v2"]
    assert sorted(report.blueprints_deleted) == ["S1-Invoice-aaa", "S1-W2-bbb"]
    assert report.findings == []
    # Another stack's project and the blueprint it pins, a blueprint not named
    # for the stack, and one no deleted project pinned, are all left.
    assert set(textract.projects) == {"arn:other"}
    assert set(textract.blueprints) == {"arn:shared", "arn:user", "arn:unrelated"}
    # Versions before the blueprint, highest first.
    b1 = [c for c in textract.calls if c.startswith("delete_blueprint:arn:b1")]
    assert b1 == [
        "delete_blueprint:arn:b1:2",
        "delete_blueprint:arn:b1:1",
        "delete_blueprint:arn:b1:None",
    ]
    # Projects before any blueprint.
    first_bp = next(
        i for i, c in enumerate(textract.calls) if c.startswith("delete_bl")
    )
    assert all(c.startswith("delete_project") for c in textract.calls[:first_bp])


def test_a_record_not_named_for_the_stack_is_left_alone():
    rows = [_row("default", "arn:x", "IDP2-default")]
    projects, findings = ti.read_owned_projects(
        FakeCfn(), lambda: FakeDynamo(rows), STACK
    )
    assert projects == []
    assert len(findings) == 1 and "arn:x" in findings[0]


def test_a_project_the_service_names_differently_is_left_alone():
    _rows, textract = _world()
    textract.projects["arn:p1"]["name"] = "someone-else"
    report = ti.delete_owned_projects(
        textract, STACK, [ti.OwnedProject(arn="arn:p1", name="S1-default", row="r")]
    )
    assert report.projects_deleted == []
    assert "arn:p1" in textract.projects
    assert "arn:b1" in textract.blueprints


def test_no_blueprint_is_deleted_when_the_remaining_projects_cannot_be_listed():
    _rows, textract = _world()

    def _denied(**_kw):
        raise _ClientError("AccessDeniedException")

    textract.list_projects = _denied  # type: ignore[method-assign]
    report = ti.delete_owned_projects(
        textract, STACK, [ti.OwnedProject(arn="arn:p1", name="S1-default", row="r")]
    )
    assert report.projects_deleted == ["S1-default"]
    assert report.blueprints_deleted == []
    assert "arn:b1" in textract.blueprints
    assert len(report.findings) == 1


def test_a_stack_without_a_configuration_table_reads_nothing():
    def _no_client():
        raise AssertionError("no DynamoDB client is needed")

    assert ti.read_owned_projects(FakeCfn([]), _no_client, STACK) == ([], [])


def test_an_unreadable_table_is_a_finding_not_an_error():
    class Broken:
        def get_paginator(self, name):
            raise _ClientError("AccessDeniedException")

    projects, findings = ti.read_owned_projects(FakeCfn(), lambda: Broken(), STACK)
    assert projects == [] and len(findings) == 1


# --- through delete_stack -------------------------------------------------------


def _deployer(monkeypatch, *, delete_status: str, textract: FakeTextract, rows):
    from idp_sdk._core import stack as stack_mod

    events: List[str] = []

    class Cfn(FakeCfn):
        def describe_stacks(self, StackName: str):  # noqa: N803
            return {"Stacks": [{"StackId": "arn:S1", "StackStatus": "CREATE_COMPLETE"}]}

        def delete_stack(self, StackName: str) -> None:  # noqa: N803
            events.append("delete_stack")

    dynamo = FakeDynamo(rows)

    class Glue:
        def get_crawler(self, Name):  # noqa: N803
            return {"Crawler": {"State": "READY"}}

    clients = {"dynamodb": dynamo, "textract": textract, "glue": Glue()}
    deployer = stack_mod.StackDeployer.__new__(stack_mod.StackDeployer)
    deployer.region = "us-west-2"
    deployer.cfn = Cfn()
    monkeypatch.setattr(deployer, "_stack_exists", lambda *a, **k: True)
    monkeypatch.setattr(deployer, "_get_stack_buckets", lambda name: [])
    monkeypatch.setattr(deployer, "_cleanup_additional_resources", lambda sid: None)

    def _wait(name):
        events.append(f"waited:{delete_status}")
        return {"stack_name": name, "status": delete_status, "success": True}

    monkeypatch.setattr(deployer, "_wait_for_deletion", _wait)
    monkeypatch.setattr(
        stack_mod.boto3, "client", lambda service, **kw: clients[service]
    )
    # The cleanup takes its client from the blueprint sync's factory.
    monkeypatch.setattr(
        "idp_common.blueprints.textract_insights.textract_client",
        lambda region=None, **kw: textract,
    )
    return deployer, events


def test_delete_stack_deletes_the_projects_after_the_stack_is_gone(monkeypatch):
    rows, textract = _world()
    deployer, events = _deployer(
        monkeypatch, delete_status="DELETE_COMPLETE", textract=textract, rows=rows
    )
    original = textract.delete_project

    def _delete_project(ProjectArn):  # noqa: N803
        events.append("delete_project")
        return original(ProjectArn=ProjectArn)

    textract.delete_project = _delete_project  # type: ignore[method-assign]
    deployer.delete_stack(STACK, wait=True)
    assert events[:2] == ["delete_stack", "waited:DELETE_COMPLETE"]
    assert events.count("delete_project") == 2
    assert set(textract.projects) == {"arn:other"}


def test_a_failed_stack_delete_deletes_no_project(monkeypatch, caplog):
    rows, textract = _world()
    deployer, _events = _deployer(
        monkeypatch, delete_status="DELETE_FAILED", textract=textract, rows=rows
    )
    with caplog.at_level("WARNING"):
        deployer.delete_stack(STACK, wait=True)
    # The record may be gone with the table, so the projects are named now.
    named = [
        r.getMessage()
        for r in caplog.records
        if "DELETE_FAILED" in r.getMessage() and "Textract" in r.getMessage()
    ]
    assert len(named) == 1 and "S1-default" in named[0] and "S1-v2" in named[0]
    assert {"arn:p1", "arn:p2"} <= set(textract.projects)
    assert not any(c.startswith("delete_") for c in textract.calls)


def test_a_delete_not_waited_for_deletes_no_project(monkeypatch):
    rows, textract = _world()
    deployer, _events = _deployer(
        monkeypatch, delete_status="DELETE_COMPLETE", textract=textract, rows=rows
    )
    deployer.delete_stack(STACK, wait=False)
    assert not any(c.startswith("delete_") for c in textract.calls)


def test_a_textract_client_that_cannot_be_built_leaves_the_delete_as_it_was(
    monkeypatch, caplog
):
    """The stack is already deleted by then, so the cleanup only logs, as it
    does for a botocore without the insights operations, which the factory
    refuses with a clear error."""
    rows, textract = _world()
    deployer, events = _deployer(
        monkeypatch, delete_status="DELETE_COMPLETE", textract=textract, rows=rows
    )

    def _refuse(region=None, **kw):
        raise RuntimeError("this botocore has no Amazon Textract Insights operations")

    monkeypatch.setattr(
        "idp_common.blueprints.textract_insights.textract_client", _refuse
    )
    with caplog.at_level("WARNING"):
        result = deployer.delete_stack(STACK, wait=True)
    assert result["status"] == "DELETE_COMPLETE"
    assert events[:2] == ["delete_stack", "waited:DELETE_COMPLETE"]
    assert not any(c.startswith("delete_") for c in textract.calls)
    # The table went with the stack, so the warning is the last list of them.
    skipped = [
        r.getMessage()
        for r in caplog.records
        if "Textract Insights cleanup skipped" in r.getMessage()
    ]
    assert len(skipped) == 1 and "S1-default" in skipped[0] and "S1-v2" in skipped[0]


def test_the_cleanup_uses_the_blueprint_syncs_client(monkeypatch):
    """Project and blueprint calls are throttled tightly, so the cleanup uses the
    factory the sync uses (adaptive retries), for the stack's Region."""
    rows, textract = _world()
    deployer, _events = _deployer(
        monkeypatch, delete_status="DELETE_COMPLETE", textract=textract, rows=rows
    )
    regions = []

    def _factory(region=None, **kw):
        regions.append(region)
        return textract

    monkeypatch.setattr(
        "idp_common.blueprints.textract_insights.textract_client", _factory
    )
    deployer.delete_stack(STACK, wait=True)
    assert regions == ["us-west-2"]
    assert "arn:p1" not in textract.projects


def test_a_blueprint_with_more_versions_than_the_bound_is_still_deleted():
    """The bound limits how many versions are tried, from the highest down; it
    does not cap the version the deletes start from."""
    textract = FakeTextract(
        projects={"arn:p": {"name": "S1-v", "pins": [("arn:big", "60")]}},
        blueprints={"arn:big": {"name": "S1-Big-x", "versions": list(range(15, 61))}},
    )
    report = ti.delete_owned_projects(
        textract, STACK, [ti.OwnedProject(arn="arn:p", name="S1-v", row="r")]
    )
    assert report.blueprints_deleted == ["S1-Big-x"]
    assert "arn:big" not in textract.blueprints


def test_a_deleted_project_the_listing_still_reports_does_not_hold_its_blueprints():
    """ListProjects may report a project for a moment after DeleteProject; the
    projects this run deleted are left out of the "pinned elsewhere" set."""
    _rows, textract = _world()
    gone = {}
    real_delete = textract.delete_project

    def _delete(ProjectArn):  # noqa: N803
        gone[ProjectArn] = textract.projects[ProjectArn]
        return real_delete(ProjectArn=ProjectArn)

    def _lagging_list(**_kw):
        arns = list(textract.projects) + list(gone)
        return {"Projects": [{"ProjectArn": a} for a in arns]}

    real_get = textract.get_project

    def _get(ProjectArn):  # noqa: N803
        if ProjectArn in gone:
            p = gone[ProjectArn]
            return {
                "ProjectArn": ProjectArn,
                "ProjectName": p["name"],
                "CustomConfiguration": {
                    "Blueprints": [
                        {"BlueprintArn": a, "BlueprintVersion": v} for a, v in p["pins"]
                    ]
                },
            }
        return real_get(ProjectArn=ProjectArn)

    textract.delete_project = _delete  # type: ignore[method-assign]
    textract.list_projects = _lagging_list  # type: ignore[method-assign]
    # The lagging entry still answers GetProject with its old pins.
    textract.get_project = _get  # type: ignore[method-assign]
    report = ti.delete_owned_projects(
        textract, STACK, [ti.OwnedProject(arn="arn:p1", name="S1-default", row="r")]
    )
    assert report.blueprints_deleted == ["S1-Invoice-aaa"]
