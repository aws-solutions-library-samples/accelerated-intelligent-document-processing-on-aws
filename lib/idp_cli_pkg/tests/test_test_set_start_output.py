# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What `idp-cli process --test-set` prints while it starts a test run, verbatim.

The command starts the run through the SDK (`client.batch.process_test_set`) and
prints what the SDK reports as it goes. These tests run the command end to end with a
real `IDPClient` and `BatchOperation`, a fake Lambda and CloudFormation client, and a
`moto` test set bucket, and compare the command's whole output, verbatim, so a
change to either layer that alters what a user sees fails here. The text was first
recorded from the command before it called the SDK for this; the closing
`test-result` hint was added with #3128.
"""

import io
import json
from unittest.mock import patch

import boto3
import pytest
from click.testing import CliRunner
from moto import mock_aws

from idp_cli.cli import cli
from idp_sdk import TEST_SET_PROGRESS_EVENTS

STACK = "IDP"
BUCKET = "idp-test-set-bucket"
RESOLVER = "IDP-APIRESOLVERSTACK-1A2B-TestSetResolverFunction-xyz"
RUNNER = "IDP-APIRESOLVERSTACK-1A2B-TestRunnerFunction-xyz"
NESTED = (
    "arn:aws:cloudformation:us-east-1:123456789012:stack/"
    "IDP-APIRESOLVERSTACK-1A2B/11111111-2222-3333-4444-555555555555"
)
# How to read the run's scores, printed after it starts: `status` does not show
# them, and `test-result` takes the run's id as `--test-run-id`.
TEST_RESULT_HINT = (
    "To get the test run's results once it is evaluated:\n"
    f"  idp-cli test-result --stack-name {STACK} --test-run-id run-1 --wait\n"
    "\n"
)
RESOURCES = {
    "InputBucket": "idp-input",
    "OutputBucket": "idp-output",
    "TestSetBucket": BUCKET,
    "DocumentsTable": "idp-tracking",
}


class FakeCloudFormation:
    """`DescribeStackResource` for `IDP` and its API-resolver nested stack."""

    def __init__(self, names):
        self.names = names

    def describe_stack_resource(self, StackName, LogicalResourceId):  # noqa: N803
        from botocore.exceptions import ClientError

        if StackName == STACK and LogicalResourceId == "APIRESOLVERSTACK":
            return {"StackResourceDetail": {"PhysicalResourceId": NESTED}}
        if StackName == NESTED:
            for name in self.names:
                if f"-{LogicalResourceId}-" in name:
                    return {"StackResourceDetail": {"PhysicalResourceId": name}}
        raise ClientError(
            {"Error": {"Code": "ValidationError", "Message": "does not exist"}},
            "DescribeStackResource",
        )


class FakeLambda:
    """Answers the resolver and the runner with the payloads given."""

    def __init__(self, resolver=None, runner=None, runner_status=200):
        self.resolver = resolver if resolver is not None else {"testSets": []}
        self.runner = runner or {"testRunId": "run-1", "filesCount": 2}
        self.runner_status = runner_status
        self.payloads = []

    def invoke(self, FunctionName, Payload):  # noqa: N803
        self.payloads.append((FunctionName, json.loads(Payload)))
        if "TestSetResolverFunction" in FunctionName:
            body, status = self.resolver, 200
        else:
            body, status = self.runner, self.runner_status
        return {"StatusCode": status, "Payload": io.BytesIO(json.dumps(body).encode())}


def run_command(args, *, functions=(RESOLVER, RUNNER), files=3, **lambda_kwargs):
    """Run `idp-cli process --stack-name IDP --test-set set1 <args>`; return output."""
    fake_lambda = FakeLambda(**lambda_kwargs)
    fake_cfn = FakeCloudFormation(list(functions))
    real_client = boto3.client

    def client(service_name, *a, **kw):
        if service_name == "lambda":
            return fake_lambda
        if service_name == "cloudformation":
            return fake_cfn
        return real_client(service_name, *a, **kw)

    with mock_aws():
        s3 = real_client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        for i in range(files):
            s3.put_object(Bucket=BUCKET, Key=f"set1/input/doc{i}.pdf", Body=b"%PDF")
        with (
            patch("boto3.client", side_effect=client),
            patch(
                "idp_sdk.client.IDPClient._get_stack_resources",
                return_value=dict(RESOURCES),
            ),
        ):
            result = CliRunner().invoke(
                cli,
                ["process", "--stack-name", STACK, "--test-set", "set1", *args],
            )
    return result, fake_lambda


@pytest.mark.unit
def test_a_test_run_start_prints_its_whole_output():
    result, fake = run_command(["--number-of-files", "2", "--context", "nightly"])
    assert result.exit_code == 0, result.output
    assert result.output == (
        "Auto-detecting test set: set1\n"
        "✓ Test set auto-detection completed\n"
        "Starting test run for test set: set1\n"
        "Limiting to 2 files\n"
        "✓ Test run started: run-1\n"
        "\n"
        "Batch ID: run-1\n"
        "Documents queued: 2\n"
        "\n" + TEST_RESULT_HINT
    )
    assert fake.payloads[1] == (
        RUNNER,
        {
            "arguments": {
                "input": {"testSetId": "set1", "context": "nightly", "numberOfFiles": 2}
            }
        },
    )


@pytest.mark.unit
def test_a_missing_resolver_is_a_warning_and_the_run_still_starts():
    result, _ = run_command([], functions=(RUNNER,))
    assert result.exit_code == 0, result.output
    assert result.output == (
        "Warning: TestSetResolverFunction not found, skipping auto-detection\n"
        "Starting test run for test set: set1\n"
        "✓ Test run started: run-1\n"
        "\n"
        "Batch ID: run-1\n"
        "Documents queued: 2\n"
        "\n" + TEST_RESULT_HINT
    )


@pytest.mark.unit
def test_a_failing_resolver_is_a_warning_naming_its_error():
    result, _ = run_command(
        [], resolver={"errorMessage": "no table", "errorType": "KeyError"}
    )
    assert result.exit_code == 0, result.output
    assert result.output.startswith(
        "Auto-detecting test set: set1\n"
        "Warning: Test set resolver failed (KeyError): no table\n"
        "Starting test run for test set: set1\n"
    )


@pytest.mark.unit
def test_a_runner_error_is_the_commands_error():
    result, _ = run_command(
        [], runner={"errorMessage": "Config version v9 does not exist"}
    )
    assert result.exit_code == 1
    assert result.output == (
        "Auto-detecting test set: set1\n"
        "✓ Test set auto-detection completed\n"
        "Starting test run for test set: set1\n"
        "✗ Error: Test runner execution failed (Unknown): Config version v9 does "
        "not exist\n"
    )


@pytest.mark.unit
def test_a_missing_runner_is_the_commands_error():
    result, _ = run_command([], functions=(RESOLVER,))
    assert result.exit_code == 1
    assert result.output.endswith(
        "✓ Test set auto-detection completed\n"
        "✗ Error: TestRunnerFunction not found for stack IDP\n"
    )


@pytest.mark.unit
def test_a_non_200_runner_status_is_the_commands_error():
    result, _ = run_command([], runner_status=429, runner={"ok": True})
    assert result.exit_code == 1
    assert result.output.endswith(
        "Starting test run for test set: set1\n"
        "✗ Error: Test runner invocation failed with status 429\n"
    )


@pytest.mark.unit
def test_the_config_pin_reaches_the_runner_through_the_sdk():
    """`--config-profile` and `--config-revision` arrive in the runner's payload, with
    the revision as an integer, through the real CLI and SDK in between."""
    result, fake = run_command(["--config-profile", "v2", "--config-revision", "7"])
    assert result.exit_code == 0, result.output
    sent = fake.payloads[1][1]["arguments"]["input"]
    assert sent == {"testSetId": "set1", "configVersion": "v2", "configRevision": 7}
    assert isinstance(sent["configRevision"], int)


@pytest.mark.unit
def test_the_cli_carries_no_copy_of_the_sdks_test_run_start():
    """Starting a test run lives in the SDK only (CLI -> SDK -> idp_common)."""
    import idp_cli.cli as module

    for name in (
        "_process_test_set",
        "_invoke_test_runner",
        "_get_test_set_document_ids",
    ):
        assert not hasattr(module, name), name


@pytest.mark.unit
@pytest.mark.parametrize("event", sorted(TEST_SET_PROGRESS_EVENTS))
def test_every_event_the_sdk_reports_is_printed(event, capsys):
    """An event the SDK adds and this command does not print would hide a warning."""
    from idp_cli.cli import _print_test_set_progress

    details = {key: "x" for key in TEST_SET_PROGRESS_EVENTS[event]}
    _print_test_set_progress(event, details)
    assert capsys.readouterr().out.strip()


@pytest.mark.unit
def test_a_limit_of_zero_files_is_sent_without_a_limiting_line():
    """`--number-of-files 0` reaches the runner, which refuses it; the command does not
    claim a limit was applied."""
    result, fake = run_command(["--number-of-files", "0"])
    assert fake.payloads[1][1]["arguments"]["input"]["numberOfFiles"] == 0
    assert "Limiting to" not in result.output


@pytest.mark.unit
def test_an_empty_test_set_folder_prints_no_warning():
    result, _ = run_command([], files=0, runner={"testRunId": "run-1", "filesCount": 0})
    assert result.exit_code == 0, result.output
    assert "Warning" not in result.output
    assert "Documents queued: 0" in result.output


@pytest.mark.unit
def test_reported_text_is_printed_literally_not_as_markup():
    """A resolver error naming `[bold]` must reach the terminal as those characters."""
    result, _ = run_command(
        [], resolver={"errorMessage": "bad [bold]key[/bold]", "errorType": "KeyError"}
    )
    assert "Warning: Test set resolver failed (KeyError): bad [bold]key[/bold]" in (
        result.output
    )


@pytest.mark.unit
def test_the_resolver_wrapper_never_raises(capsys):
    """It runs after generate-manifest has uploaded the files, so a failure before
    the resolver is even reached (a client that cannot be built) is a warning too."""
    from idp_cli.cli import _invoke_test_set_resolver

    with patch("idp_sdk.IDPClient", side_effect=RuntimeError("no region")):
        assert _invoke_test_set_resolver(STACK, "set1", None) is None
    assert (
        "Warning: Could not auto-detect test set: no region" in capsys.readouterr().out
    )


@pytest.mark.unit
def test_a_resolver_run_for_no_named_test_set_names_none(capsys):
    from idp_cli.cli import _print_test_set_progress

    _print_test_set_progress("resolver_started", {"test_set": None})
    assert capsys.readouterr().out == "Auto-detecting test sets\n"
