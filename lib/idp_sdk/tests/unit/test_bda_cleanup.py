# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Deleting a stack deletes only the BDA projects and blueprints it owns (#3058).

The delete used to remove every Bedrock Data Automation project and custom
blueprint whose name started with ``<stack>-``, which for stack ``S1`` included
everything stack ``S1-TF`` had. ``delete_stack`` now reads the projects the
stack's configuration table records (``BdaProject#<version>``) before the
delete and, once the stack is ``DELETE_COMPLETE``, deletes those projects and
then the blueprints they associated that nothing else still uses.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from idp_sdk._core import bda_cleanup as bda

pytestmark = pytest.mark.unit

STACK = "S1"
TABLE = "S1-ConfigurationTable-ABC"
MANAGED = "arn:aws:bedrock:us-west-2:aws:blueprint/bedrock-data-automation-public-w2"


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


class FakeBda:
    """Projects associate blueprints; a blueprint has versions 1..n; deleting a
    blueprint while a version exists, or while a project associates it, is
    refused, as the service refuses it."""

    def __init__(
        self,
        projects: Dict[str, Dict[str, Any]],
        blueprints: Dict[str, Dict[str, Any]],
    ):
        self.projects = projects
        self.blueprints = blueprints
        self.calls: List[str] = []

    def _project(self, arn: str, stage: str = "LIVE") -> Dict[str, Any]:
        p = self.projects[arn]
        pins = p.get("dev_pins", []) if stage == "DEVELOPMENT" else p["pins"]
        return {
            "projectArn": arn,
            "projectName": p["name"],
            "projectStage": stage,
            "customOutputConfiguration": {
                "blueprints": [
                    {"blueprintArn": a, "blueprintVersion": v, "blueprintStage": stage}
                    for a, v in pins
                ]
            },
        }

    def get_data_automation_project(self, projectArn: str, projectStage="LIVE"):  # noqa: N803
        if projectArn not in self.projects:
            raise _ClientError("ResourceNotFoundException")
        return {"project": self._project(projectArn, projectStage)}

    def delete_data_automation_project(self, projectArn: str):  # noqa: N803
        self.calls.append(f"delete_project:{projectArn}")
        if self.projects.get(projectArn, {}).get("stuck"):
            raise _ClientError("ConflictException")
        self.projects.pop(projectArn)
        return {"projectArn": projectArn, "status": "DELETED"}

    def list_data_automation_projects(self, **kwargs):
        """Two summaries a page, so the nextToken loop is exercised."""
        assert kwargs.get("projectStageFilter") == "ALL"
        summaries = []
        for arn, p in self.projects.items():
            summaries.append({"projectArn": arn, "projectStage": "LIVE"})
            if p.get("dev_pins"):
                summaries.append({"projectArn": arn, "projectStage": "DEVELOPMENT"})
        start = int(kwargs.get("nextToken") or 0)
        page: Dict[str, Any] = {"projects": summaries[start : start + 2]}
        if start + 2 < len(summaries):
            page["nextToken"] = str(start + 2)
        return page

    def get_blueprint(self, blueprintArn: str):  # noqa: N803
        if blueprintArn not in self.blueprints:
            raise _ClientError("ResourceNotFoundException")
        bp = self.blueprints[blueprintArn]
        return {
            "blueprint": {
                "blueprintArn": blueprintArn,
                "blueprintName": bp["name"],
                "blueprintVersion": str(max(bp["versions"], default=0) or ""),
            }
        }

    def delete_blueprint(
        self,
        blueprintArn: str,  # noqa: N803
        blueprintVersion: Optional[str] = None,  # noqa: N803
    ):
        self.calls.append(f"delete_blueprint:{blueprintArn}:{blueprintVersion}")
        bp = self.blueprints.get(blueprintArn)
        if bp is None:
            raise _ClientError("ResourceNotFoundException")
        if bp.get("stuck"):
            raise _ClientError("AccessDeniedException")
        if blueprintVersion is not None:
            if int(blueprintVersion) not in bp["versions"]:
                raise _ClientError("ResourceNotFoundException")
            bp["versions"].remove(int(blueprintVersion))
            return {}
        if bp["versions"]:
            raise _ClientError("ValidationException")
        for p in self.projects.values():
            if blueprintArn in [a for a, _ in p["pins"] + p.get("dev_pins", [])]:
                raise _ClientError("ValidationException")
        del self.blueprints[blueprintArn]
        return {}


def _row(version: str, arn: str, name: str) -> Dict[str, str]:
    return {
        "Configuration": f"BdaProject#{version}",
        "ProjectArn": arn,
        "ProjectName": name,
    }


def _world():
    """Stack ``S1`` and stack ``S1-TF`` in one account. Every one of ``S1-TF``'s
    names starts with ``S1-``, which is what the old prefix sweep keyed on."""
    rows = [
        _row("default", "arn:p1", "S1-default"),
        _row("v2", "arn:p2", "S1-v2"),
        {
            "Configuration": "TextractInsightsProject#default",
            "ProjectArn": "arn:ti",
            "ProjectName": "S1-default",
        },
        {"Configuration": "Config#default", "ProjectArn": "", "ProjectName": ""},
    ]
    service = FakeBda(
        projects={
            "arn:p1": {
                "name": "S1-default",
                "pins": [("arn:b1", "2"), ("arn:shared", "1"), (MANAGED, "1")],
            },
            "arn:p2": {"name": "S1-v2", "pins": [("arn:b2", "1"), ("arn:user", "1")]},
            # Stack S1-TF's project, named with S1's prefix, which associates a
            # blueprint S1's project associates too.
            "arn:tf": {
                "name": "S1-TF-default",
                "pins": [("arn:tf-b", "1"), ("arn:shared", "1")],
            },
            # A project of yet another stack that associates one only in its
            # DEVELOPMENT stage.
            "arn:dev": {"name": "other-v", "pins": [], "dev_pins": [("arn:b2", "1")]},
        },
        blueprints={
            "arn:b1": {"name": "S1-Invoice-aaa", "versions": [1, 2]},
            "arn:b2": {"name": "S1-W2-bbb", "versions": [1]},
            "arn:shared": {"name": "S1-Shared-ccc", "versions": [1]},
            "arn:user": {"name": "my-own-blueprint", "versions": [1]},
            "arn:tf-b": {"name": "S1-TF-Invoice-eee", "versions": [1]},
            "arn:unrelated": {"name": "S1-Orphan-ddd", "versions": [1]},
            MANAGED: {"name": "S1-looks-ours", "versions": [1]},
        },
    )
    return rows, service


def _owned(*pairs: tuple) -> List[bda.OwnedProject]:
    return [bda.OwnedProject(arn=a, name=n, row="r") for a, n in pairs]


def test_another_stack_whose_name_extends_this_one_keeps_everything():
    rows, service = _world()
    dynamo = FakeDynamo(rows)
    projects, findings = bda.read_owned_projects(FakeCfn(), lambda: dynamo, STACK)
    assert findings == []
    assert sorted(p.arn for p in projects) == ["arn:p1", "arn:p2"]
    assert dynamo.scans[0]["TableName"] == TABLE
    assert dynamo.scans[0]["ExpressionAttributeValues"][":p"]["S"] == "BdaProject#"

    report = bda.delete_owned_projects(service, STACK, projects)

    assert sorted(report.projects_deleted) == ["S1-default", "S1-v2"]
    assert report.blueprints_deleted == ["S1-Invoice-aaa"]
    assert report.findings == []
    # S1-TF's project and blueprints, a blueprint S1-TF still associates, one
    # another project associates in DEVELOPMENT, one not named for the stack,
    # an AWS-managed one, and one no deleted project associated are all left.
    assert set(service.projects) == {"arn:tf", "arn:dev"}
    assert set(service.blueprints) == {
        "arn:b2",
        "arn:shared",
        "arn:user",
        "arn:tf-b",
        "arn:unrelated",
        MANAGED,
    }
    assert not any("arn:tf" in c for c in service.calls)
    # Versions before the blueprint, highest first; projects before blueprints.
    b1 = [c for c in service.calls if c.startswith("delete_blueprint:arn:b1")]
    assert b1 == [
        "delete_blueprint:arn:b1:2",
        "delete_blueprint:arn:b1:1",
        "delete_blueprint:arn:b1:None",
    ]
    first_bp = next(i for i, c in enumerate(service.calls) if c.startswith("delete_bl"))
    assert all(c.startswith("delete_project") for c in service.calls[:first_bp])


def test_a_record_not_named_for_the_stack_is_left_alone():
    rows = [_row("default", "arn:x", "IDP2-default")]
    projects, findings = bda.read_owned_projects(
        FakeCfn(), lambda: FakeDynamo(rows), STACK
    )
    assert projects == []
    assert len(findings) == 1 and "arn:x" in findings[0]
    assert "Bedrock Data Automation" in findings[0]


def test_a_project_the_service_names_differently_is_left_alone():
    _rows, service = _world()
    service.projects["arn:p1"]["name"] = "someone-else"
    report = bda.delete_owned_projects(service, STACK, _owned(("arn:p1", "S1-default")))
    assert report.projects_deleted == []
    assert "arn:p1" in service.projects
    assert "arn:b1" in service.blueprints


def test_no_blueprint_is_deleted_when_the_remaining_projects_cannot_be_listed():
    _rows, service = _world()

    def _denied(**_kw):
        raise _ClientError("AccessDeniedException")

    service.list_data_automation_projects = _denied  # type: ignore[method-assign]
    report = bda.delete_owned_projects(service, STACK, _owned(("arn:p1", "S1-default")))
    assert report.projects_deleted == ["S1-default"]
    assert report.blueprints_deleted == []
    assert "arn:b1" in service.blueprints
    assert len(report.findings) == 1


def test_one_undeletable_project_does_not_stop_the_next():
    _rows, service = _world()
    service.projects["arn:p1"]["stuck"] = True
    report = bda.delete_owned_projects(
        service, STACK, _owned(("arn:p1", "S1-default"), ("arn:p2", "S1-v2"))
    )
    assert report.projects_deleted == ["S1-v2"]
    assert len(report.findings) == 1 and "S1-default" in report.findings[0]
    # The stuck project still associates b1, so b1 stays.
    assert "arn:b1" in service.blueprints


def test_one_undeletable_blueprint_does_not_stop_the_next():
    service = FakeBda(
        projects={"arn:p": {"name": "S1-v", "pins": [("arn:x", "1"), ("arn:y", "1")]}},
        blueprints={
            "arn:x": {"name": "S1-X-1", "versions": [1], "stuck": True},
            "arn:y": {"name": "S1-Y-2", "versions": [1]},
        },
    )
    report = bda.delete_owned_projects(service, STACK, _owned(("arn:p", "S1-v")))
    assert report.blueprints_deleted == ["S1-Y-2"]
    assert len(report.findings) == 1 and "S1-X-1" in report.findings[0]


def test_a_blueprint_with_no_version_is_still_deleted():
    service = FakeBda(
        projects={"arn:p": {"name": "S1-v", "pins": [("arn:x", None)]}},
        blueprints={"arn:x": {"name": "S1-X-1", "versions": []}},
    )
    report = bda.delete_owned_projects(service, STACK, _owned(("arn:p", "S1-v")))
    assert report.blueprints_deleted == ["S1-X-1"]
    assert "arn:x" not in service.blueprints


def test_a_stack_without_a_configuration_table_reads_nothing():
    def _no_client():
        raise AssertionError("no DynamoDB client is needed")

    assert bda.read_owned_projects(FakeCfn([]), _no_client, STACK) == ([], [])


# --- through delete_stack -------------------------------------------------------


def _deployer(monkeypatch, *, delete_status: str, service: FakeBda, rows):
    from idp_sdk._core import stack as stack_mod

    events: List[str] = []

    class Cfn(FakeCfn):
        def describe_stacks(self, StackName: str):  # noqa: N803
            return {"Stacks": [{"StackId": "arn:S1", "StackStatus": "CREATE_COMPLETE"}]}

        def delete_stack(self, StackName: str) -> None:  # noqa: N803
            events.append("delete_stack")

    class Glue:
        def get_crawler(self, Name):  # noqa: N803
            return {"Crawler": {"State": "READY"}}

    clients = {
        "dynamodb": FakeDynamo(rows),
        "bedrock-data-automation": service,
        "glue": Glue(),
    }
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
        stack_mod.boto3, "client", lambda service_name, **kw: clients[service_name]
    )
    # Not under test here; a textract client is never needed for these rows'
    # TextractInsightsProject# row unless the delete completes.
    monkeypatch.setattr(
        "idp_common.blueprints.textract_insights.textract_client",
        lambda region=None, **kw: (_ for _ in ()).throw(RuntimeError("no textract")),
    )
    return deployer, events


def test_delete_stack_deletes_the_owned_projects_after_the_stack_is_gone(monkeypatch):
    rows, service = _world()
    deployer, events = _deployer(
        monkeypatch, delete_status="DELETE_COMPLETE", service=service, rows=rows
    )
    original = service.delete_data_automation_project

    def _delete(projectArn):  # noqa: N803
        events.append("delete_project")
        return original(projectArn=projectArn)

    service.delete_data_automation_project = _delete  # type: ignore[method-assign]
    deployer.delete_stack(STACK, wait=True)
    assert events[:2] == ["delete_stack", "waited:DELETE_COMPLETE"]
    assert events.count("delete_project") == 2
    assert set(service.projects) == {"arn:tf", "arn:dev"}
    assert "arn:tf-b" in service.blueprints


def test_a_failed_stack_delete_deletes_no_project(monkeypatch, caplog):
    rows, service = _world()
    deployer, _events = _deployer(
        monkeypatch, delete_status="DELETE_FAILED", service=service, rows=rows
    )
    with caplog.at_level("WARNING"):
        deployer.delete_stack(STACK, wait=True)
    named = [
        r.getMessage()
        for r in caplog.records
        if "DELETE_FAILED" in r.getMessage()
        and "Bedrock Data Automation" in r.getMessage()
    ]
    assert len(named) == 1 and "S1-default" in named[0] and "S1-v2" in named[0]
    assert service.calls == []


def test_a_delete_not_waited_for_deletes_no_project(monkeypatch, caplog):
    rows, service = _world()
    deployer, _events = _deployer(
        monkeypatch, delete_status="DELETE_COMPLETE", service=service, rows=rows
    )
    with caplog.at_level("WARNING"):
        deployer.delete_stack(STACK, wait=False)
    assert service.calls == []
    assert any(
        "Not waiting" in r.getMessage() and "Bedrock Data Automation" in r.getMessage()
        for r in caplog.records
    )
