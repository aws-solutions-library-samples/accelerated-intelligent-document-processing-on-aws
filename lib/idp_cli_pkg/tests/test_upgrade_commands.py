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
from idp_sdk._core.host_value_drift import (
    Affected,
    Extension,
    HostValuePlan,
    ReapplyResult,
)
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
    instance.upgrade.host_values.return_value = HostValuePlan(host="S")
    instance.upgrade.stale_extensions.return_value = []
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
    client.upgrade.host_values.return_value = HostValuePlan(host="S")
    client.upgrade.reapply_extensions.return_value = []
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


# --- host values ---------------------------------------------------------------------


def _ext(feature="sample"):
    return Extension(
        feature_id=feature,
        stack_name=f"S-feature-{feature}",
        stack_id=f"S-feature-{feature}",
        region="us-west-2",
        host_values=["UserPoolClientId"],
        source="ssm",
        status="UPDATE_COMPLETE",
    )


def _host_plan(problem=None):
    plan = HostValuePlan(host="S", before={"UserPoolClientId": "old"})
    plan.affected = [Affected(_ext(), ["UserPoolClientId"], problem)]
    return plan


def test_check_with_a_template_refuses_an_extension_that_cannot_be_reapplied(client):
    client.upgrade.check.return_value = _plan()
    client.upgrade.host_values.return_value = _host_plan(problem="its stack is gone")
    args = ["upgrade", "check", "--stack-name", "S", "--template-url", "https://x/t"]
    refused = CliRunner().invoke(cli, args)
    assert refused.exit_code == 1, refused.output
    assert "its stack is gone" in refused.output
    assert "--allow-stale-extensions" in refused.output
    allowed = CliRunner().invoke(cli, [*args, "--allow-stale-extensions"])
    assert allowed.exit_code == 0, allowed.output
    assert "sample (S-feature-sample) keeps its current value of UserPoolClientId" in (
        allowed.output.replace("\n", " ").replace("  ", " ")
    )


def test_check_without_a_template_reports_an_extension_already_stale(client):
    client.upgrade.check.return_value = _plan()
    client.upgrade.stale_extensions.return_value = [(_ext(), ["UserPoolClientId"], [])]
    result = CliRunner().invoke(cli, ["upgrade", "check", "--stack-name", "S"])
    assert result.exit_code == 1
    assert "holds an old value of UserPoolClientId" in result.output
    assert "reapply-extensions" in result.output
    client.upgrade.host_values.assert_not_called()


def test_deploy_refuses_when_an_affected_extension_cannot_be_reapplied():
    patcher, client = _deploy_client(_plan())
    client.upgrade.host_values.return_value = _host_plan(problem="no permission")
    try:
        result = _deploy("--wait")
    finally:
        patcher.stop()
    assert result.exit_code == 1, result.output
    assert "no permission" in result.output
    assert "nothing was changed" in result.output
    client.stack.deploy.assert_not_called()


def test_deploy_with_the_override_updates_and_names_what_stays_stale():
    patcher, client = _deploy_client(_plan())
    client.upgrade.host_values.return_value = _host_plan(problem="no permission")
    try:
        result = _deploy("--wait", "--allow-stale-extensions")
    finally:
        patcher.stop()
    assert result.exit_code == 0, result.output
    client.stack.deploy.assert_called_once()
    flat = " ".join(result.output.split())
    assert "--allow-stale-extensions: the update goes ahead" in flat
    assert (
        "Still stale: sample (S-feature-sample) keeps its current value of UserPoolClientId"
        in flat
    )


def test_deploy_reapplies_after_the_update_and_reports_each_result():
    patcher, client = _deploy_client(_plan())
    plan = _host_plan()
    client.upgrade.host_values.return_value = plan
    client.upgrade.reapply_extensions.return_value = [
        ReapplyResult(
            "sample",
            "S-feature-sample",
            "updated",
            "UPDATE_COMPLETE",
            ["UserPoolClientId"],
        )
    ]
    try:
        result = _deploy("--wait")
    finally:
        patcher.stop()
    assert result.exit_code == 0, result.output
    client.upgrade.reapply_extensions.assert_called_once_with(stack_name="S", plan=plan)
    assert "sample (S-feature-sample) (UserPoolClientId): updated" in result.output


def test_a_failed_reapply_makes_the_deploy_exit_one():
    patcher, client = _deploy_client(_plan())
    client.upgrade.host_values.return_value = _host_plan()
    client.upgrade.reapply_extensions.return_value = [
        ReapplyResult("sample", "S-feature-sample", "failed", "AccessDenied")
    ]
    try:
        result = _deploy("--wait")
    finally:
        patcher.stop()
    assert result.exit_code == 1, result.output
    assert "still hold the old values" in result.output
    flat = " ".join(result.output.split())
    # The Region the deploy ran in is named, so the retry reads the same stack.
    assert (
        "idp-cli upgrade reapply-extensions --stack-name S --region us-west-2 "
        "--extension sample" in flat
    )


def test_deploy_without_wait_cannot_reapply_so_it_refuses():
    patcher, client = _deploy_client(_plan())
    client.upgrade.host_values.return_value = _host_plan()
    try:
        result = _deploy()
    finally:
        patcher.stop()
    assert result.exit_code == 1, result.output
    assert "pass --wait" in " ".join(result.output.split())
    client.stack.deploy.assert_not_called()


def test_a_host_value_preflight_that_cannot_run_lets_the_update_go_ahead():
    patcher, client = _deploy_client(_plan())
    client.upgrade.host_values.side_effect = RuntimeError(
        "AccessDenied on CreateChangeSet"
    )
    try:
        result = _deploy("--wait")
    finally:
        patcher.stop()
    assert result.exit_code == 0, result.output
    assert "host-value pre-flight could not run" in result.output
    client.stack.deploy.assert_called_once()


def test_reapply_extensions_command(client):
    client.upgrade.reapply_extensions.return_value = [
        ReapplyResult("sample", "S-feature-sample", "unchanged")
    ]
    result = CliRunner().invoke(
        cli, ["upgrade", "reapply-extensions", "--stack-name", "S"]
    )
    assert result.exit_code == 0, result.output
    client.upgrade.reapply_extensions.assert_called_once_with(
        stack_name="S",
        extension_ids=None,
        host_value_source=None,
        stale=True,
        switch_to_ssm=True,
    )
    client.upgrade.reapply_extensions.reset_mock()
    # --keep-exports leaves the extensions still on HostValueSource=exports (#2883).
    result = CliRunner().invoke(
        cli, ["upgrade", "reapply-extensions", "--stack-name", "S", "--keep-exports"]
    )
    assert result.exit_code == 0, result.output
    client.upgrade.reapply_extensions.assert_called_once_with(
        stack_name="S",
        extension_ids=None,
        host_value_source=None,
        stale=True,
        switch_to_ssm=False,
    )
    client.upgrade.reapply_extensions.reset_mock()
    result = CliRunner().invoke(
        cli,
        [
            "upgrade",
            "reapply-extensions",
            "--stack-name",
            "S",
            "--extension",
            "sample",
            "--host-value-source",
            "ssm",
        ],
    )
    assert result.exit_code == 0, result.output
    client.upgrade.reapply_extensions.assert_called_once_with(
        stack_name="S",
        extension_ids=["sample"],
        host_value_source="ssm",
        stale=False,
        switch_to_ssm=True,
    )
    refused = CliRunner().invoke(
        cli,
        [
            "upgrade",
            "reapply-extensions",
            "--stack-name",
            "S",
            "--host-value-source",
            "ssm",
        ],
    )
    assert refused.exit_code == 1


def test_an_extension_left_stale_by_the_override_is_a_warning_and_exit_zero():
    patcher, client = _deploy_client(_plan())
    client.upgrade.host_values.return_value = _host_plan(problem="its stack is gone")
    client.upgrade.reapply_extensions.return_value = [
        ReapplyResult(
            "sample",
            "S-feature-sample",
            "skipped",
            "left stale by --allow-stale-extensions: its stack is gone",
        )
    ]
    try:
        result = _deploy("--wait", "--allow-stale-extensions")
    finally:
        patcher.stop()
    assert result.exit_code == 0, result.output
    assert "⚠ sample (S-feature-sample): skipped" in result.output
    assert "still hold the old values" not in result.output


def test_an_unknown_staleness_names_the_command_to_be_sure(client):
    client.upgrade.check.return_value = _plan()
    client.upgrade.stale_extensions.return_value = [(_ext(), [], ["UserPoolClientId"])]
    result = CliRunner().invoke(cli, ["upgrade", "check", "--stack-name", "S"])
    flat = " ".join(result.output.split())
    assert result.exit_code == 0
    assert "last update rolled back" in flat
    assert "reapply-extensions --stack-name S --extension sample" in flat


def test_a_refusal_cloudformation_would_make_stops_the_deploy_even_with_the_override():
    patcher, client = _deploy_client(_plan())
    plan = HostValuePlan(host="S", before={"UserPoolId": "p"})
    plan.hard_refusals = [
        "S-feature-old imports S-UserPoolId, which this update changes"
    ]
    client.upgrade.host_values.return_value = plan
    try:
        result = _deploy("--wait", "--allow-stale-extensions")
    finally:
        patcher.stop()
    assert result.exit_code == 1, result.output
    assert "imports S-UserPoolId" in result.output
    client.stack.deploy.assert_not_called()


def test_a_reapply_that_cannot_run_names_the_command_and_exits_one():
    patcher, client = _deploy_client(_plan())
    client.upgrade.host_values.return_value = _host_plan()
    client.upgrade.reapply_extensions.side_effect = RuntimeError("scan denied")
    try:
        result = _deploy("--wait")
    finally:
        patcher.stop()
    flat = " ".join(result.output.split())
    assert result.exit_code == 1, result.output
    assert "The re-apply could not run (scan denied)" in flat
    assert "reapply-extensions --stack-name S --region us-west-2" in flat


def test_a_stale_check_that_cannot_run_is_a_warning(client):
    client.upgrade.check.return_value = _plan()
    client.upgrade.stale_extensions.side_effect = RuntimeError("history denied")
    result = CliRunner().invoke(cli, ["upgrade", "check", "--stack-name", "S"])
    assert result.exit_code == 0, result.output
    assert "could not be checked (history denied)" in " ".join(result.output.split())


def test_reapply_extensions_exits_one_when_a_reapply_fails(client):
    client.upgrade.reapply_extensions.return_value = [
        ReapplyResult("sample", "S-feature-sample", "failed", "AccessDenied")
    ]
    result = CliRunner().invoke(
        cli, ["upgrade", "reapply-extensions", "--stack-name", "S"]
    )
    assert result.exit_code == 1, result.output
    assert "still hold the old values" in result.output
