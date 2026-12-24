# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""`idp-cli terraform migrate-from-genai-idp-terraform <phase>`: the CLI's half.

Each phase is a thin call into
`client.terraform.migrate_from_genai_idp_terraform`; the logic is tested in the
SDK suite (`lib/idp_sdk/tests/unit/test_terraform_migrate.py`). These tests pin
what the CLI decides: the command names, the default module pointer, that
nothing is applied without --apply, the exit status, and that --json writes only
the payload to stdout.
"""

import json
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

import idp_cli.cli as cli_module
import idp_cli.terraform as tf_cli
from idp_sdk.models import (
    TerraformMigrationPlanResult,
    TerraformMigrationResource,
    TerraformMigrationStepResult,
)

pytestmark = pytest.mark.unit

GROUP = ["terraform", "migrate-from-genai-idp-terraform"]
COMMON = ["--stack-name", "newidp", "--region", "us-west-2"]


@pytest.fixture
def runner():
    return CliRunner()


@pytest.fixture
def migration():
    op = MagicMock()
    client = MagicMock()
    client.terraform.migrate_from_genai_idp_terraform = op
    with patch.object(tf_cli, "_client", return_value=client) as factory:
        op.factory = factory
        yield op


def step(phase, ok=True, applied=False, changes=("x",), findings=()):
    return TerraformMigrationStepResult(
        phase=phase,
        ok=ok,
        applied=applied,
        changes=list(changes),
        findings=list(findings),
    )


def test_the_group_and_its_phases_exist(runner):
    result = runner.invoke(cli_module.cli, [*GROUP, "--help"])
    assert result.exit_code == 0
    for phase in (
        "plan",
        "check-retention",
        "freeze",
        "fix-config",
        "adopt-user-pool",
        "apply",
        "detach",
        "check-destroy",
        "remove-mcp",
    ):
        assert phase in result.output


def test_plan_uses_the_regions_latest_module(runner, migration, tmp_path):
    state = tmp_path / "terraform.tfstate"
    state.write_text("{}")
    migration.plan.return_value = TerraformMigrationPlanResult(
        terraform_dir="d",
        resources=[
            TerraformMigrationResource(
                old_address="aws_s3_bucket.input_bucket",
                old_type="aws_s3_bucket",
                kind="input_bucket",
                verdict="adopt",
                evidence="measured",
                note="",
                new_address="module.idp.aws_s3_bucket.input_bucket",
                import_id="b",
            )
        ],
        detach_commands=["terraform state rm 'aws_s3_bucket.input_bucket'"],
    )
    result = runner.invoke(
        cli_module.cli,
        [
            *GROUP,
            "plan",
            *COMMON,
            "--old-state",
            str(state),
            "--admin-email",
            "Admin@example.com",
            "--parameters",
            "LogRetentionDays=90",
        ],
    )
    assert result.exit_code == 0, result.output
    args, kwargs = migration.plan.call_args
    assert args == (str(state), "Admin@example.com", {"LogRetentionDays": "90"})
    assert kwargs["module_url"] is None
    assert kwargs["pointer_url"] == (
        "https://s3.us-west-2.amazonaws.com/aws-ml-blog-us-west-2/"
        "artifacts/genai-idp/terraform/idp-terraform-latest.json"
    )
    migration.factory.assert_called_once_with("newidp", "us-west-2")


@pytest.mark.parametrize(
    "phase,method,extra",
    [
        ("freeze", "freeze", []),
        ("fix-config", "fix_config", []),
        ("adopt-user-pool", "adopt_user_pool", []),
        ("apply", "apply", []),
    ],
)
def test_nothing_is_applied_without_apply(runner, migration, phase, method, extra):
    getattr(migration, method).return_value = step(phase)
    result = runner.invoke(cli_module.cli, [*GROUP, phase, *COMMON, *extra])
    assert result.exit_code == 0, result.output
    assert getattr(migration, method).call_args.kwargs["apply"] is False
    assert "Dry run: pass --apply" in result.output

    result = runner.invoke(cli_module.cli, [*GROUP, phase, *COMMON, *extra, "--apply"])
    assert getattr(migration, method).call_args.kwargs["apply"] is True


def test_fix_config_passes_restore_after_apply(runner, migration, tmp_path):
    backup = tmp_path / "backup.json"
    backup.write_text("{}")
    migration.fix_config.return_value = step("fix-config")
    args = [*GROUP, "fix-config", *COMMON, "--restore", str(backup)]
    result = runner.invoke(cli_module.cli, args)
    assert result.exit_code == 0, result.output
    assert migration.fix_config.call_args.kwargs["restore_after_apply"] is False
    runner.invoke(cli_module.cli, [*args, "--restore-after-apply"])
    assert migration.fix_config.call_args.kwargs["restore_after_apply"] is True


def test_detach_passes_the_old_directory(runner, migration, tmp_path):
    migration.detach.return_value = step("detach")
    result = runner.invoke(
        cli_module.cli,
        [*GROUP, "detach", *COMMON, "--old-terraform-dir", str(tmp_path)],
    )
    assert result.exit_code == 0, result.output
    args, kwargs = migration.detach.call_args
    assert args[0] == str(tmp_path) and kwargs == {"apply": False}


def test_remove_mcp_passes_the_old_directory_and_apply(runner, migration, tmp_path):
    migration.remove_mcp.return_value = step("remove-mcp", applied=True)
    result = runner.invoke(
        cli_module.cli,
        [
            *GROUP,
            "remove-mcp",
            *COMMON,
            "--old-terraform-dir",
            str(tmp_path),
            "--apply",
        ],
    )
    assert result.exit_code == 0, result.output
    args, kwargs = migration.remove_mcp.call_args
    assert args == (str(tmp_path), "terraform") and kwargs == {"apply": True}


def test_a_finding_exits_non_zero_and_is_printed(runner, migration):
    migration.freeze.return_value = step(
        "freeze", ok=False, findings=["2 document(s) are still being processed"]
    )
    result = runner.invoke(cli_module.cli, [*GROUP, "freeze", *COMMON, "--apply"])
    assert result.exit_code == 1
    assert "2 document(s) are still being processed" in result.output


def test_json_writes_only_the_payload_to_stdout(migration):
    migration.check_retention.return_value = step("check-retention", changes=())
    result = CliRunner().invoke(
        cli_module.cli, [*GROUP, "check-retention", *COMMON, "--json"]
    )
    assert result.exit_code == 0
    # Click 8.2+ keeps stdout and stderr apart: the payload alone parses.
    assert json.loads(result.stdout)["phase"] == "check-retention"


def test_accept_expiry_is_passed_through(runner, migration):
    migration.apply.return_value = step("apply")
    runner.invoke(
        cli_module.cli,
        [
            *GROUP,
            "apply",
            *COMMON,
            "--accept-expiry",
            "logging_bucket",
            "--accept-expiry",
            "working_bucket",
        ],
    )
    assert migration.apply.call_args.kwargs["accept_expiry"] == (
        "logging_bucket",
        "working_bucket",
    )


def test_check_destroy_reads_the_plan_file(runner, migration, tmp_path):
    plan = tmp_path / "destroy.json"
    plan.write_text("{}")
    migration.check_destroy.return_value = step("check-destroy", changes=())
    result = runner.invoke(
        cli_module.cli, [*GROUP, "check-destroy", *COMMON, "--destroy-plan", str(plan)]
    )
    assert result.exit_code == 0, result.output
    assert migration.check_destroy.call_args.args[0] == str(plan)


def test_apply_passes_accepted_changes_and_ignored_documents(runner, migration):
    migration.apply.return_value = step("apply")
    result = runner.invoke(
        cli_module.cli,
        [
            *GROUP,
            "apply",
            *COMMON,
            "--accept-change",
            "module.idp.aws_dynamodb_table.agent_table:ttl-changed",
            "--ignore-document",
            "stuck.pdf",
        ],
    )
    assert result.exit_code == 0, result.output
    kwargs = migration.apply.call_args.kwargs
    assert kwargs["accept_changes"] == (
        "module.idp.aws_dynamodb_table.agent_table:ttl-changed",
    )
    assert kwargs["ignore_documents"] == ("stuck.pdf",)


def test_freeze_passes_ignored_documents(runner, migration):
    migration.freeze.return_value = step("freeze")
    runner.invoke(
        cli_module.cli,
        [
            *GROUP,
            "freeze",
            *COMMON,
            "--ignore-document",
            "a.pdf",
            "--ignore-document",
            "b.pdf",
        ],
    )
    assert migration.freeze.call_args.kwargs["ignore_documents"] == ("a.pdf", "b.pdf")


def test_apply_prints_the_changes_to_review(runner, migration):
    result_model = step("apply")
    result_model.details["review"] = [
        "module.idp.aws_dynamodb_table.tracking_table: changes billing_mode"
    ]
    migration.apply.return_value = result_model
    result = runner.invoke(cli_module.cli, [*GROUP, "apply", *COMMON])
    assert "In-place changes to review:" in result.output
    assert "tracking_table: changes billing_mode" in result.output


def test_check_retention_shows_noncurrent_and_unevaluable_rows(
    runner, migration, monkeypatch
):
    monkeypatch.setattr(tf_cli.err_console, "width", 220)
    result_model = step("check-retention", ok=False, changes=(), findings=["x"])
    result_model.details["buckets"] = [
        {
            "kind": "output_bucket",
            "bucket": "b",
            "expiryDays": None,
            "oldestObjectAgeDays": 3,
            "noncurrentExpiryDays": 7,
            "oldestNoncurrentAgeDays": 9,
            "versioning": "Enabled",
            "unresolved": ["rule: `local.x`"],
            "ok": False,
        }
    ]
    result_model.notes = ["Not checked: rule filters"]
    migration.check_retention.return_value = result_model
    result = runner.invoke(cli_module.cli, [*GROUP, "check-retention", *COMMON])
    assert result.exit_code == 1
    assert "cannot evaluate" in result.output
    assert "Not checked: rule filters" in result.output


def test_check_retention_lists_each_prefix_scoped_rule(runner, migration, monkeypatch):
    monkeypatch.setattr(tf_cli.err_console, "width", 220)
    result_model = step("check-retention", changes=())
    result_model.details["buckets"] = [
        {
            "kind": "working_bucket",
            "bucket": "w",
            "expiryDays": 30,
            "oldestObjectAgeDays": 400,
            "noncurrentExpiryDays": 30,
            "oldestNoncurrentAgeDays": None,
            "versioning": "never enabled",
            "prefixRules": [
                {
                    "prefix": "temp/lambdahook/",
                    "expiryDays": 1,
                    "oldestObjectAgeDays": None,
                    "noncurrentExpiryDays": 1,
                    "oldestNoncurrentAgeDays": None,
                }
            ],
            "unresolved": [],
            "ok": True,
        }
    ]
    migration.check_retention.return_value = result_model
    result = runner.invoke(cli_module.cli, [*GROUP, "check-retention", *COMMON])
    assert result.exit_code == 0, result.output
    assert "under temp/lambdahook/" in result.output


class TestRewriteDependencies:
    def _invoke(self, runner, tmp_path, *extra, result=None):
        client = MagicMock()
        client.terraform.rewrite_dependencies.return_value = result or (
            TerraformMigrationStepResult(
                phase="rewrite-dependencies",
                applied=False,
                ok=True,
                changes=["remove 3 recorded dependencies"],
            )
        )
        with patch("idp_sdk.IDPClient", return_value=client):
            out = runner.invoke(
                cli_module.cli,
                ["terraform", "rewrite-dependencies", "--terraform-dir", str(tmp_path)]
                + list(extra),
            )
        return out, client.terraform.rewrite_dependencies

    def test_it_is_a_dry_run_without_apply(self, runner, tmp_path):
        out, op = self._invoke(runner, tmp_path)
        assert out.exit_code == 0, out.output
        op.assert_called_once_with(
            str(tmp_path),
            terraform_bin="terraform",
            apply=False,
            awscc_adopted=False,
            clear_declared=False,
        )

    def test_apply_is_passed_through(self, runner, tmp_path):
        out, op = self._invoke(runner, tmp_path, "--apply")
        assert out.exit_code == 0, out.output
        assert op.call_args.kwargs["apply"] is True

    def test_clear_declared_is_passed_through(self, runner, tmp_path):
        out, op = self._invoke(runner, tmp_path, "--clear-declared", "--apply")
        assert out.exit_code == 0, out.output
        assert op.call_args.kwargs["clear_declared"] is True

    def test_awscc_adopted_is_passed_through(self, runner, tmp_path):
        out, op = self._invoke(runner, tmp_path, "--awscc-adopted")
        assert out.exit_code == 0, out.output
        assert op.call_args.kwargs["awscc_adopted"] is True

    def test_the_backup_path_is_printed(self, runner, tmp_path):
        applied = TerraformMigrationStepResult(
            phase="rewrite-dependencies",
            applied=True,
            ok=True,
            changes=["removed 3 recorded dependencies"],
            backup_path="/x/idp-rewrite-dependencies-backup-1.tfstate",
        )
        out, _ = self._invoke(runner, tmp_path, "--apply", result=applied)
        assert out.exit_code == 0, out.output
        assert "idp-rewrite-dependencies-backup-1.tfstate" in out.output

    def test_a_refusal_exits_non_zero(self, runner, tmp_path):
        refused = TerraformMigrationStepResult(
            phase="rewrite-dependencies",
            applied=False,
            ok=False,
            findings=["run `terraform init` there first"],
        )
        out, _ = self._invoke(runner, tmp_path, result=refused)
        assert out.exit_code == 1

    def test_json_writes_the_payload(self, runner, tmp_path):
        out, _ = self._invoke(runner, tmp_path, "--json")
        assert json.loads(out.stdout)["phase"] == "rewrite-dependencies"
