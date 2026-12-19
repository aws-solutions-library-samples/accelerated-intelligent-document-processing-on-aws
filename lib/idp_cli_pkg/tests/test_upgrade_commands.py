# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""``idp-cli upgrade`` and the pre-flight ``idp-cli deploy`` runs on an existing stack.

The checks themselves are ``idp_sdk._core.upgrade``'s and are tested there; what is
tested here is the CLI's contract: what it prints, its exit codes, and that a refused
pre-flight submits nothing.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from idp_cli import cli as cli_module
from idp_cli.cli import cli
from idp_sdk._core.upgrade import FunctionState, UpgradePlan

pytestmark = pytest.mark.unit


def _plan(refusals=(), to_shim=()):
    plan = UpgradePlan(stack_name="S", status="UPDATE_COMPLETE")
    plan.deployed_version = (0, 6, 18)
    plan.target_version = (0, 7, 0)
    plan.refusals = list(refusals)
    plan.to_shim = list(to_shim)
    return plan


def _function(name="S-F-1", handler="idp_upgrade_shim.h_index_dhandler"):
    return FunctionState("F", name, "Zip", handler, "python3.12", [])


@pytest.fixture
def client():
    instance = MagicMock()
    with patch("idp_sdk.IDPClient", return_value=instance):
        yield instance


def test_check_prints_the_plan_and_exits_zero_when_nothing_refuses(client):
    client.upgrade.check.return_value = _plan(
        to_shim=[_function(handler="index.handler")]
    )
    result = CliRunner().invoke(
        cli,
        ["upgrade", "check", "--stack-name", "S", "--template-url", "https://x/t.yaml"],
    )
    assert result.exit_code == 0, result.output
    assert "release 0.6.18" in result.output and "0.7.0" in result.output
    assert "S-F-1" in result.output
    assert "Nothing refuses this update" in result.output
    client.upgrade.check.assert_called_once_with(
        stack_name="S", template_path=None, template_url="https://x/t.yaml"
    )


def test_check_exits_one_and_names_each_refusal(client):
    client.upgrade.check.return_value = _plan(
        refusals=["S-exp is imported by S-feature-x"]
    )
    result = CliRunner().invoke(cli, ["upgrade", "check", "--stack-name", "S"])
    assert result.exit_code == 1
    assert "S-exp is imported by S-feature-x" in result.output


def test_restore_shims_restores_and_reports(client):
    client.upgrade.shimmed_functions.return_value = [_function()]
    client.upgrade.restore_shims.return_value = [
        {
            "name": "S-F-1",
            "identity": "F",
            "handler": "index.handler",
            "status": "Successful",
        }
    ]
    result = CliRunner().invoke(
        cli, ["upgrade", "restore-shims", "--stack-name", "S", "--yes"]
    )
    assert result.exit_code == 0, result.output
    assert "Restored 1 functions" in result.output
    client.upgrade.restore_shims.assert_called_once_with(stack_name="S")


def test_restore_shims_with_nothing_to_restore_changes_nothing(client):
    client.upgrade.shimmed_functions.return_value = []
    result = CliRunner().invoke(
        cli, ["upgrade", "restore-shims", "--stack-name", "S", "--yes"]
    )
    assert result.exit_code == 0
    assert "No function of the stack carries the upgrade shim" in result.output
    client.upgrade.restore_shims.assert_not_called()


def test_restore_shims_asks_first(client):
    client.upgrade.shimmed_functions.return_value = [_function()]
    result = CliRunner().invoke(
        cli, ["upgrade", "restore-shims", "--stack-name", "S"], input="n\n"
    )
    assert result.exit_code == 1
    client.upgrade.restore_shims.assert_not_called()


def test_a_failed_restore_exits_one(client):
    client.upgrade.shimmed_functions.return_value = [_function()]
    client.upgrade.restore_shims.return_value = [
        {
            "name": "S-F-1",
            "identity": "F",
            "handler": "index.handler",
            "status": "Failed",
        }
    ]
    result = CliRunner().invoke(
        cli, ["upgrade", "restore-shims", "--stack-name", "S", "--yes"]
    )
    assert result.exit_code == 1


# --- the pre-flight in deploy --------------------------------------------------------


def _deploy_client(plan=None, check_error=None):
    patcher = patch.object(cli_module, "IDPClient")
    client = patcher.start().return_value
    client.stack.check_in_progress.return_value = None
    client.stack.exists.return_value = True
    client.stack.deploy.return_value = SimpleNamespace(
        success=True,
        status="UPDATE_COMPLETE",
        operation="UPDATE",
        outputs={},
        error=None,
    )
    if check_error:
        client.upgrade.check.side_effect = check_error
    else:
        client.upgrade.check.return_value = plan
    client.upgrade.shimmed_functions.return_value = []
    return patcher, client


def _deploy(*extra):
    return CliRunner().invoke(
        cli,
        [
            "deploy",
            "--stack-name",
            "S",
            "--template-url",
            "https://x/t.yaml",
            "--region",
            "us-west-2",
            *extra,
        ],
    )


def test_a_refused_preflight_submits_nothing():
    patcher, client = _deploy_client(
        _plan(refusals=["the stack is in UPDATE_ROLLBACK_FAILED"])
    )
    try:
        result = _deploy()
    finally:
        patcher.stop()
    assert result.exit_code == 1
    assert "UPDATE_ROLLBACK_FAILED" in result.output
    assert "nothing was changed" in result.output
    client.stack.deploy.assert_not_called()


def test_an_accepted_preflight_deploys_and_checks_for_the_shim_afterwards():
    patcher, client = _deploy_client(
        _plan(to_shim=[_function(handler="index.handler")])
    )
    try:
        result = _deploy("--wait")
    finally:
        patcher.stop()
    assert result.exit_code == 0, result.output
    client.stack.deploy.assert_called_once()
    client.upgrade.shimmed_functions.assert_called_once_with(stack_name="S")
    assert "No function of the stack carries the upgrade shim" in result.output


def test_a_preflight_that_cannot_run_is_a_warning_and_the_update_goes_ahead():
    patcher, client = _deploy_client(
        check_error=RuntimeError("AccessDenied on ListFunctions")
    )
    try:
        result = _deploy()
    finally:
        patcher.stop()
    assert result.exit_code == 0, result.output
    assert "could not run" in result.output
    client.stack.deploy.assert_called_once()
