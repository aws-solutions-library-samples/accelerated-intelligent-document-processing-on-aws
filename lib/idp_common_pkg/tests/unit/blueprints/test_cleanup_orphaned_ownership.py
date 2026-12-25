# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The orphaned-blueprint cleanup deletes only blueprints its own stack owns.

``BlueprintService.cleanup_orphaned_blueprints`` (``idp-cli config-sync-blueprints
--direction cleanup-orphaned``, ``config.sync_bda(direction="cleanup_orphaned")``,
the ``syncBdaIdp`` operation) used to delete every blueprint in the account whose
name started with ``<stack>-`` and that the named profile's classes did not
account for. ``IDP1-`` also starts every blueprint of a stack named ``IDP1-TF``,
so cleaning up ``IDP1`` deleted the other deployment's blueprints (#3101).

These tests put three stacks whose names prefix each other (``IDP1``,
``IDP1-TF``, ``IDP10``) into one account: two real configuration tables on moto's
DynamoDB and a fake blueprint service, once for Bedrock Data Automation and once
for Textract Insights. moto implements neither service.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Set, Tuple
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

from idp_common.config.configuration_manager import ConfigurationManager
from idp_common.config.constants import CONFIG_TYPE_CONFIG
from idp_common.config.models import IDPConfig

pytestmark = pytest.mark.unit

REGION = "us-east-1"
ACCOUNT = "123456789012"
BUCKET = "cleanup-ownership-config-bucket"
TABLES = {"IDP1": "idp1-config", "IDP1-TF": "idp1-tf-config"}

BACKENDS = {
    "bda": (
        f"arn:aws:bedrock:{REGION}:{ACCOUNT}:data-automation-project/",
        f"arn:aws:bedrock:{REGION}:{ACCOUNT}:blueprint/",
        "BdaProject#",
    ),
    "textract-insights": (
        f"arn:aws:textract:{REGION}:{ACCOUNT}:project/",
        f"arn:aws:textract:{REGION}:{ACCOUNT}:blueprint/",
        "TextractInsightsProject#",
    ),
}


class Account:
    """The blueprint service's view of one account: projects per stage, and the
    account's own blueprints by name."""

    def __init__(self, blueprint_prefix: str):
        self.blueprint_prefix = blueprint_prefix
        self.names: Dict[str, str] = {}
        # (project arn, stage) -> associated blueprint arns
        self.projects: Dict[Tuple[str, str], List[str]] = {}
        self.deleted: List[str] = []

    def blueprint(self, name: str) -> str:
        arn = f"{self.blueprint_prefix}{name.lower()}"
        self.names[arn] = name
        return arn


class FakeCreator:
    def __init__(self, account: Account):
        self.account = account

    def list_blueprints(self, projectArn: str, projectStage: str = "LIVE"):
        arns = self.account.projects.get((projectArn, projectStage), [])
        return {
            "blueprints": [{"blueprintArn": a, "blueprintVersion": "1"} for a in arns]
        }

    def list_all_blueprints_with_prefix(self, prefix: str, *, strict: bool = False):
        return [
            {"blueprintArn": arn, "blueprintName": name, "blueprintVersion": "1"}
            for arn, name in self.account.names.items()
            if name.startswith(prefix)
        ]

    def blueprints_associated_by_projects(
        self, *, except_live_of: Optional[str] = None
    ) -> Set[str]:
        found: Set[str] = set()
        for (arn, stage), arns in self.account.projects.items():
            if arn == except_live_of and stage == "LIVE":
                continue
            found.update(arns)
        return found

    def update_project_with_custom_configurations(
        self, projectArn, customConfiguration
    ):
        self.account.projects[(projectArn, "LIVE")] = [
            bp["blueprintArn"] for bp in customConfiguration["blueprints"]
        ]

    def delete_blueprint(self, blueprint_arn, blueprint_version=None):
        if any(blueprint_arn in arns for arns in self.account.projects.values()):
            raise AssertionError(f"{blueprint_arn} deleted while still associated")
        self.account.deleted.append(self.account.names.pop(blueprint_arn))
        return True


def _table(name: str):
    return boto3.resource("dynamodb", region_name=REGION).create_table(
        TableName=name,
        KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "Configuration", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )


def _service(stack: str, project_arn: str, account: Account, monkeypatch):
    from idp_common.blueprints.service import BlueprintService

    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", TABLES[stack])
    with (
        patch("idp_common.blueprints.service.BDABlueprintCreator"),
        patch("idp_common.blueprints.service.TextractInsightsBlueprintCreator"),
    ):
        svc = BlueprintService(
            dataAutomationProjectArn=project_arn, region=REGION, stack_name=stack
        )
    svc.config_manager = ConfigurationManager(table_name=TABLES[stack], region=REGION)
    svc.blueprint_creator = FakeCreator(account)
    return svc


@pytest.fixture(params=sorted(BACKENDS))
def world(request, monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("CONFIGURATION_BUCKET", BUCKET)
    project_prefix, blueprint_prefix, row = BACKENDS[request.param]
    with mock_aws():
        boto3.client("s3", region_name=REGION).create_bucket(Bucket=BUCKET)
        tables = {stack: _table(name) for stack, name in TABLES.items()}
        manager = ConfigurationManager(table_name=TABLES["IDP1"], region=REGION)
        manager.save_configuration(
            CONFIG_TYPE_CONFIG,
            IDPConfig(classes=[{"$id": "Invoice", "type": "object"}]),
            version="v1",
        )
        account = Account(blueprint_prefix)
        p1 = f"{project_prefix}idp1-v1"
        ptf = f"{project_prefix}idp1-tf-v1"
        p10 = f"{project_prefix}idp10-v1"
        tables["IDP1"].put_item(Item={"Configuration": f"{row}v1", "ProjectArn": p1})
        tables["IDP1-TF"].put_item(
            Item={
                "Configuration": f"{row}v1",
                "ProjectArn": ptf,
                "OrphanedBlueprintArns": {account.blueprint("IDP1-TF-Gone-d4d4")},
            }
        )
        b = account.blueprint
        account.projects[(p1, "LIVE")] = [b("IDP1-Invoice-a1a1"), b("IDP1-Old-b2b2")]
        account.projects[(ptf, "LIVE")] = [b("IDP1-TF-Receipt-c3c3")]
        account.projects[(p10, "LIVE")] = [b("IDP10-W2-e5e5")]
        b("IDP10-Stray-f6f6")
        b("IDP1-TF-Stray-f7f7")
        yield {
            "account": account,
            "tables": tables,
            "row": row,
            "p1": p1,
            "ptf": ptf,
            "project_prefix": project_prefix,
        }


def test_cleanup_deletes_only_this_stacks_orphan(world, monkeypatch):
    """IDP1, IDP1-TF and IDP10 share the account. Cleaning up IDP1 deletes the one
    blueprint IDP1's project associates that its profile no longer uses, and
    leaves IDP1-TF's and IDP10's, associated or not, recorded or not."""
    account = world["account"]
    svc = _service("IDP1", world["p1"], account, monkeypatch)

    result = svc.cleanup_orphaned_blueprints("v1")

    assert result["success"] is True, result
    assert account.deleted == ["IDP1-Old-b2b2"]
    assert sorted(account.names.values()) == [
        "IDP1-Invoice-a1a1",
        "IDP1-TF-Gone-d4d4",
        "IDP1-TF-Receipt-c3c3",
        "IDP1-TF-Stray-f7f7",
        "IDP10-Stray-f6f6",
        "IDP10-W2-e5e5",
    ]


def test_the_longer_stack_name_cleans_up_only_its_own(world, monkeypatch):
    """The other direction: IDP1-TF's cleanup deletes the orphan its own table
    recorded, and nothing of IDP1's."""
    account = world["account"]
    world_manager = ConfigurationManager(table_name=TABLES["IDP1-TF"], region=REGION)
    world_manager.save_configuration(
        CONFIG_TYPE_CONFIG,
        IDPConfig(classes=[{"$id": "Receipt", "type": "object"}]),
        version="v1",
    )
    svc = _service("IDP1-TF", world["ptf"], account, monkeypatch)

    result = svc.cleanup_orphaned_blueprints("v1")

    assert result["success"] is True, result
    assert account.deleted == ["IDP1-TF-Gone-d4d4"]
    row = world["tables"]["IDP1-TF"].get_item(
        Key={"Configuration": f"{world['row']}v1"}
    )["Item"]
    assert "OrphanedBlueprintArns" not in row


def test_a_blueprint_another_stage_associates_is_kept(world, monkeypatch):
    account = world["account"]
    old = next(a for a, n in account.names.items() if n == "IDP1-Old-b2b2")
    account.projects[(world["p1"], "DEVELOPMENT")] = [old]
    svc = _service("IDP1", world["p1"], account, monkeypatch)

    result = svc.cleanup_orphaned_blueprints("v1")

    assert result["success"] is True, result
    assert account.deleted == []


def test_a_sync_records_what_it_could_not_delete_for_the_next_cleanup(
    world, monkeypatch
):
    """A replace-mode sync removes a blueprint from the project before deleting
    it. When the delete fails, the record on the tracking row is the only thing
    left tying the blueprint to this stack."""
    account = world["account"]
    svc = _service("IDP1", world["p1"], account, monkeypatch)
    old = next(a for a, n in account.names.items() if n == "IDP1-Old-b2b2")
    account.projects[(world["p1"], "LIVE")].remove(old)

    svc._record_orphaned_blueprints(f"{world['row']}v1", [old])

    row = world["tables"]["IDP1"].get_item(Key={"Configuration": f"{world['row']}v1"})[
        "Item"
    ]
    assert row["OrphanedBlueprintArns"] == {old}
    assert svc.cleanup_orphaned_blueprints("v1")["deleted_count"] == 1
    assert account.deleted == ["IDP1-Old-b2b2"]


def test_a_row_recording_another_project_records_nothing(world, monkeypatch):
    account = world["account"]
    svc = _service("IDP1", f"{world['project_prefix']}linked", account, monkeypatch)

    svc._record_orphaned_blueprints(f"{world['row']}v1", ["arn:bp/x"])

    row = world["tables"]["IDP1"].get_item(Key={"Configuration": f"{world['row']}v1"})[
        "Item"
    ]
    assert "OrphanedBlueprintArns" not in row


def test_a_sync_delete_leaves_a_blueprint_of_a_longer_stack_name(world, monkeypatch):
    """The sync's own delete reads the project, so it reaches another stack's
    blueprint only when the profile links a project that associates one, and
    `IDP1` alone must not match `IDP10-`."""
    account = world["account"]
    svc = _service("IDP1", world["p1"], account, monkeypatch)
    foreign = account.blueprint("IDP10-Linked-g8g8")

    failed = svc._synchronize_deletes(
        [{"blueprintArn": foreign, "blueprintName": "IDP10-Linked-g8g8"}], []
    )

    assert failed == []
    assert account.deleted == []


# ---------------------------------------------------------------- the service calls


def test_the_bda_association_read_covers_every_stage(monkeypatch):
    """Validated against the real service model by botocore's Stubber."""
    from botocore.stub import Stubber

    from idp_common.blueprints.bda_backend import BDABlueprintCreator

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    creator = BDABlueprintCreator(region=REGION)
    own = f"arn:aws:bedrock:{REGION}:{ACCOUNT}:data-automation-project/own"
    other = f"arn:aws:bedrock:{REGION}:{ACCOUNT}:data-automation-project/other"
    bp = f"arn:aws:bedrock:{REGION}:{ACCOUNT}:blueprint/"
    stub = Stubber(creator.bedrock_client)
    stub.add_response(
        "list_data_automation_projects",
        {
            "projects": [
                {
                    "projectArn": own,
                    "projectStage": "LIVE",
                    "creationTime": "2026-12-24T00:00:00Z",
                },
                {
                    "projectArn": own,
                    "projectStage": "DEVELOPMENT",
                    "creationTime": "2026-12-24T00:00:00Z",
                },
                {
                    "projectArn": other,
                    "projectStage": "LIVE",
                    "creationTime": "2026-12-24T00:00:00Z",
                },
            ]
        },
        {"projectStageFilter": "ALL"},
    )
    for stage, arn, used in (("DEVELOPMENT", own, "dev"), ("LIVE", other, "other")):
        stub.add_response(
            "get_data_automation_project",
            {
                "project": {
                    "projectArn": arn,
                    "projectName": "p",
                    "projectStage": stage,
                    "creationTime": "2026-12-24T00:00:00Z",
                    "lastModifiedTime": "2026-12-24T00:00:00Z",
                    "status": "COMPLETED",
                    "standardOutputConfiguration": {},
                    "customOutputConfiguration": {
                        "blueprints": [{"blueprintArn": f"{bp}{used}"}]
                    },
                }
            },
            {"projectArn": arn, "projectStage": stage},
        )
    with stub:
        found = creator.blueprints_associated_by_projects(except_live_of=own)
    stub.assert_no_pending_responses()
    assert found == {f"{bp}dev", f"{bp}other"}


def test_the_textract_insights_association_read(monkeypatch):
    """Validated against the real service model by botocore's Stubber."""
    from botocore.stub import Stubber

    from idp_common.blueprints.textract_insights import (
        TextractInsightsBlueprintCreator,
    )

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    creator = TextractInsightsBlueprintCreator(region=REGION)
    own = f"arn:aws:textract:{REGION}:{ACCOUNT}:project/own"
    other = f"arn:aws:textract:{REGION}:{ACCOUNT}:project/other"
    used = f"arn:aws:textract:{REGION}:{ACCOUNT}:blueprint/used"
    when = "2026-12-24T00:00:00Z"
    stub = Stubber(creator.client)
    stub.add_response(
        "list_projects",
        {
            "Projects": [
                {"ProjectArn": own, "CreationTime": when},
                {"ProjectArn": other, "CreationTime": when},
            ]
        },
        {"MaxResults": 100},
    )
    stub.add_response(
        "get_project",
        {
            "ProjectArn": other,
            "ProjectName": "p",
            "Status": "ACTIVE",
            "CreationTime": when,
            "LastModifiedTime": when,
            "CustomConfiguration": {"Blueprints": [{"BlueprintArn": used}]},
        },
        {"ProjectArn": other},
    )
    with stub:
        found = creator.blueprints_associated_by_projects(except_live_of=own)
    stub.assert_no_pending_responses()
    assert found == {used}


def test_a_recreated_project_keeps_the_recorded_orphans(world, monkeypatch):
    """When the recorded project is gone and a new one is created for the version,
    the orphans the old project's sync recorded are still this stack's, and the
    tracking row is the only record of them."""
    from botocore.exceptions import ClientError

    account = world["account"]
    svc = _service("IDP1", world["p1"], account, monkeypatch)
    key = f"{world['row']}v1"
    world["tables"]["IDP1"].update_item(
        Key={"Configuration": key},
        UpdateExpression="ADD OrphanedBlueprintArns :a",
        ExpressionAttributeValues={":a": {"arn:bp/left-behind"}},
    )
    new_arn = f"{world['project_prefix']}idp1-v1-new"

    def gone(project_arn):
        raise ClientError(
            {"Error": {"Code": "ResourceNotFoundException", "Message": "gone"}},
            "GetProject",
        )

    monkeypatch.setattr(svc, "_get_project", gone)
    account_creator = svc.blueprint_creator
    account_creator.create_blueprint = lambda **kwargs: {
        "blueprint": {"blueprintArn": "arn:bp/bootstrap"}
    }
    account_creator.create_data_automation_project = lambda **kwargs: {
        "projectArn": new_arn
    }

    assert svc.get_or_create_project_for_version("v1") == new_arn

    row = world["tables"]["IDP1"].get_item(Key={"Configuration": key})["Item"]
    assert row["ProjectArn"] == new_arn
    assert row["OrphanedBlueprintArns"] == {"arn:bp/left-behind"}


def test_the_bda_association_read_pages_skips_a_gone_project_and_raises_otherwise(
    monkeypatch,
):
    """A project deleted between the listing and the read uses no blueprint; any
    other failed read raises, so "cannot tell" never reads as "unused"."""
    from botocore.stub import Stubber

    from idp_common.blueprints.bda_backend import BDABlueprintCreator

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    creator = BDABlueprintCreator(region=REGION)
    base = f"arn:aws:bedrock:{REGION}:{ACCOUNT}:data-automation-project/"
    when = "2026-12-24T00:00:00Z"

    def summary(name):
        return {"projectArn": f"{base}{name}", "creationTime": when}

    stub = Stubber(creator.bedrock_client)
    stub.add_response(
        "list_data_automation_projects",
        {"projects": [summary("gone")], "nextToken": "t1"},
        {"projectStageFilter": "ALL"},
    )
    stub.add_response(
        "list_data_automation_projects",
        {"projects": [summary("denied")]},
        {"projectStageFilter": "ALL", "nextToken": "t1"},
    )
    stub.add_client_error(
        "get_data_automation_project",
        service_error_code="ResourceNotFoundException",
        expected_params={"projectArn": f"{base}gone", "projectStage": "LIVE"},
    )
    stub.add_client_error(
        "get_data_automation_project",
        service_error_code="AccessDeniedException",
        expected_params={"projectArn": f"{base}denied", "projectStage": "LIVE"},
    )
    from botocore.exceptions import ClientError

    with stub, pytest.raises(ClientError, match="AccessDenied"):
        creator.blueprints_associated_by_projects()
    stub.assert_no_pending_responses()


def test_the_textract_insights_association_read_pages_and_raises(monkeypatch):
    from botocore.exceptions import ClientError
    from botocore.stub import Stubber

    from idp_common.blueprints.textract_insights import (
        TextractInsightsBlueprintCreator,
    )

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    creator = TextractInsightsBlueprintCreator(region=REGION)
    base = f"arn:aws:textract:{REGION}:{ACCOUNT}:project/"
    when = "2026-12-24T00:00:00Z"
    stub = Stubber(creator.client)
    stub.add_response(
        "list_projects",
        {
            "Projects": [{"ProjectArn": f"{base}gone", "CreationTime": when}],
            "NextToken": "t1",
        },
        {"MaxResults": 100},
    )
    stub.add_response(
        "list_projects",
        {"Projects": [{"ProjectArn": f"{base}denied", "CreationTime": when}]},
        {"MaxResults": 100, "NextToken": "t1"},
    )
    stub.add_client_error(
        "get_project",
        service_error_code="ResourceNotFoundException",
        expected_params={"ProjectArn": f"{base}gone"},
    )
    stub.add_client_error(
        "get_project",
        service_error_code="AccessDeniedException",
        expected_params={"ProjectArn": f"{base}denied"},
    )
    with stub, pytest.raises(ClientError, match="AccessDenied"):
        creator.blueprints_associated_by_projects()
    stub.assert_no_pending_responses()


def _rows(world) -> List[str]:
    return sorted(
        item["Configuration"] for item in world["tables"]["IDP1"].scan()["Items"]
    )


@pytest.mark.parametrize("version", ["lendnig", "   ", None])
def test_a_profile_that_does_not_exist_deletes_nothing(world, monkeypatch, version):
    """A profile that does not exist read as one with no classes, so every
    blueprint IDP1 owns matched no class and was deleted, with success=True."""
    account = world["account"]
    svc = _service("IDP1", world["p1"], account, monkeypatch)
    rows = _rows(world)

    result = svc.cleanup_orphaned_blueprints(version)

    assert result["success"] is False, result
    assert result["deleted_count"] == 0
    assert "No blueprint was deleted" in result["message"]
    assert account.deleted == []
    assert _rows(world) == rows


def test_a_profile_that_exists_with_no_classes_keeps_nothing(world, monkeypatch):
    """Control for the test above: "keep nothing" from a profile that exists is
    an instruction, and both of IDP1's project blueprints are deleted."""
    ConfigurationManager(table_name=TABLES["IDP1"], region=REGION).save_configuration(
        CONFIG_TYPE_CONFIG, IDPConfig(classes=[]), version="empty"
    )
    account = world["account"]
    svc = _service("IDP1", world["p1"], account, monkeypatch)

    result = svc.cleanup_orphaned_blueprints("empty")

    assert result["success"] is True, result
    assert sorted(account.deleted) == ["IDP1-Invoice-a1a1", "IDP1-Old-b2b2"]


@pytest.mark.parametrize(
    "direction,mode",
    [
        ("bda_to_idp", "replace"),
        ("bda_to_idp", "merge"),
        ("idp_to_bda", "replace"),
        ("bidirectional", "replace"),
    ],
)
def test_a_sync_of_a_profile_that_does_not_exist_writes_nothing(
    world, monkeypatch, direction, mode
):
    """A replace-mode `bda_to_idp` wrote the project's classes into
    `Config#<name>`, creating a profile record for a name nobody had."""
    account = world["account"]
    svc = _service("IDP1", world["p1"], account, monkeypatch)
    rows = _rows(world)
    projects = {key: list(arns) for key, arns in account.projects.items()}

    with pytest.raises(Exception, match="'lendnig' does not exist"):
        svc.create_blueprints_from_custom_configuration(
            version="lendnig", sync_direction=direction, sync_mode=mode
        )
    # No name at all reads the bare `Config` key, and is refused the same way.
    with pytest.raises(Exception, match="none was named"):
        svc.create_blueprints_from_custom_configuration(
            version=None, sync_direction=direction, sync_mode=mode
        )

    assert _rows(world) == rows
    assert account.projects == projects
    assert account.deleted == []
