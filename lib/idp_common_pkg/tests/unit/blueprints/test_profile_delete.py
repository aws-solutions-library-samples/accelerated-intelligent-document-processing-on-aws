# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Deleting a profile deletes the Blueprint mode project it owns, and its blueprints.

``idp_common.blueprints.profile_delete.delete_profile`` is what the web UI's
``deleteConfigVersion`` and the SDK's ``config.delete`` (``idp-cli config-delete``)
both run. These tests drive it against the real ``ConfigurationManager`` on moto's
DynamoDB; only the blueprint service is a fake, because moto implements neither
Bedrock Data Automation nor Textract Insights.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import boto3
import pytest
from moto import mock_aws

from idp_common.blueprints import profile_delete
from idp_common.config.configuration_manager import ConfigurationManager
from idp_common.config.constants import CONFIG_TYPE_CONFIG
from idp_common.config.models import IDPConfig

pytestmark = pytest.mark.unit

TABLE = "profile-delete-config"
BUCKET = "profile-delete-config-bucket"
REGION = "us-east-1"
PREFIX = "b71bf-stack"
ACCOUNT = "123456789012"
ARN_A = f"arn:aws:bedrock:{REGION}:{ACCOUNT}:data-automation-project/aaaa1111"
ARN_B = f"arn:aws:bedrock:{REGION}:{ACCOUNT}:data-automation-project/bbbb2222"
ARN_TI = f"arn:aws:textract:{REGION}:{ACCOUNT}:project/cccc3333"


def _bp(name: str) -> str:
    return f"arn:aws:bedrock:{REGION}:{ACCOUNT}:blueprint/{name}"


class FakeCreator:
    """The blueprint backend: projects, their blueprints, and deletes."""

    def __init__(self, world: "World"):
        self.world = world

    def list_blueprints(self, projectArn: str, projectStage: str = "LIVE"):
        if projectArn in self.world.unreadable:
            raise RuntimeError("AccessDenied")
        return {
            "blueprints": [
                {"blueprintArn": arn, "blueprintVersion": "2"}
                for arn in self.world.projects.get(projectArn, [])
            ]
        }

    def list_all_blueprints_with_prefix(self, prefix: str, strict: bool = False):
        return [
            {"blueprintArn": arn, "blueprintName": name}
            for arn, name in self.world.names.items()
            if name.startswith(prefix)
        ]

    def blueprints_associated_by_projects(self, except_live_of=None):
        found: set = set()
        for arn, blueprints in self.world.projects.items():
            if arn == except_live_of:
                continue
            if arn in self.world.unreadable:
                raise RuntimeError("AccessDenied")
            found.update(blueprints)
        return found

    def delete_blueprint(self, blueprint_arn: str, blueprint_version: Any = None):
        self.world.deleted_blueprints.append((blueprint_arn, blueprint_version))
        return blueprint_arn not in self.world.undeletable


class FakeService:
    def __init__(self, world: "World", arn: str):
        self.world = world
        self.blueprint_creator = FakeCreator(world)
        self.blueprint_name_prefix = world.prefix

    def delete_project(self, project_arn: str) -> bool:
        if self.world.project_delete_fails:
            return False
        self.world.deleted_projects.append(project_arn)
        return True


class World:
    def __init__(self):
        self.prefix = PREFIX
        self.projects: Dict[str, List[str]] = {}
        self.names: Dict[str, str] = {}
        self.unreadable: set = set()
        self.undeletable: set = set()
        self.project_delete_fails = False
        self.deleted_projects: List[str] = []
        self.deleted_blueprints: List[tuple] = []

    def factory(self, arn: str) -> FakeService:
        return FakeService(self, arn)


@pytest.fixture
def stack(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", TABLE)
    monkeypatch.setenv("CONFIGURATION_BUCKET", BUCKET)
    with mock_aws():
        table = boto3.resource("dynamodb", region_name=REGION).create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        boto3.client("s3", region_name=REGION).create_bucket(Bucket=BUCKET)
        manager = ConfigurationManager()
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="shipped"), version="default"
        )
        for profile in ("a", "b"):
            manager.save_configuration(
                CONFIG_TYPE_CONFIG, IDPConfig(notes=profile), version=profile
            )
        # Profile a's project was created by this deployment for a.
        table.put_item(Item={"Configuration": "BdaProject#a", "ProjectArn": ARN_A})
        manager.set_bda_project_arn("a", ARN_A)
        world = World()
        world.projects[ARN_A] = [_bp("own-1"), _bp("own-2")]
        world.names = {
            _bp("own-1"): f"{PREFIX}-Invoice-1a2b3c4d",
            _bp("own-2"): f"{PREFIX}-W2-5e6f7a8b",
        }
        yield manager, table, world


def _delete(manager, world, version, **kwargs):
    return profile_delete.delete_profile(
        manager, version, service_factory=world.factory, **kwargs
    )


def _exists(manager, version: str) -> bool:
    return manager.get_configuration(CONFIG_TYPE_CONFIG, version) is not None


def test_the_owned_project_and_its_blueprints_are_deleted(stack):
    manager, _, world = stack

    result = _delete(manager, world, "a")

    assert not _exists(manager, "a")
    assert world.deleted_projects == [ARN_A]
    assert result.project_deleted is True
    assert sorted(result.blueprints_deleted) == [_bp("own-1"), _bp("own-2")]
    # Every version goes, so the latest version is handed to the delete.
    assert sorted(world.deleted_blueprints) == [
        (_bp("own-1"), "2"),
        (_bp("own-2"), "2"),
    ]
    assert result.message.startswith(f" Linked BDA project deleted: {ARN_A}")
    assert "Deleted 2 of its blueprints." in result.message


class TestAMappedProfileIsRefused:
    """A profile a prefix or attribute mapping names is not deleted, by any caller.

    The refusal lives in the shared delete so that the web UI and
    `idp-cli config-delete` cannot disagree; nothing is read from or deleted in
    the blueprint service first.
    """

    def test_a_prefix_mapping_refuses(self, stack):
        from idp_common.config.prefix_mappings import PrefixMappingStore

        manager, table, world = stack
        PrefixMappingStore(table).put("acme/", "a", enabled=False)

        with pytest.raises(profile_delete.ProfileDeleteRefused) as refused:
            _delete(manager, world, "a")

        assert refused.value.error_type == "ValidationError"
        assert refused.value.message == (
            "Cannot delete profile 'a': it is assigned by 1 configuration "
            "mapping(s) (acme/). Delete or repoint them first on the Prefix "
            "Mappings page, which lists both kinds."
        )
        assert _exists(manager, "a")
        assert world.deleted_projects == []
        assert world.deleted_blueprints == []

    def test_an_attribute_mapping_refuses_naming_only_the_key(self, stack):
        from idp_common.config.attribute_mappings import AttributeMappingStore

        manager, table, world = stack
        AttributeMappingStore(table).put("document_type", "bordereau", "a")

        with pytest.raises(profile_delete.ProfileDeleteRefused) as refused:
            _delete(manager, world, "a")

        assert "attribute 'document_type'" in refused.value.message
        assert "bordereau" not in refused.value.message
        assert _exists(manager, "a")
        assert world.deleted_projects == []

    def test_a_mapping_to_another_profile_does_not_refuse(self, stack):
        from idp_common.config.prefix_mappings import PrefixMappingStore

        manager, table, world = stack
        PrefixMappingStore(table).put("acme/", "b")

        result = _delete(manager, world, "a")

        assert not _exists(manager, "a")
        assert result.project_deleted is True

    def test_unreadable_mappings_refuse(self, stack):
        manager, _, world = stack

        class _Unreadable:
            def list(self):
                raise RuntimeError("throttled")

        with pytest.raises(profile_delete.ProfileDeleteRefused) as refused:
            _delete(manager, world, "a", prefix_mapping_store=_Unreadable())

        assert refused.value.error_type == "Error"
        assert "Could not confirm" in refused.value.message
        assert _exists(manager, "a")
        assert world.deleted_projects == []


def test_a_blueprint_another_project_uses_is_kept(stack):
    manager, table, world = stack
    world.projects[ARN_B] = [_bp("own-2")]
    manager.set_bda_project_arn("b", ARN_B)

    result = _delete(manager, world, "a")

    assert result.blueprints_deleted == [_bp("own-1")]
    assert result.blueprints_kept == [_bp("own-2")]
    assert [arn for arn, _ in world.deleted_blueprints] == [_bp("own-1")]


def test_a_blueprint_a_tracked_project_uses_is_kept(stack):
    """A project this deployment recorded, though no profile links it now."""
    manager, table, world = stack
    world.projects[ARN_TI] = [_bp("own-1")]
    table.put_item(
        Item={"Configuration": "TextractInsightsProject#c", "ProjectArn": ARN_TI}
    )

    result = _delete(manager, world, "a")

    assert result.blueprints_deleted == [_bp("own-2")]
    assert result.blueprints_kept == [_bp("own-1")]


def test_a_blueprint_this_stack_did_not_name_is_kept(stack):
    manager, _, world = stack
    world.names[_bp("own-2")] = "someone-elses-blueprint"

    result = _delete(manager, world, "a")

    assert result.blueprints_deleted == [_bp("own-1")]
    assert result.blueprints_kept == [_bp("own-2")]


def test_without_a_stack_prefix_no_blueprint_is_deleted(stack):
    """An empty prefix would match every blueprint in the account."""
    manager, _, world = stack
    world.prefix = ""

    result = _delete(manager, world, "a")

    assert result.project_deleted is True
    assert result.blueprints_deleted == []
    assert world.deleted_blueprints == []
    assert "stack name is not known" in result.message
    assert "did not create them" not in result.message


def test_unreadable_blueprint_use_keeps_every_blueprint(stack):
    manager, _, world = stack
    world.projects[ARN_B] = []
    world.unreadable.add(ARN_B)
    manager.set_bda_project_arn("b", ARN_B)

    result = _delete(manager, world, "a")

    assert result.project_deleted is True
    assert world.deleted_blueprints == []
    assert sorted(result.blueprints_kept) == [_bp("own-1"), _bp("own-2")]
    assert "left in place" in result.message


def test_a_failed_blueprint_delete_is_a_warning(stack):
    manager, _, world = stack
    world.undeletable.add(_bp("own-2"))

    result = _delete(manager, world, "a")

    assert result.blueprints_deleted == [_bp("own-1")]
    assert _bp("own-2") in result.blueprints_kept
    assert f"Warning: failed to delete 1 of its blueprints: {_bp('own-2')}" in (
        result.message
    )


def test_a_failed_project_delete_deletes_no_blueprint(stack):
    manager, _, world = stack
    world.project_delete_fails = True

    result = _delete(manager, world, "a")

    assert result.project_deleted is False
    assert result.message == f" Warning: Failed to delete linked BDA project: {ARN_A}"
    assert world.deleted_blueprints == []


def test_a_refused_profile_delete_keeps_the_project(stack):
    """The active profile cannot be deleted, and its project must still work."""
    manager, _, world = stack
    manager.activate_version("a")

    with pytest.raises(ValueError, match="active"):
        _delete(manager, world, "a")

    assert _exists(manager, "a")
    assert world.deleted_projects == []
    assert world.deleted_blueprints == []


def test_a_project_the_profile_does_not_own_is_left_in_place(stack):
    manager, _, world = stack
    manager.set_bda_project_arn("b", ARN_A)

    result = _delete(manager, world, "b")

    assert not _exists(manager, "b")
    assert result.project_deleted is False
    assert "left in place" in result.message
    assert world.deleted_projects == []


def test_a_profile_without_a_project_reports_nothing(stack):
    manager, _, world = stack

    result = _delete(manager, world, "b")

    assert result.message == ""
    assert result.project_arn is None
    assert world.deleted_projects == []


def test_the_project_can_be_left_alone_on_request(stack):
    manager, _, world = stack

    result = _delete(manager, world, "a", delete_linked_project=False)

    assert not _exists(manager, "a")
    assert result.message == ""
    assert world.deleted_projects == []


def test_the_default_service_is_built_for_the_project(stack, monkeypatch):
    """Without a factory, a BlueprintService for the project's ARN and Region."""
    manager, _, _ = stack
    built: List[tuple] = []

    class _Service:
        blueprint_name_prefix = PREFIX

        def __init__(self, dataAutomationProjectArn=None, region=None, stack_name=None):
            built.append((dataAutomationProjectArn, region, stack_name))
            self.blueprint_creator = FakeCreator(World())

        def delete_project(self, arn: Optional[str]) -> bool:
            return True

    from idp_common.blueprints import service

    monkeypatch.setattr(service, "BlueprintService", _Service)

    result = profile_delete.delete_profile(
        manager, "a", region="eu-west-1", stack_name=PREFIX
    )

    assert result.project_deleted is True
    # The stack name is handed to the service, not read from the environment.
    assert (ARN_A, "eu-west-1", PREFIX) in built


def test_a_failed_listing_of_this_stacks_blueprints_keeps_them(stack, monkeypatch):
    """ "Could not list" is not "none of them are ours", and is reported as such."""
    manager, _, world = stack

    def unreadable(self, prefix, strict=False):
        raise RuntimeError("AccessDenied")

    monkeypatch.setattr(FakeCreator, "list_all_blueprints_with_prefix", unreadable)

    result = _delete(manager, world, "a")

    assert result.project_deleted is True
    assert world.deleted_blueprints == []
    assert sorted(result.blueprints_kept) == [_bp("own-1"), _bp("own-2")]
    assert "could not list this stack's blueprints" in result.message


def test_the_bda_listing_sends_a_request_bedrock_accepts(monkeypatch):
    """ListBlueprints has `blueprintStageFilter`, not `blueprintStage`.

    botocore refused the misnamed parameter before sending anything, and the
    listing swallowed the refusal, so it answered no blueprints on every call and
    a deleted project's BDA blueprints were never recognised as this stack's.
    The Stubber validates the request against the real service model.
    """
    from botocore.stub import Stubber

    from idp_common.blueprints.bda_backend import BDABlueprintCreator

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    creator = BDABlueprintCreator(region=REGION)
    stub = Stubber(creator.bedrock_client)
    stub.add_response(
        "list_blueprints",
        {
            "blueprints": [
                {
                    "blueprintArn": _bp("own-1"),
                    "blueprintName": f"{PREFIX}-Invoice-1a2b3c4d",
                    "creationTime": "2026-12-24T00:00:00Z",
                    "lastModifiedTime": "2026-12-24T00:00:00Z",
                },
                {
                    "blueprintArn": _bp("other"),
                    "blueprintName": "someone-else",
                    "creationTime": "2026-12-24T00:00:00Z",
                    "lastModifiedTime": "2026-12-24T00:00:00Z",
                },
            ]
        },
        {"blueprintStageFilter": "LIVE"},
    )
    with stub:
        found = creator.list_all_blueprints_with_prefix(f"{PREFIX}-", strict=True)
    assert [bp["blueprintArn"] for bp in found] == [_bp("own-1")]


class TestOrphanCleanupKeepsBlueprintsInUse:
    """`cleanup_orphaned_blueprints` reads the BDA listing #3030 corrected, which
    found no blueprint before; a blueprint another project uses is not an orphan."""

    def _service(self, manager, monkeypatch, world):
        from idp_common.blueprints import service as service_module

        svc = service_module.BlueprintService.__new__(service_module.BlueprintService)
        svc.dataAutomationProjectArn = ARN_A
        svc.region = REGION
        svc.backend = "bedrock-data-automation"
        svc.blueprint_name_prefix = PREFIX
        svc.config_manager = manager
        svc.blueprint_creator = FakeCreator(world)
        deleted: List[str] = []
        svc.blueprint_creator.update_project_with_custom_configurations = (
            lambda *a, **k: None
        )
        svc.blueprint_creator.delete_blueprint = lambda arn, version=None: (
            deleted.append(arn) or True
        )
        monkeypatch.setattr(
            profile_delete,
            "_service_for",
            lambda arn, region, stack_name=None: FakeService(world, arn),
        )
        return svc, deleted

    def test_a_blueprint_another_profiles_project_uses_is_kept(
        self, stack, monkeypatch
    ):
        manager, _, world = stack
        # Profile b links project B, which associates own-2; profile a's classes
        # account for neither blueprint, so both read as orphans by name alone.
        world.projects[ARN_B] = [_bp("own-2")]
        manager.set_bda_project_arn("b", ARN_B)
        svc, deleted = self._service(manager, monkeypatch, world)

        result = svc.cleanup_orphaned_blueprints(version="a")

        assert result["success"] is True, result
        assert deleted == [_bp("own-1")]

    def test_unreadable_use_deletes_nothing(self, stack, monkeypatch):
        manager, _, world = stack
        world.projects[ARN_B] = [_bp("own-2")]
        world.unreadable.add(ARN_B)
        manager.set_bda_project_arn("b", ARN_B)
        svc, deleted = self._service(manager, monkeypatch, world)

        result = svc.cleanup_orphaned_blueprints(version="a")

        assert result["success"] is False
        assert deleted == []


def _not_found():
    from botocore.exceptions import ClientError

    return ClientError(
        {"Error": {"Code": "ResourceNotFoundException", "Message": "gone"}},
        "GetDataAutomationProject",
    )


def test_a_tracked_project_that_no_longer_exists_uses_no_blueprint(stack, monkeypatch):
    """A tracking row can outlive its project; it must not block every later delete."""
    manager, table, world = stack
    table.put_item(Item={"Configuration": "BdaProject#gone", "ProjectArn": ARN_B})
    real = FakeCreator.list_blueprints

    def listing(self, projectArn, projectStage="LIVE"):
        if projectArn == ARN_B:
            raise _not_found()
        return real(self, projectArn, projectStage)

    monkeypatch.setattr(FakeCreator, "list_blueprints", listing)

    result = _delete(manager, world, "a")

    assert sorted(result.blueprints_deleted) == [_bp("own-1"), _bp("own-2")]


class TestOrphanCleanupListing:
    def _svc(self, manager, world):
        from idp_common.blueprints import service as service_module

        svc = service_module.BlueprintService.__new__(service_module.BlueprintService)
        svc.dataAutomationProjectArn = ARN_A
        svc.blueprint_name_prefix = PREFIX
        svc.config_manager = manager
        svc.blueprint_creator = FakeCreator(world)
        return svc

    def test_it_lists_with_the_stacks_name_and_a_dash(self, stack, monkeypatch):
        manager, _, world = stack
        seen: List[tuple] = []
        monkeypatch.setattr(
            FakeCreator,
            "list_all_blueprints_with_prefix",
            lambda self, prefix, strict=False: seen.append((prefix, strict)) or [],
        )
        result = self._svc(manager, world).cleanup_orphaned_blueprints(version="a")
        assert result["success"] is True
        assert seen == [(f"{PREFIX}-", True)]

    def test_a_failed_listing_is_a_failure_not_no_orphans(self, stack, monkeypatch):
        manager, _, world = stack

        def unreadable(self, prefix, strict=False):
            raise RuntimeError("AccessDenied")

        monkeypatch.setattr(FakeCreator, "list_all_blueprints_with_prefix", unreadable)
        result = self._svc(manager, world).cleanup_orphaned_blueprints(version="a")
        assert result["success"] is False
        assert result["deleted_count"] == 0
