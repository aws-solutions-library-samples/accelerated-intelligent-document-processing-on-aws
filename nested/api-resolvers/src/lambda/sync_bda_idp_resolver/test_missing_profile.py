# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""`syncBdaIdp` refuses a profile that does not exist, before it reads or writes.

Every direction reads the named profile's classes, and `get_configuration` answers
`None` for a profile that does not exist. The blueprint service reduced that to an
empty class list, so `cleanup_orphaned` treated every blueprint the stack owns as an
orphan and deleted it, and the sync directions created a blueprint project and a
tracking row for a name no profile has. The SDK refused the cleanup case already; an
Admin calling this resolver was not refused at all. (An Author was, by
`profile_write_refusal`, which makes a profile that does not exist Admin-only.)

What is measured is what the handler did, not only what it answered: no blueprint
service built, no project read, no tracking row written.
"""

import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

FUNCTION_ARN = "arn:aws:lambda:us-east-1:123456789012:function:sync"
PROJECT = "arn:aws:bedrock:us-east-1:123456789012:data-automation-project/p1"
DIRECTIONS = ["bda_to_idp", "idp_to_bda", "bidirectional", "cleanup_orphaned"]


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "sync_bda_idp_resolver_index_missing", Path(__file__).with_name("index.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["sync_bda_idp_resolver_index_missing"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()


def _event(direction, version="lendnig", arn=None, groups=("Admin",)):
    arguments = {"versionName": version, "direction": direction, "saveArn": True}
    if arn is not None:
        arguments["bdaProjectArn"] = arn
    return {
        "info": {"fieldName": "syncBlueprints"},
        "arguments": arguments,
        "identity": {
            "claims": {"cognito:groups": list(groups), "email": "a@example.com"}
        },
    }


@pytest.fixture
def context():
    return MagicMock(invoked_function_arn=FUNCTION_ARN, aws_request_id="req-1")


@pytest.fixture
def world(monkeypatch):
    """A manager double holding exactly the profiles in ``profiles``.

    ``get_configuration`` answers ``None`` for any other name, which is what the
    real one does for a missing record.
    """
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", "IDP-ConfigurationTable")
    profiles = {"lending": MagicMock(classes=[]), "default": MagicMock(classes=[])}

    manager = MagicMock()

    def _get_configuration(*_args, version=None, **_kwargs):
        return profiles.get(version) if version else None

    manager.get_configuration.side_effect = _get_configuration
    manager.get_bda_project_arn.return_value = PROJECT
    manager.profile_write_refusal.return_value = None
    manager.profiles_for_bda_project.return_value = []
    monkeypatch.setattr(index, "ConfigurationManager", lambda *a, **k: manager)

    backend_reads = []

    def _backend(*args, **_kwargs):
        backend_reads.append(args)
        return index.BACKEND_BDA

    monkeypatch.setattr(index, "configured_backend_for_version", _backend)

    service = MagicMock()
    service.orphaned_blueprint_arns = []
    service.create_blueprints_from_custom_configuration.return_value = []
    service.cleanup_orphaned_blueprints.return_value = {
        "success": True,
        "message": "No orphaned blueprints found",
    }
    built = []

    def _build(*args, **kwargs):
        built.append(kwargs)
        return service

    monkeypatch.setattr(index, "BlueprintService", _build)
    monkeypatch.setattr(
        index, "_get_user_allowed_config_versions", lambda email, sub="": None
    )
    return manager, built, backend_reads, service


def _assert_nothing_touched(manager, built, backend_reads):
    assert built == []
    assert backend_reads == []
    manager.get_bda_project_arn.assert_not_called()
    manager.set_bda_project_arn.assert_not_called()
    manager.set_bda_sync_status.assert_not_called()
    manager.profiles_for_bda_project.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize("direction", DIRECTIONS)
@pytest.mark.parametrize("arn", [None, PROJECT, "CREATE_NEW"])
def test_an_admin_is_refused_a_profile_that_does_not_exist(
    world, context, direction, arn
):
    manager, built, backend_reads, _service = world

    result = index.handler(_event(direction, arn=arn), context)

    assert result["success"] is False
    assert result["error"]["type"] == "NOT_FOUND"
    assert "'lendnig' does not exist" in result["error"]["message"]
    assert result["direction"] == direction
    _assert_nothing_touched(manager, built, backend_reads)


@pytest.mark.unit
@pytest.mark.parametrize("direction", DIRECTIONS)
def test_a_profile_named_as_null_is_refused(world, context, direction):
    """`versionName: null` reached `get_configuration(version=None)`, which reads
    the bare `Config` key: a record that describes no profile."""
    manager, built, backend_reads, _service = world

    result = index.handler(_event(direction, version=None), context)

    assert result["success"] is False
    assert result["error"]["type"] == "NOT_FOUND"
    assert "none was named" in result["error"]["message"]
    _assert_nothing_touched(manager, built, backend_reads)


@pytest.mark.unit
def test_the_resolver_and_the_sdk_give_the_same_refusal(world, context):
    """One message, from `missing_profile_refusal`; the SDK adds a CLI hint."""
    manager, _built, _reads, _service = world
    from idp_common.blueprints.service import missing_profile_refusal

    result = index.handler(_event("cleanup_orphaned"), context)

    expected = missing_profile_refusal(manager, "lendnig", "cleanup_orphaned")
    assert expected and result["error"]["message"] == expected
    assert "No blueprint was deleted" in expected


@pytest.mark.unit
@pytest.mark.parametrize("direction", DIRECTIONS)
def test_a_profile_that_exists_with_no_classes_is_not_refused(
    world, context, direction
):
    """Control: an empty class list from a profile that exists is an instruction
    to keep nothing, and the operation runs."""
    _manager, built, _reads, service = world

    result = index.handler(_event(direction, version="lending"), context)

    assert result.get("error", {}).get("type") != "NOT_FOUND"
    assert built == [{"dataAutomationProjectArn": PROJECT}]
    if direction == "cleanup_orphaned":
        service.cleanup_orphaned_blueprints.assert_called_once_with(version="lending")
    else:
        service.create_blueprints_from_custom_configuration.assert_called_once()


@pytest.mark.unit
def test_a_profile_whose_existence_cannot_be_read_is_not_operated_on(world, context):
    manager, built, backend_reads, _service = world
    manager.get_configuration.side_effect = RuntimeError("table unavailable")

    result = index.handler(_event("cleanup_orphaned"), context)

    assert result["success"] is False
    assert result["error"]["type"] == "SYNC_ERROR"
    _assert_nothing_touched(manager, built, backend_reads)
