# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""UpdateConfigurationFunction under the custom-resource contract.

``UpdateDefaultConfig`` and ``UpdateSchemaConfig`` are created again whenever an
upgrade gives them a new logical id. That Create arrives while the stack is
``UPDATE_IN_PROGRESS``, and it must behave like an Update: run the legacy-format
migration, and leave the configuration version the user activated alone. Only a
Create of a new stack activates ``default`` or ``custom``. No Delete touches the
configuration.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from test_model_mappings import index

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit


@pytest.fixture
def deploy(monkeypatch):
    manager = MagicMock()
    migrate = MagicMock(return_value=False)
    monkeypatch.setattr(index, "get_current_region", lambda: "us-east-1")
    monkeypatch.setattr(index, "ConfigurationManager", MagicMock(return_value=manager))
    monkeypatch.setattr(index, "detect_and_migrate_legacy_format", migrate)

    def run(status, request_type, properties, physical_id=None):
        harness = testing.Harness(monkeypatch, status)
        event = testing.event(
            request_type,
            {"ServiceToken": "t", **properties},
            physical_id=physical_id,
            logical_id="UpdateDefaultConfig",
        )
        return harness.invoke(index.handler, event)

    return run, manager, migrate


DEFAULT = {"Default": {"notes": "the stack's preset"}}


def test_a_create_during_an_upgrade_runs_the_update_path(deploy):
    run, manager, migrate = deploy
    response = run("UPDATE_IN_PROGRESS", "Create", DEFAULT)
    assert response.status == cr.SUCCESS, response.reason
    migrate.assert_called_once_with()
    manager.activate_version.assert_not_called()
    assert response.data["Message"] == "Successfully updated configurations"
    assert response.physical_id == (
        f"{testing.STACK_ID}/UpdateDefaultConfig/configuration"
    )


def test_a_create_of_a_new_stack_activates_the_default(deploy):
    run, manager, migrate = deploy
    response = run("CREATE_IN_PROGRESS", "Create", DEFAULT)
    assert response.status == cr.SUCCESS, response.reason
    migrate.assert_not_called()
    manager.activate_version.assert_called_once_with("default")
    assert response.data["Message"] == "Successfully created configurations"


def test_an_unreadable_status_is_a_new_stack_create(deploy):
    """The contract's fallback: no status means no upgrade was detected."""
    run, manager, _migrate = deploy
    run(None, "Create", DEFAULT)
    manager.activate_version.assert_called_once_with("default")


def test_a_create_never_resets_an_active_version(deploy):
    """Review: with the status unreadable the Create takes the Create path, and it
    must still leave the version a user activated alone."""
    run, manager, _migrate = deploy
    manager.list_config_versions.return_value = [
        {"versionName": "default", "isActive": False},
        {"versionName": "my-profile", "isActive": True},
    ]
    response = run(None, "Create", DEFAULT)
    assert response.status == cr.SUCCESS, response.reason
    manager.activate_version.assert_not_called()


def test_a_create_whose_read_of_the_active_version_fails_activates_nothing(deploy):
    run, manager, _migrate = deploy
    manager.list_config_versions.side_effect = RuntimeError("throttled")
    response = run(None, "Create", DEFAULT)
    assert response.status == cr.SUCCESS, response.reason
    manager.activate_version.assert_not_called()
    manager.list_config_versions.assert_any_call(raise_errors=True)


def test_the_schema_resource_is_created_the_same_way(deploy):
    run, manager, migrate = deploy
    response = run("UPDATE_IN_PROGRESS", "Create", {"Schema": {"type": "object"}})
    assert response.status == cr.SUCCESS, response.reason
    migrate.assert_called_once_with()
    manager.save_configuration.assert_any_call("Schema", {"type": "object"})


def test_a_failure_answers_failed_with_the_reason(deploy, monkeypatch):
    run, _manager, _migrate = deploy
    monkeypatch.setattr(index, "_is_rollback_to_older_format", lambda: False)
    monkeypatch.setattr(
        index, "resolve_content", MagicMock(side_effect=RuntimeError("bad content"))
    )
    response = run("CREATE_IN_PROGRESS", "Create", {"Schema": "s3://b/k"})
    assert response.status == cr.FAILED
    assert "bad content" in response.reason


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_a_delete_preserves_the_configuration_in_every_row(
    deploy, row, adopted, monkeypatch
):
    status, stack_id, _kind = row
    _run, manager, migrate = deploy
    harness = testing.Harness(monkeypatch, status)
    response = harness.invoke(
        index.handler,
        testing.event(
            "Delete",
            DEFAULT,
            physical_id=cr.physical_id_with(
                "x/UpdateDefaultConfig/configuration", adopted=adopted
            ),
            stack_id=stack_id,
        ),
    )
    assert response.status == cr.SUCCESS
    assert manager.mock_calls == []
    migrate.assert_not_called()
    assert harness.status_reads == 0
