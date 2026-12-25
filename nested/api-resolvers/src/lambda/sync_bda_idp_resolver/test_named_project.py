# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""syncBdaIdp with a named ``bdaProjectArn``: a sync writes the project's
blueprints, so for a caller who is not an Admin every other profile that uses the
project must be one they could write themselves.
"""

import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

OWN_ACCOUNT = "123456789012"
PROJECT = f"arn:aws:bedrock:us-east-1:{OWN_ACCOUNT}:data-automation-project/p1"
FUNCTION_ARN = f"arn:aws:lambda:us-east-1:{OWN_ACCOUNT}:function:IDP-SyncBdaIdp"


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "sync_bda_idp_resolver_index_named_project",
        Path(__file__).with_name("index.py"),
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["sync_bda_idp_resolver_index_named_project"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()

#: The profiles the double treats as Admin-only, as `profile_write_refusal` does.
ADMIN_ONLY = {"default"}


def _event(groups, direction="idp_to_bda", version="mine", arn=PROJECT):
    return {
        "info": {"fieldName": "syncBlueprints"},
        "arguments": {
            "versionName": version,
            "direction": direction,
            "syncMode": "replace",
            "bdaProjectArn": arn,
            "saveArn": True,
        },
        "identity": {
            "claims": {"cognito:groups": list(groups), "email": "a@example.com"}
        },
    }


@pytest.fixture
def context():
    return MagicMock(invoked_function_arn=FUNCTION_ARN, aws_request_id="req-1")


@pytest.fixture
def world(monkeypatch):
    """A manager double whose project users the test sets, and a service double."""
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", "IDP-ConfigurationTable")
    manager = MagicMock()
    manager.profile_write_refusal.side_effect = lambda profile, *a: (
        "Admin only" if profile in ADMIN_ONLY else None
    )
    manager.profiles_for_bda_project.return_value = []
    manager.get_bda_project_arn.return_value = None
    monkeypatch.setattr(index, "ConfigurationManager", lambda *a, **k: manager)
    monkeypatch.setattr(
        index, "configured_backend_for_version", lambda *a, **k: index.BACKEND_BDA
    )
    service = MagicMock()
    service.orphaned_blueprint_arns = []
    service.create_blueprints_from_custom_configuration.return_value = []
    service.sync_bda_to_idp.return_value = {"success": True, "processedClasses": []}
    built = []

    def build(*args, **kwargs):
        built.append(kwargs)
        return service

    monkeypatch.setattr(index, "BlueprintService", build)
    scope = {"allowed": None}
    monkeypatch.setattr(
        index,
        "_get_user_allowed_config_versions",
        lambda email, sub="": scope["allowed"],
    )
    return manager, built, scope


def _refused(result):
    return (
        result["success"] is False
        and result["error"]["type"] == "Unauthorized"
        and result["error"]["message"] == index.SHARED_PROJECT_REFUSAL
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "direction", ["bda_to_idp", "idp_to_bda", "bidirectional", "cleanup_orphaned"]
)
def test_an_author_cannot_name_a_project_an_admin_only_profile_uses(
    world, context, direction
):
    manager, built, _ = world
    manager.profiles_for_bda_project.return_value = ["default", "mine"]

    result = index.handler(_event(["Author"], direction=direction), context)

    assert _refused(result)
    assert built == []
    manager.set_bda_project_arn.assert_not_called()
    # The refusal names no other profile.
    assert "default" not in result["error"]["message"]


@pytest.mark.unit
def test_an_author_cannot_name_a_project_a_profile_outside_their_scope_uses(
    world, context
):
    manager, built, scope = world
    scope["allowed"] = ["mine"]
    manager.profiles_for_bda_project.return_value = ["theirs"]

    result = index.handler(_event(["Author"]), context)

    assert _refused(result)
    assert built == []


@pytest.mark.unit
def test_an_unreadable_record_refuses(world, context):
    manager, built, _ = world
    manager.profiles_for_bda_project.side_effect = RuntimeError("throttled")

    result = index.handler(_event(["Author"]), context)

    assert _refused(result)
    assert built == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "users",
    [[], ["mine"], ["mine", "other-writable"]],
    ids=["unused", "this-profile-only", "another-writable-profile"],
)
def test_an_author_may_name_a_project_only_profiles_they_write_use(
    world, context, users
):
    manager, built, _ = world
    manager.profiles_for_bda_project.return_value = users

    result = index.handler(_event(["Author"]), context)

    assert not _refused(result)
    assert built == [{"dataAutomationProjectArn": PROJECT}]


@pytest.mark.unit
def test_an_admin_is_not_asked(world, context):
    manager, built, _ = world
    manager.profiles_for_bda_project.return_value = ["default"]

    result = index.handler(_event(["Admin"]), context)

    assert not _refused(result)
    manager.profiles_for_bda_project.assert_not_called()
    assert built == [{"dataAutomationProjectArn": PROJECT}]


@pytest.mark.unit
def test_without_a_configuration_table_an_author_is_refused(
    world, context, monkeypatch
):
    """Without a table no caller gets as far as the named project: whether the
    profile exists cannot be read, and that is refused first, for an Admin too."""
    manager, built, _ = world
    monkeypatch.delenv("CONFIGURATION_TABLE_NAME")

    for groups in (["Author"], ["Admin"]):
        result = index.handler(_event(groups), context)

        assert result["success"] is False
        assert result["error"]["type"] == "CONFIGURATION_ERROR"
        assert "cannot be checked" in result["error"]["message"]
    assert built == []
    manager.set_bda_project_arn.assert_not_called()
    # The named-project check itself still fails closed without a manager.
    assert (
        index._named_project_refusal(None, PROJECT, "mine", None)
        == index.SHARED_PROJECT_REFUSAL
    )
