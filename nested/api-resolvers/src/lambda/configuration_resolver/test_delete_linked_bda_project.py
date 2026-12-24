# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
Deleting a profile deletes its linked BDA project only when the profile owns it.

The delete itself is ``idp_common.blueprints.profile_delete.delete_profile``, which
the SDK's ``config.delete`` runs too; the cases of its own are in
``lib/idp_common_pkg/tests/unit/blueprints/test_profile_delete.py``.

A profile's ``BdaProjectArn`` can name any project in the account and Region, so
the project is deleted with the profile only when this deployment created it for
that profile (its ``BdaProject#<profile>`` row names the ARN) and no other profile
links it. Otherwise the profile is deleted and the project is left in place. A
delete that fails is reported as a warning, never as deleted.

The handler runs against the real ``ConfigurationManager`` and the real
``BlueprintService.delete_project`` on moto's DynamoDB; only the BDA client is
stubbed, because moto does not implement Bedrock Data Automation.
"""

import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from idp_common.blueprints import service as bda_blueprint_service
from idp_common.config.configuration_manager import ConfigurationManager
from idp_common.config.constants import CONFIG_TYPE_CONFIG
from idp_common.config.models import IDPConfig

os.environ.setdefault("CONFIGURATION_TABLE_NAME", "test-config-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

pytestmark = pytest.mark.unit

TABLE = "delete-linked-bda-config"
BUCKET = "delete-linked-bda-config-bucket"
ARN_A = "arn:aws:bedrock:us-east-1:123456789012:data-automation-project/aaaa1111"
ARN_ELSEWHERE = (
    "arn:aws:bedrock:us-east-1:123456789012:data-automation-project/bbbb2222"
)
BLUEPRINT_A = "arn:aws:bedrock:us-east-1:123456789012:blueprint/own-1"
STACK = "delete-linked-stack"


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "config_resolver_delete_linked_bda_index",
        Path(__file__).with_name("index.py"),
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["config_resolver_delete_linked_bda_index"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()


def _delete(version):
    return index.handler(
        {
            "info": {"fieldName": "deleteConfigVersion"},
            "arguments": {"versionName": version},
            "identity": {
                "claims": {"cognito:groups": ["Admin"], "email": "a@example.com"}
            },
        },
        None,
    )


@pytest.fixture
def bda_client(monkeypatch):
    """The BDA client every BlueprintService built during the test uses."""
    client = MagicMock()

    class _Creator:
        backend = "bedrock-data-automation"

        def __init__(self, *args, **kwargs):
            self.bedrock_client = client

        def delete_project(self, project_arn):
            client.delete_data_automation_project(projectArn=project_arn)

        def list_blueprints(self, projectArn, projectStage="LIVE"):
            return client.list_blueprints(projectArn, projectStage)

        def list_all_blueprints_with_prefix(self, prefix, strict=False):
            return [
                bp
                for bp in client.list_all_blueprints_with_prefix.return_value
                if bp["blueprintName"].startswith(prefix)
            ]

        def delete_blueprint(self, blueprint_arn, blueprint_version=None):
            client.delete_blueprint(blueprint_arn, blueprint_version)
            return True

    monkeypatch.setattr(bda_blueprint_service, "BDABlueprintCreator", _Creator)
    # Profile a's project associates one blueprint this stack created.
    client.list_blueprints.side_effect = lambda arn, stage: (
        {"blueprints": [{"blueprintArn": BLUEPRINT_A, "blueprintVersion": "3"}]}
        if arn == ARN_A
        else {"blueprints": []}
    )
    client.list_all_blueprints_with_prefix.return_value = [
        {"blueprintArn": BLUEPRINT_A, "blueprintName": f"{STACK}-Invoice-1a2b3c4d"}
    ]
    monkeypatch.setenv("STACK_NAME", STACK)
    return client


@pytest.fixture
def stack(monkeypatch, bda_client):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", TABLE)
    monkeypatch.setenv("CONFIGURATION_BUCKET", BUCKET)
    monkeypatch.delenv("HITL_TABLE_NAME", raising=False)
    with mock_aws():
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
        monkeypatch.setattr(
            index, "_get_user_allowed_config_versions", lambda email, sub="": None
        )
        monkeypatch.setattr(index, "_REVIEW_STORE", None)
        manager = ConfigurationManager()
        manager.save_configuration(
            CONFIG_TYPE_CONFIG, IDPConfig(notes="shipped"), version="default"
        )
        for profile in ("a", "b"):
            manager.save_configuration(
                CONFIG_TYPE_CONFIG, IDPConfig(notes=profile), version=profile
            )
        # Profile a's project was created by this deployment for a, as
        # get_or_create_project_for_version records it.
        table.put_item(Item={"Configuration": "BdaProject#a", "ProjectArn": ARN_A})
        manager.set_bda_project_arn("a", ARN_A)
        yield manager, table


def _exists(manager, version):
    return manager.get_configuration(CONFIG_TYPE_CONFIG, version) is not None


def _tracking_row(table, version):
    return table.get_item(Key={"Configuration": f"BdaProject#{version}"}).get("Item")


def test_deleting_a_profile_that_links_another_profiles_project_keeps_it(
    stack, bda_client
):
    manager, table = stack
    manager.set_bda_project_arn("b", ARN_A)

    result = _delete("b")

    assert result["success"] is True, result
    assert "left in place" in result["message"]
    assert "deleted:" not in result["message"]
    bda_client.delete_data_automation_project.assert_not_called()
    assert not _exists(manager, "b")
    assert manager.get_bda_project_arn("a") == ARN_A
    assert _tracking_row(table, "a")["ProjectArn"] == ARN_A


def test_a_project_another_profile_still_links_is_kept_with_its_owner(
    stack, bda_client
):
    manager, table = stack
    manager.set_bda_project_arn("b", ARN_A)

    result = _delete("a")

    assert result["success"] is True, result
    assert "left in place" in result["message"]
    bda_client.delete_data_automation_project.assert_not_called()
    assert manager.get_bda_project_arn("b") == ARN_A


def test_a_project_no_deployment_row_records_is_kept(stack, bda_client):
    manager, _ = stack
    manager.set_bda_project_arn("b", ARN_ELSEWHERE)

    result = _delete("b")

    assert result["success"] is True, result
    assert "left in place" in result["message"]
    bda_client.delete_data_automation_project.assert_not_called()


def test_the_owners_project_is_deleted_with_it(stack, bda_client):
    manager, table = stack

    result = _delete("a")

    assert result["success"] is True, result
    assert f"Linked BDA project deleted: {ARN_A}" in result["message"]
    bda_client.delete_data_automation_project.assert_called_once_with(projectArn=ARN_A)
    assert not _exists(manager, "a")
    assert _tracking_row(table, "a") is None


def test_the_owners_project_blueprints_are_deleted_after_it(stack, bda_client):
    """#3030: the blueprints this stack created for the project go with it."""
    result = _delete("a")

    assert result["success"] is True, result
    assert "Deleted 1 of its blueprints." in result["message"]
    bda_client.delete_blueprint.assert_called_once_with(BLUEPRINT_A, "3")


def test_a_refused_delete_of_the_active_profile_keeps_its_project(stack, bda_client):
    """The project used to be deleted before the profile delete was refused."""
    manager, table = stack
    manager.activate_version("a")

    result = _delete("a")

    assert result["success"] is False, result
    assert _exists(manager, "a")
    bda_client.delete_data_automation_project.assert_not_called()
    bda_client.delete_blueprint.assert_not_called()
    assert _tracking_row(table, "a")["ProjectArn"] == ARN_A


def test_a_failed_project_delete_is_a_warning_not_a_deletion(stack, bda_client):
    manager, table = stack
    bda_client.delete_data_automation_project.side_effect = RuntimeError("denied")

    result = _delete("a")

    assert result["success"] is True, result
    assert "Warning: Failed to delete linked BDA project" in result["message"]
    assert "deleted:" not in result["message"]
    bda_client.delete_data_automation_project.assert_called_once()
    assert _tracking_row(table, "a")["ProjectArn"] == ARN_A


def test_an_unreadable_ownership_answer_keeps_the_project(
    stack, bda_client, monkeypatch
):
    manager, _ = stack

    def unreadable(self, version, arn):
        raise RuntimeError("scan failed")

    monkeypatch.setattr(ConfigurationManager, "bda_project_owned_by", unreadable)

    result = _delete("a")

    assert result["success"] is True, result
    assert "left in place" in result["message"]
    bda_client.delete_data_automation_project.assert_not_called()


class TestBdaProjectOwnedBy:
    def test_owned_when_the_row_names_it_and_no_other_profile_links_it(self, stack):
        manager, _ = stack
        assert manager.bda_project_owned_by("a", ARN_A) is True

    def test_not_owned_by_a_profile_without_the_row(self, stack):
        manager, _ = stack
        manager.set_bda_project_arn("b", ARN_A)
        assert manager.bda_project_owned_by("b", ARN_A) is False

    def test_not_owned_while_another_profile_links_it(self, stack):
        manager, _ = stack
        manager.set_bda_project_arn("b", ARN_A)
        assert manager.bda_project_owned_by("a", ARN_A) is False

    def test_not_owned_when_the_row_names_another_project(self, stack):
        manager, _ = stack
        assert manager.bda_project_owned_by("a", ARN_ELSEWHERE) is False

    def test_an_empty_arn_is_never_owned(self, stack):
        manager, _ = stack
        assert manager.bda_project_owned_by("a", "") is False
