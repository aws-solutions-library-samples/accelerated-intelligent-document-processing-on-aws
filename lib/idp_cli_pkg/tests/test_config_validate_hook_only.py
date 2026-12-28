# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``config-validate`` and ``config-upload`` refuse a hook-only profile with a Bedrock model (#2611).

A profile with ``model_routing.require_lambda_hook: true`` must send every model
call through a LambdaHook. ``config-validate`` reaches ``validate_config`` through
``idp_sdk``; ``config-upload`` runs the same validation first and, with
``--no-validate``, is still refused by ``ConfigurationManager`` on the write,
which these tests run for real against moto. With the setting off the same file is
accepted, as before.
"""

from __future__ import annotations

import logging
from unittest.mock import patch

import boto3
import pytest
import yaml
from click.testing import CliRunner
from moto import mock_aws

from idp_cli.cli import cli

pytestmark = pytest.mark.unit

BEDROCK = "us.anthropic.claude-sonnet-4-6"


def _write(tmp_path, require: bool):
    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "model_routing": {"require_lambda_hook": require},
                "extraction": {"mode": "advanced", "model": BEDROCK},
                "classes": [
                    {
                        "$id": "invoice",
                        "type": "object",
                        "x-aws-idp-document-type": "invoice",
                        "description": "An invoice",
                        "x-aws-idp-extraction-model": BEDROCK,
                        "properties": {"total": {"type": "string"}},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def _invoke(args):
    logging.disable(logging.CRITICAL)
    try:
        return CliRunner().invoke(cli, args)
    finally:
        logging.disable(logging.NOTSET)


def test_config_validate_refuses_naming_each_setting(tmp_path):
    result = _invoke(["config-validate", "--config-file", str(_write(tmp_path, True))])
    flat = " ".join(result.output.split())
    assert result.exit_code == 1, flat
    assert "Hook-only profile" in flat
    assert "extraction.model is" in flat
    assert "classes[invoice].x-aws-idp-extraction-model" in flat


def test_config_validate_with_the_setting_off_is_unchanged(tmp_path):
    result = _invoke(["config-validate", "--config-file", str(_write(tmp_path, False))])
    flat = " ".join(result.output.split())
    assert "Hook-only profile" not in flat
    assert result.exit_code == 0, flat


TABLE = "cli-hook-only-table"
BUCKET = "cli-hook-only-bucket"


@pytest.fixture
def stack(monkeypatch):
    for name in (
        "AWS_REGION",
        "AWS_DEFAULT_REGION",
        "CONFIGURATION_TABLE_NAME",
        "CONFIGURATION_BUCKET",
    ):
        monkeypatch.setenv(name, "set-so-teardown-restores-it")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", TABLE)
    monkeypatch.setenv("CONFIGURATION_BUCKET", BUCKET)
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
        with patch(
            "idp_sdk.operations.config.ConfigOperation._configure_config_env",
            return_value=TABLE,
        ):
            yield


@pytest.mark.parametrize("validate", [True, False])
def test_config_upload_refuses_with_or_without_validation(tmp_path, stack, validate):
    args = [
        "config-upload",
        "--stack-name",
        "s",
        "--config-file",
        str(_write(tmp_path, True)),
        "--config-version",
        "hooked",
    ]
    if not validate:
        args.append("--no-validate")
    result = _invoke(args)
    flat = " ".join(result.output.split())
    assert result.exit_code == 1, flat
    assert "extraction.model" in flat
    assert "hook-only" in flat.lower()


def test_config_upload_with_the_setting_off_saves(tmp_path, stack):
    result = _invoke(
        [
            "config-upload",
            "--stack-name",
            "s",
            "--config-file",
            str(_write(tmp_path, False)),
            "--config-version",
            "plain",
            "--no-validate",
        ]
    )
    flat = " ".join(result.output.split())
    assert result.exit_code == 0, flat
