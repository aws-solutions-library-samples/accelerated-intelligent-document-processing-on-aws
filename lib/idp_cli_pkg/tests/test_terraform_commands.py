# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""`idp-cli publish|deploy|delete --terraform`: the CLI's half.

The commands are thin calls into `client.stack.deploy_terraform`,
`client.stack.delete_terraform` and `client.publish.build(terraform=True)`; the
logic is tested in the SDK suite (`lib/idp_sdk/tests/unit/test_terraform_deploy.py`).
These tests pin what the CLI itself decides: the default module pointer for the
region, the options it refuses alongside `--terraform`, what reaches the SDK, and
that the CloudFormation path is not taken.
"""

from unittest.mock import MagicMock, patch
from urllib.parse import urlparse

import pytest
from click.testing import CliRunner

import idp_cli.cli as cli_module
from idp_sdk.models import StackDeletionResult, StackDeploymentResult

pytestmark = pytest.mark.unit


@pytest.fixture
def runner():
    return CliRunner()


def _client():
    client = MagicMock()
    client.stack.deploy_terraform.return_value = StackDeploymentResult(
        success=True,
        operation="CREATE",
        status="APPLY_COMPLETE",
        stack_name="tfidp",
        outputs={"ApplicationWebURL": "https://app.example.com"},
    )
    client.stack.delete_terraform.return_value = StackDeletionResult(
        success=True,
        status="DESTROY_COMPLETE",
        stack_name="tfidp",
        retained_resources={
            "dynamodb_tables": [],
            "log_groups": [],
            "s3_buckets": [
                {
                    "logical_id": "module.idp.aws_s3_bucket.logging_bucket",
                    "physical_id": "tfidp-logging",
                }
            ],
            "other": [],
        },
    )
    return client


class TestDeployTerraformHostValues:
    def _run(self, runner, result):
        client = _client()
        client.stack.deploy_terraform.return_value = result
        with patch.object(cli_module, "IDPClient", return_value=client):
            return runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                ],
            )

    def test_a_reapply_that_could_not_run_exits_one(self, runner):
        out = self._run(
            runner,
            StackDeploymentResult(
                success=True,
                operation="UPDATE",
                status="APPLY_COMPLETE",
                stack_name="tfidp",
                extension_reapply_error="the re-apply could not run (denied)",
            ),
        )
        assert out.exit_code == 1, out.output
        assert "the re-apply could not run (denied)" in out.output

    def test_a_failed_reapply_result_exits_one(self, runner):
        from idp_sdk._core.host_value_drift import ReapplyResult

        out = self._run(
            runner,
            StackDeploymentResult(
                success=True,
                operation="UPDATE",
                status="APPLY_COMPLETE",
                stack_name="tfidp",
                extension_reapply=[
                    ReapplyResult("x", "tfidp-feature-x", "failed", "AccessDenied")
                ],
            ),
        )
        assert out.exit_code == 1, out.output
        assert "still hold the old values" in out.output

    def test_left_stale_lines_print_as_warnings_not_refusals(self, runner):
        out = self._run(
            runner,
            StackDeploymentResult(
                success=True,
                operation="UPDATE",
                status="APPLY_COMPLETE",
                stack_name="tfidp",
                host_value_lines=["Left stale: x reads UserPoolId"],
                extension_reapply=[],
            ),
        )
        assert out.exit_code == 0, out.output
        assert "⚠ Left stale: x reads UserPoolId" in out.output
        assert "✗" not in out.output


class TestDeployTerraform:
    def test_default_module_is_the_regions_latest_pointer(self, runner):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client) as factory:
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--admin-email",
                    "a@example.com",
                    "--region",
                    "us-west-2",
                    "--parameters",
                    "MaxConcurrentWorkflows=5,LogLevel=INFO",
                    "--wait",
                ],
            )
        assert result.exit_code == 0, result.output
        factory.assert_called_once_with(stack_name="tfidp", region="us-west-2")
        kwargs = client.stack.deploy_terraform.call_args.kwargs
        assert kwargs == {
            "stack_name": "tfidp",
            "admin_email": "a@example.com",
            "parameters": {"MaxConcurrentWorkflows": "5", "LogLevel": "INFO"},
            "module_url": None,
            "pointer_url": (
                "https://s3.us-west-2.amazonaws.com/aws-ml-blog-us-west-2/"
                "artifacts/genai-idp/terraform/idp-terraform-latest.json"
            ),
            "module_version": None,
            "terraform_dir": None,
            "terraform_bin": "terraform",
            "assume_role_arn": None,
            "allow_replace_retained": False,
            "tags": None,
            "terraform_state": None,
            "cfn_stack_label": None,
            "allow_stale_extensions": False,
            "plan_only": False,
        }
        client.stack.deploy.assert_not_called()
        # The deploy prints the application URL; compare it parsed, by host.
        printed = [
            urlparse(t.rstrip(".,"))
            for t in result.output.split()
            if t.startswith("https://")
        ]
        assert ("https", "app.example.com") in [(u.scheme, u.hostname) for u in printed]

    @pytest.mark.parametrize(
        "variant, stem",
        [(None, "idp-terraform"), ("headless", "idp-terraform-headless")],
    )
    def test_a_module_version_is_passed_with_the_regions_pointer(
        self, runner, variant, stem
    ):
        """The version is resolved by the SDK through the index beside the
        pointer, so the CLI passes both, for the variant's pointer too."""
        client = _client()
        args = ["deploy", "--terraform", "--stack-name", "tfidp", "--region"]
        args += ["us-west-2", "--terraform-module-version", "0.6.15"]
        if variant:
            args.append(f"--{variant}")
        else:
            args += ["--admin-email", "a@example.com"]
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(cli_module.cli, args)
        assert result.exit_code == 0, result.output
        kwargs = client.stack.deploy_terraform.call_args.kwargs
        assert kwargs["module_version"] == "0.6.15"
        assert kwargs["module_url"] is None
        assert kwargs["pointer_url"].endswith(f"/terraform/{stem}-latest.json")
        assert "version 0.6.15" in result.output

    @pytest.mark.parametrize(
        "extra, named",
        [
            (["--terraform-module-url", "https://example.com/m.zip"], "module-url"),
            (["--from-code", "."], "--from-code"),
        ],
    )
    def test_a_module_version_with_another_module_source_is_refused(
        self, runner, extra, named
    ):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                ["deploy", "--terraform", "--stack-name", "tfidp", "--region"]
                + ["us-west-2", "--terraform-module-version", "0.6.15"]
                + extra,
            )
        assert result.exit_code == 1
        assert "--terraform-module-version" in result.output
        assert named in result.output
        client.stack.deploy_terraform.assert_not_called()
        client.publish.build.assert_not_called()

    def test_a_module_version_without_terraform_is_refused(self, runner):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                ["deploy", "--stack-name", "s", "--admin-email", "a@example.com"]
                + ["--terraform-module-version", "0.6.15"],
            )
        assert result.exit_code == 1
        assert "used with --terraform" in result.output
        client.stack.deploy.assert_not_called()

    def test_explicit_module_dir_and_binary(self, runner):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "ap-southeast-9",
                    "--terraform-module-url",
                    "https://s3.ap-southeast-9.amazonaws.com/b/m.zip",
                    "--terraform-dir",
                    "here",
                    "--terraform-bin",
                    "tofu",
                ],
            )
        assert result.exit_code == 0, result.output
        kwargs = client.stack.deploy_terraform.call_args.kwargs
        assert kwargs["module_url"] == "https://s3.ap-southeast-9.amazonaws.com/b/m.zip"
        assert kwargs["pointer_url"] is None
        assert kwargs["terraform_dir"] == "here"
        assert kwargs["terraform_bin"] == "tofu"

    def test_the_retained_resource_guard_is_overridden_only_by_its_flag(self, runner):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                    "--terraform-allow-replace-retained",
                ],
            )
        assert result.exit_code == 0, result.output
        kwargs = client.stack.deploy_terraform.call_args.kwargs
        assert kwargs["allow_replace_retained"] is True

    @pytest.mark.parametrize(
        "extra, expected",
        [
            # Without the option the SDK decides per directory (a new one gets
            # s3, an existing one keeps its backend).
            ([], None),
            (["--terraform-state", "s3"], "s3"),
            (["--terraform-state", "S3"], "s3"),
            (["--terraform-state", "local"], "local"),
        ],
    )
    def test_the_state_backend_reaches_the_sdk(self, runner, extra, expected):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                    *extra,
                ],
            )
        assert result.exit_code == 0, result.output
        kwargs = client.stack.deploy_terraform.call_args.kwargs
        assert kwargs["terraform_state"] == expected

    @pytest.mark.parametrize(
        "extra, expected",
        [
            ([], None),
            (["--terraform-no-label"], False),
            (["--terraform-label"], True),
        ],
    )
    def test_the_label_switch_reaches_the_sdk(self, runner, extra, expected):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                    *extra,
                ],
            )
        assert result.exit_code == 0, result.output
        kwargs = client.stack.deploy_terraform.call_args.kwargs
        assert kwargs["cfn_stack_label"] is expected

    def test_an_unknown_state_backend_is_refused(self, runner):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                    "--terraform-state",
                    "gcs",
                ],
            )
        assert result.exit_code != 0
        client.stack.deploy_terraform.assert_not_called()

    def test_the_state_backend_without_terraform_is_refused(self, runner):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                    "--terraform-state",
                    "s3",
                ],
            )
        assert result.exit_code == 1
        assert "--terraform-state is used with --terraform" in result.output
        client.stack.deploy.assert_not_called()

    def test_the_stateful_guard_flag_has_a_new_name_and_keeps_the_old(self, runner):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                    "--terraform-allow-replace-stateful",
                ],
            )
        assert result.exit_code == 0, result.output
        kwargs = client.stack.deploy_terraform.call_args.kwargs
        assert kwargs["allow_replace_retained"] is True

    def test_a_region_with_no_published_module_needs_a_url(self, runner):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "ap-southeast-9",
                ],
            )
        assert result.exit_code == 1
        assert "--terraform-module-url" in result.output
        client.stack.deploy_terraform.assert_not_called()

    @pytest.mark.parametrize(
        "extra,flag",
        [
            (["--custom-config", "./c.yaml"], "--custom-config"),
            (["--template-url", "https://x/t.yaml"], "--template-url"),
            (["--max-concurrent", "5"], "--max-concurrent"),
        ],
    )
    def test_cloudformation_only_options_are_refused(self, runner, extra, flag):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                ]
                + extra,
            )
        assert result.exit_code == 1
        assert flag in result.output
        client.stack.deploy_terraform.assert_not_called()

    @pytest.mark.parametrize(
        "extra,tags",
        [
            (
                ["--tags", "CostCenter=42,Owner=team a"],
                {"CostCenter": "42", "Owner": "team a"},
            ),
            # Blank segments, or no option, keep the deployment's tags, as on
            # the CloudFormation path.
            (["--tags", ","], None),
            ([], None),
        ],
    )
    def test_tags_reach_the_sdk(self, runner, extra, tags):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                ]
                + extra,
            )
        assert result.exit_code == 0, result.output
        assert client.stack.deploy_terraform.call_args.kwargs["tags"] == tags

    def test_malformed_tags_are_refused_before_the_sdk(self, runner):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                    "--tags",
                    "novalue",
                ],
            )
        assert result.exit_code != 0
        assert "--tags" in result.output
        client.stack.deploy_terraform.assert_not_called()

    def test_an_sdk_error_exits_one(self, runner):
        from idp_sdk.exceptions import IDPConfigurationError

        client = _client()
        client.stack.deploy_terraform.side_effect = IDPConfigurationError(
            "'terraform' was not found on PATH"
        )
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                ],
            )
        assert result.exit_code == 1
        assert "was not found on PATH" in result.output


class TestDeployTerraformVariants:
    POINTER = (
        "https://s3.us-west-2.amazonaws.com/aws-ml-blog-us-west-2/"
        "artifacts/genai-idp/terraform/idp-terraform-{}-latest.json"
    )

    @pytest.mark.parametrize("variant", ["headless", "govcloud"])
    def test_a_variant_selects_its_own_pointer(self, runner, variant):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    f"--{variant}",
                    "--stack-name",
                    "tfidp",
                    "--admin-email",
                    "a@example.com",
                    "--region",
                    "us-west-2",
                ],
            )
        assert result.exit_code == 0, result.output
        kwargs = client.stack.deploy_terraform.call_args.kwargs
        assert kwargs["pointer_url"] == self.POINTER.format(variant)
        assert kwargs["module_url"] is None
        # Headless has no Cognito, so no AdminEmail; GovCloud keeps the UI.
        expected_email = None if variant == "headless" else "a@example.com"
        assert kwargs["admin_email"] == expected_email
        client.stack.deploy.assert_not_called()

    def test_headless_and_govcloud_together_are_refused(self, runner):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--headless",
                    "--govcloud",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                ],
            )
        assert result.exit_code == 1
        assert "mutually exclusive" in result.output
        client.stack.deploy_terraform.assert_not_called()

    def test_a_variant_with_an_explicit_module_url_is_refused(self, runner):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--govcloud",
                    "--terraform-module-url",
                    "https://s3.us-west-2.amazonaws.com/b/m.zip",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                ],
            )
        assert result.exit_code == 1
        assert "--terraform-module-url" in result.output
        client.stack.deploy_terraform.assert_not_called()


class TestDeleteTerraform:
    def test_force_destroys_and_reports_retained(self, runner):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "delete",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                    "--force",
                    "--terraform-dir",
                    "here",
                ],
            )
        assert result.exit_code == 0, result.output
        client.stack.delete_terraform.assert_called_once_with(
            stack_name="tfidp",
            terraform_dir="here",
            terraform_bin="terraform",
            assume_role_arn=None,
        )
        client.stack.delete.assert_not_called()
        assert "tfidp-logging" in result.output

    def test_declining_the_prompt_deletes_nothing(self, runner):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "delete",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                ],
                input="n\n",
            )
        assert result.exit_code == 0
        assert "cancelled" in result.output
        client.stack.delete_terraform.assert_not_called()

    def test_force_delete_all_is_refused(self, runner):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "delete",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                    "--force",
                    "--force-delete-all",
                ],
            )
        assert result.exit_code == 1
        client.stack.delete_terraform.assert_not_called()


class TestPublishTerraform:
    def test_module_urls_are_printed(self, runner, tmp_path):
        from idp_sdk.models.publish import PublishResult

        client = MagicMock()
        client.publish.build.return_value = PublishResult(
            success=True,
            template_url="https://s3.us-west-2.amazonaws.com/b/p/idp-main.yaml",
            terraform_module_url="https://s3.us-west-2.amazonaws.com/b/p/1/terraform/idp-terraform-1.zip",
            terraform_pointer_url="https://s3.us-west-2.amazonaws.com/b/p/terraform/idp-terraform-latest.json",
        )
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "publish",
                    "--source-dir",
                    str(tmp_path),
                    "--region",
                    "us-west-2",
                    "--terraform",
                ],
            )
        assert result.exit_code == 0, result.output
        assert client.publish.build.call_args.kwargs["terraform"] is True
        printed = client.publish.print_deployment_urls.call_args.kwargs
        assert printed["terraform_variant_modules"] == {}
        assert printed["terraform_module_url"].endswith("idp-terraform-1.zip")
        assert printed["terraform_pointer_url"].endswith("idp-terraform-latest.json")


class TestTheGuardIsUntouched:
    """Plain deploy and delete still refuse a Terraform-labelled stack."""

    @pytest.mark.parametrize("action", ["deploy", "delete"])
    def test_plain_commands_refuse_a_label_stack(self, action):
        from idp_sdk._core.stack import StackDeployer

        deployer = StackDeployer.__new__(StackDeployer)
        deployer.cfn = MagicMock()
        deployer.cfn.describe_stacks.return_value = {
            "Stacks": [
                {
                    "Description": "GenAI IDP (Terraform) read-only label",
                    "Outputs": [
                        {
                            "OutputKey": "TerraformResourceDirectory",
                            "OutputValue": "s3://b/k",
                        }
                    ],
                }
            ]
        }
        with pytest.raises(ValueError, match="is a Terraform deployment"):
            deployer._stack_exists("tfidp", action=action)


ROLE = "arn:aws:iam::123456789012:role/idp-tf-deployer"


class TestAssumeRole:
    def test_deploy_passes_the_role_to_the_sdk(self, runner):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--admin-email",
                    "a@example.com",
                    "--region",
                    "us-west-2",
                    "--terraform-assume-role-arn",
                    ROLE,
                ],
            )
        assert result.exit_code == 0, result.output
        assert client.stack.deploy_terraform.call_args.kwargs["assume_role_arn"] == ROLE

    def test_delete_passes_the_role_to_the_sdk(self, runner):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    "delete",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                    "--force",
                    "--terraform-assume-role-arn",
                    ROLE,
                ],
            )
        assert result.exit_code == 0, result.output
        assert client.stack.delete_terraform.call_args.kwargs["assume_role_arn"] == ROLE

    @pytest.mark.parametrize("command", ["deploy", "delete"])
    def test_without_terraform_the_role_is_refused(self, runner, command):
        client = _client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                [
                    command,
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                    "--force" if command == "delete" else "--wait",
                    "--terraform-assume-role-arn",
                    ROLE,
                ],
            )
        assert result.exit_code == 1
        assert "--terraform-assume-role-arn" in result.output
        client.stack.deploy.assert_not_called()
        client.stack.delete.assert_not_called()


class TestDeployTerraformFromCode:
    """``deploy --terraform --from-code``: build and publish the module from a
    local checkout, then deploy that module."""

    MODULE = (
        "https://s3.us-west-2.amazonaws.com/b-us-west-2/p/0.0.0/terraform/"
        "idp-terraform-0.0.0.zip"
    )
    GOV = (
        "https://s3.us-west-2.amazonaws.com/b-us-west-2/p/0.0.0/terraform/"
        "idp-terraform-govcloud-0.0.0.zip"
    )

    def _client(self, success=True, variants=None):
        from idp_sdk.models.publish import PublishResult

        client = _client()
        client.publish.build.return_value = PublishResult(
            success=success,
            error=None if success else "boom",
            terraform_module_url=self.MODULE if success else None,
            terraform_variant_modules=variants or {},
        )
        return client

    def _invoke(self, runner, client, *extra):
        with patch.object(cli_module, "IDPClient", return_value=client):
            return runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--from-code",
                    ".",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                    "--bucket-basename",
                    "b",
                    "--prefix",
                    "p",
                    *extra,
                ],
            )

    def test_the_module_built_from_the_checkout_is_deployed(self, runner):
        client = self._client()
        result = self._invoke(runner, client)
        assert result.exit_code == 0, result.output
        build = client.publish.build.call_args.kwargs
        assert build["terraform"] is True
        assert build["source_dir"] == "."
        assert build["bucket"] == "b" and build["prefix"] == "p"
        assert client.stack.deploy_terraform.call_args.kwargs["module_url"] == (
            self.MODULE
        )
        client.stack.deploy.assert_not_called()

    def test_a_variant_deploys_that_variants_module(self, runner):
        client = self._client(variants={"govcloud": {"moduleUrl": self.GOV}})
        result = self._invoke(runner, client, "--govcloud")
        assert result.exit_code == 0, result.output
        assert client.publish.build.call_args.kwargs["govcloud"] is True
        assert client.stack.deploy_terraform.call_args.kwargs["module_url"] == self.GOV

    def test_a_missing_variant_module_is_refused_not_replaced(self, runner):
        client = self._client(variants={})
        result = self._invoke(runner, client, "--headless")
        assert result.exit_code == 1
        assert "no headless Terraform module" in result.output
        client.stack.deploy_terraform.assert_not_called()

    def test_an_explicit_module_url_is_refused(self, runner):
        client = self._client()
        result = self._invoke(runner, client, "--terraform-module-url", self.MODULE)
        assert result.exit_code == 1
        assert "--terraform-module-url" in result.output
        client.publish.build.assert_not_called()
        client.stack.deploy_terraform.assert_not_called()

    @pytest.mark.parametrize("source", ["default_session", "AWS_REGION"])
    def test_without_region_it_builds_where_resolve_region_says(
        self, runner, monkeypatch, source
    ):
        """No ``--region``: a ``boto3.setup_default_session`` Region is honoured
        over ``AWS_DEFAULT_REGION`` (which a fresh ``boto3.Session()`` would read),
        and a shell setting only ``AWS_REGION`` still resolves."""
        import boto3

        monkeypatch.setattr(boto3, "DEFAULT_SESSION", None)
        if source == "default_session":
            boto3.setup_default_session(region_name="eu-central-1")
        else:
            monkeypatch.delenv("AWS_DEFAULT_REGION")
            monkeypatch.setenv("AWS_REGION", "eu-central-1")
        client = self._client()
        with patch.object(cli_module, "IDPClient", return_value=client) as ctor:
            result = runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--from-code",
                    ".",
                    "--stack-name",
                    "tfidp",
                    "--bucket-basename",
                    "b",
                    "--prefix",
                    "p",
                ],
            )
        assert result.exit_code == 0, result.output
        assert client.publish.build.call_args.kwargs["region"] == "eu-central-1"
        assert {c.kwargs.get("region") for c in ctor.call_args_list} == {"eu-central-1"}

    def test_without_region_anywhere_nothing_is_built(self, runner, monkeypatch):
        import boto3

        monkeypatch.delenv("AWS_DEFAULT_REGION")
        monkeypatch.delenv("AWS_REGION")
        monkeypatch.setattr(boto3, "DEFAULT_SESSION", None)
        client = self._client()
        with patch.object(cli_module, "IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli,
                ["deploy", "--terraform", "--from-code", ".", "--stack-name", "t"],
            )
        assert result.exit_code == 1, result.output
        assert "Region could not be determined" in result.output
        client.publish.build.assert_not_called()

    def test_a_failed_build_deploys_nothing(self, runner):
        client = self._client(success=False)
        result = self._invoke(runner, client)
        assert result.exit_code == 1
        assert "Build failed: boom" in result.output
        client.stack.deploy_terraform.assert_not_called()


class TestRetainedReportOutput:
    """`_print_retained` over a report the SDK built from a state, so the CLI is
    tested against the shape the SDK produces rather than a hand-written one."""

    @staticmethod
    def _output(report, retained_kms_keys=None):
        import io

        from rich.console import Console

        buf = io.StringIO()
        with patch.object(
            cli_module, "console", Console(file=buf, width=400, color_system=None)
        ):
            cli_module._print_retained(report, retained_kms_keys)
        return buf.getvalue()

    @staticmethod
    def _report(*resources, retained=()):
        from idp_sdk._core import terraform_deploy as tf

        state = {
            "values": {
                "root_module": {
                    "resources": [
                        {
                            "address": f"module.idp.{t}.{label}",
                            "mode": "managed",
                            "type": t,
                            "values": values,
                        }
                        for t, label, values in resources
                    ]
                }
            }
        }
        return tf.retained_report(state, [f"module.idp.{a}" for a in retained])

    def test_the_api_gateway_account_entry_says_what_it_is(self):
        role = "arn:aws:iam::123456789012:role/tfidp-apigw"
        out = self._output(
            self._report(
                (
                    "awscc_apigateway_account",
                    "acct",
                    {"id": "Wq3x9", "cloudwatch_role_arn": role},
                ),
                retained=["awscc_apigateway_account.acct"],
            )
        )
        assert "API Gateway account settings for this Region" in out
        assert role in out
        assert "Wq3x9" not in out

    def test_the_retained_kms_key_says_why_and_how_to_delete_it(self):
        key_id = "1234abcd-12ab-34cd-56ef-1234567890ab"
        out = self._output(
            self._report(
                (
                    "awscc_kms_key",
                    "customer_managed_encryption_key",
                    {"id": key_id, "key_id": key_id},
                ),
                ("aws_s3_bucket", "input_bucket", {"bucket": "tfidp-input"}),
                retained=[
                    "awscc_kms_key.customer_managed_encryption_key",
                    "aws_s3_bucket.input_bucket",
                ],
            )
        )
        assert f"KMS key {key_id}, which encrypts the retained buckets" in out
        assert "KMS key kept" in out
        assert "about $1 a month" in out
        assert (
            f"aws kms schedule-key-deletion --key-id {key_id} "
            "--pending-window-in-days 7"
        ) in out

    def test_a_key_the_retained_table_still_uses_gets_no_deletion_command(self):
        """The Terraform delete keeps InstalledFeaturesTable as well, encrypted
        with the kept key; the note names it instead of the deletion command."""
        key_id = "1234abcd-12ab-34cd-56ef-1234567890ab"
        table = "tfidp-FeaturePlatformStack-InstalledFeaturesTable-1798"
        out = self._output(
            self._report(
                (
                    "awscc_kms_key",
                    "customer_managed_encryption_key",
                    {"id": key_id, "key_id": key_id},
                ),
                retained=["awscc_kms_key.customer_managed_encryption_key"],
            ),
            {
                "kms_keys_retained": [key_id],
                "kms_key_users": {
                    key_id: {"users": [f"DynamoDB table {table}"], "unchecked": []}
                },
            },
        )
        assert "KMS key kept" in out
        assert f"DynamoDB table {table}" in out
        assert "schedule-key-deletion" not in out

    def test_no_kms_note_without_a_retained_key(self):
        out = self._output(
            self._report(
                ("aws_s3_bucket", "input_bucket", {"bucket": "tfidp-input"}),
                retained=["aws_s3_bucket.input_bucket"],
            )
        )
        assert "tfidp-input" in out
        assert "KMS key kept" not in out

    def test_service_created_log_groups_are_listed(self):
        out = self._output(
            self._report(
                ("aws_lambda_function", "fn", {"function_name": "tfidp-fn"}),
                (
                    "awscc_glue_crawler",
                    "c",
                    {"name": "tfidp-crawler", "role": "tfidp-crawler-role"},
                ),
            )
        )
        assert "No resources were retained." in out
        assert "- /aws/lambda/tfidp-fn" in out
        assert "/aws-glue/crawlers (shared by every Glue crawler" in out
        assert "log streams: tfidp-crawler" in out
        assert "Log groups AWS services created for the deployment's resources" in out
        assert "Each exists only if its resource ran at least once" in out
        assert "Delete them manually if no longer needed." in out

    def test_nothing_left_says_so_and_nothing_else(self):
        out = self._output(self._report())
        assert out.strip() == "No resources were retained."


def _planned(**overrides):
    return StackDeploymentResult(
        **{
            "success": True,
            "operation": "PLAN",
            "status": "PLAN_COMPLETE",
            "stack_name": "tfidp",
            "planned_operation": "UPDATE",
            "plan_summary": {"create": 2, "update": 0, "delete": 1, "replace": 3},
            "plan_file": "/d/idp-cli-plan.txt",
            "notes": ["first rewrite: removed 4 recorded dependencies"],
            **overrides,
        }
    )


class TestPlanOnly:
    """`deploy --terraform --terraform-plan-only` and `upgrade check
    --terraform-dir` (#2853)."""

    def _deploy(self, runner, client, *extra):
        with patch.object(cli_module, "IDPClient", return_value=client):
            return runner.invoke(
                cli_module.cli,
                [
                    "deploy",
                    "--terraform",
                    "--stack-name",
                    "tfidp",
                    "--region",
                    "us-west-2",
                    *extra,
                ],
            )

    def test_plan_only_reaches_the_sdk_and_prints_the_plan(self, runner):
        client = _client()
        client.stack.deploy_terraform.return_value = _planned()
        result = self._deploy(runner, client, "--terraform-plan-only")
        assert result.exit_code == 0, result.output
        assert client.stack.deploy_terraform.call_args.kwargs["plan_only"] is True
        assert "2 to create, 1 to delete, 3 to replace" in result.output
        assert "Nothing was applied" in result.output
        assert "/d/idp-cli-plan.txt" in result.output
        assert "first rewrite" in result.output
        assert "complete!" not in result.output

    def test_plan_only_without_terraform_is_refused(self, runner):
        result = runner.invoke(
            cli_module.cli,
            ["deploy", "--stack-name", "tfidp", "--terraform-plan-only"],
        )
        assert result.exit_code == 1
        assert "--terraform-plan-only is used with --terraform" in result.output

    def test_a_deploys_notes_are_printed(self, runner):
        client = _client()
        client.stack.deploy_terraform.return_value = StackDeploymentResult(
            success=True,
            operation="UPDATE",
            status="APPLY_COMPLETE",
            stack_name="tfidp",
            notes=["moved the local state (12 resource instances) into s3://b/k"],
        )
        result = self._deploy(runner, client)
        assert result.exit_code == 0, result.output
        assert "moved the local state" in result.output

    def _check(self, runner, client, *extra):
        with patch.object(cli_module, "IDPClient", return_value=client):
            return runner.invoke(
                cli_module.cli,
                ["upgrade", "check", "--stack-name", "tfidp", "--region", "us-west-2"]
                + list(extra),
            )

    def test_upgrade_check_with_a_terraform_dir_plans_only(self, runner, tmp_path):
        client = _client()
        client.stack.deploy_terraform.return_value = _planned()
        result = self._check(
            runner,
            client,
            "--terraform-dir",
            str(tmp_path),
            "--terraform-module-url",
            "https://example.com/m.zip",
        )
        assert result.exit_code == 0, result.output
        kwargs = client.stack.deploy_terraform.call_args.kwargs
        assert kwargs["plan_only"] is True
        assert kwargs["terraform_dir"] == str(tmp_path)
        assert kwargs["module_url"] == "https://example.com/m.zip"
        assert kwargs["admin_email"] is None
        assert "Nothing refuses this update" in result.output
        client.upgrade.check.assert_not_called()

    def test_upgrade_check_exits_1_when_the_plan_is_refused(self, runner, tmp_path):
        from idp_sdk.exceptions import IDPStackError

        client = _client()
        client.stack.deploy_terraform.side_effect = IDPStackError(
            "Refusing to apply: the plan deletes module.idp.aws_dynamodb_table.t"
        )
        result = self._check(runner, client, "--terraform-dir", str(tmp_path))
        assert result.exit_code == 1
        assert "aws_dynamodb_table.t" in result.output
        assert "Nothing refuses" not in result.output

    def test_upgrade_check_refuses_a_template_with_a_terraform_dir(
        self, runner, tmp_path
    ):
        result = self._check(
            runner,
            _client(),
            "--terraform-dir",
            str(tmp_path),
            "--template-url",
            "https://x/t.yaml",
        )
        assert result.exit_code == 1
        assert "for a CloudFormation stack" in result.output

    def test_upgrade_check_of_a_terraform_label_without_a_dir_is_refused(self, runner):
        from idp_sdk._core.upgrade import UpgradePlan

        plan = UpgradePlan(stack_name="tfidp", status="CREATE_COMPLETE")
        plan.terraform = True
        plan.refusals = ["tfidp is a Terraform deployment ..."]
        client = _client()
        client.upgrade.check.return_value = plan
        with patch("idp_sdk.IDPClient", return_value=client):
            result = runner.invoke(
                cli_module.cli, ["upgrade", "check", "--stack-name", "tfidp"]
            )
        assert result.exit_code == 1
        assert "Terraform deployment" in result.output
        assert "Nothing refuses" not in result.output
        client.upgrade.host_values.assert_not_called()
        client.upgrade.stale_extensions.assert_not_called()


class TestUpgradeCheckTerraformOptions:
    def test_terraform_options_without_a_terraform_dir_are_refused(self, runner):
        result = runner.invoke(
            cli_module.cli,
            [
                "upgrade",
                "check",
                "--stack-name",
                "tfidp",
                "--terraform-module-version",
                "0.7.1",
            ],
        )
        assert result.exit_code == 1
        assert "used with --terraform-dir" in result.output

    def test_an_unconfigured_module_says_so(self, runner, tmp_path, monkeypatch):
        from idp_cli import upgrade as upgrade_module

        monkeypatch.setattr(upgrade_module, "_TERRAFORM_DEPLOY", None)
        result = runner.invoke(
            cli_module.cli,
            [
                "upgrade",
                "check",
                "--stack-name",
                "tfidp",
                "--terraform-dir",
                str(tmp_path),
            ],
        )
        assert result.exit_code != 0
        assert "configured" in str(result.exception)
