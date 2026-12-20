# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every deployment leaves the active-profile pointer written (#2611).

The hook-only refusals read the active profile on every request with GetItem
only, and refuse while the pointer is absent rather than scan the table. A stack
deployed before the pointer existed gets one here, from the profile marked
IsActive. ``ensure_active_pointer`` itself is tested in
``lib/idp_common_pkg/tests/unit/config/test_hook_only.py``; this pins that the
deployment calls it on every path that saves configuration, under the
custom-resource contract: a Create of a new stack, a Create during an update of
the stack (how an upgrade that renames the resource reaches the handler) and an
Update, and that a failing backfill never fails the deployment. A Delete saves
nothing and backfills nothing.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from test_model_mappings import index

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

DEFAULT = {"Default": {"notes": "the stack's preset"}}
PHYSICAL_ID = f"{testing.STACK_ID}/UpdateDefaultConfig/configuration"


@pytest.fixture
def deploy(monkeypatch):
    manager = MagicMock()
    monkeypatch.setattr(index, "get_current_region", lambda: "us-east-1")
    monkeypatch.setattr(index, "ConfigurationManager", MagicMock(return_value=manager))
    monkeypatch.setattr(
        index, "detect_and_migrate_legacy_format", MagicMock(return_value=False)
    )

    def run(status, request_type, physical_id=None):
        harness = testing.Harness(monkeypatch, status)
        event = testing.event(
            request_type,
            {"ServiceToken": "t", **DEFAULT},
            physical_id=physical_id,
            logical_id="UpdateDefaultConfig",
        )
        return harness.invoke(index.handler, event)

    return run, manager


@pytest.mark.parametrize(
    ("status", "request_type", "physical_id"),
    [
        ("CREATE_IN_PROGRESS", "Create", None),
        ("UPDATE_IN_PROGRESS", "Create", None),
        ("UPDATE_IN_PROGRESS", "Update", PHYSICAL_ID),
    ],
    ids=["create-new-stack", "create-during-update", "update"],
)
def test_every_saving_path_backfills_the_pointer(
    deploy, status, request_type, physical_id
):
    run, manager = deploy
    response = run(status, request_type, physical_id)
    assert response.status == cr.SUCCESS, response.reason
    manager.ensure_active_pointer.assert_called_once_with()


def test_a_failing_backfill_does_not_fail_the_deployment(deploy):
    run, manager = deploy
    manager.ensure_active_pointer.side_effect = RuntimeError("throttled")
    response = run("UPDATE_IN_PROGRESS", "Create")
    assert response.status == cr.SUCCESS, response.reason
    manager.ensure_active_pointer.assert_called_once_with()


def test_the_backfill_runs_after_the_new_stack_activates_its_version(deploy):
    """The pointer is backfilled from the profile marked IsActive, so on a new
    stack it must run after ``activate_version`` has marked one."""
    run, manager = deploy
    run("CREATE_IN_PROGRESS", "Create")
    names = [c[0] for c in manager.mock_calls]
    assert "activate_version" in names
    assert names.index("activate_version") < names.index("ensure_active_pointer")
