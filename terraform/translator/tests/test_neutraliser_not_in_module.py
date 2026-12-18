# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The generated module holds no upgrade neutraliser, while its neighbours translate.

The neutraliser (``UpgradeNeutraliser``, its function and its log group) stops the
Deletes that a CloudFormation update sends a renamed custom resource's old handler.
Terraform sends none: a renamed custom resource is forgotten by a ``removed`` block
with ``lifecycle { destroy = false }``, and the module's functions carry no
``aws:cloudformation:stack-id`` tag for the neutraliser to find. So
``expand.load_template`` drops the three resources before translation.

These tests translate a small root template through the real command line, with the
three resources shaped as the root template declares them and a dependency on an
ordinary resource, and read the module written to disk: no file of it, no manifest
entry and no report entry names the neutraliser, and the ordinary resource and an
otherwise identical custom resource under another logical id are translated, which
shows that the drop is by identity rather than by shape.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from idp_tf.cli import main
from idp_tf.expand import CLOUDFORMATION_UPDATE_RESOURCES

REPO = Path(__file__).resolve().parents[3]

IMAGE = "123456789012.dkr.ecr.us-east-1.amazonaws.com/idp@sha256:" + "1234abcd" * 8


def _template(neutraliser: str) -> dict:
    """A root template whose neutraliser trio is named ``<neutraliser>...``."""
    fn, log = f"{neutraliser}Function", f"{neutraliser}FunctionLogGroup"
    return {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Parameters": {"AdminEmail": {"Type": "String"}},
        "Resources": {
            "WorkingBucket": {"Type": "AWS::S3::Bucket"},
            "HookRole": {
                "Type": "AWS::IAM::Role",
                "Properties": {
                    "AssumeRolePolicyDocument": {
                        "Version": "2012-10-17",
                        "Statement": [
                            {
                                "Effect": "Allow",
                                "Principal": {"Service": "lambda.amazonaws.com"},
                                "Action": "sts:AssumeRole",
                            }
                        ],
                    }
                },
            },
            log: {
                "Type": "AWS::Logs::LogGroup",
                "Properties": {"RetentionInDays": 7},
            },
            fn: {
                "Type": "AWS::Lambda::Function",
                "Properties": {
                    "PackageType": "Image",
                    "Code": {"ImageUri": IMAGE},
                    "Architectures": ["arm64"],
                    "Role": {"Fn::GetAtt": ["HookRole", "Arn"]},
                    "Timeout": 900,
                    "LoggingConfig": {"LogGroup": {"Ref": log}},
                },
            },
            neutraliser: {
                "Type": "Custom::IdpUpgradeNeutraliser",
                "DependsOn": ["WorkingBucket", fn],
                "Properties": {
                    "ServiceToken": {"Fn::GetAtt": [fn, "Arn"]},
                    "ReleaseVersion": "0.0.0",
                    "Targets": ["CustomerManagedKmsKeyCheckFunction"],
                },
            },
        },
    }


def _translate(tmp_path: Path, neutraliser: str) -> tuple[Path, str]:
    source = tmp_path / "template.yaml"
    source.write_text(yaml.safe_dump(_template(neutraliser)), encoding="utf-8")
    out = tmp_path / "m"
    assert main([str(source), "--offline", "--out", str(out)]) == 0
    text = "\n".join(
        p.read_text(encoding="utf-8")
        for p in sorted(out.rglob("*"))
        if p.is_file() and p.suffix in (".tf", ".json")
    )
    return out, text


def test_the_list_is_the_neutraliser_its_function_and_its_log_group():
    assert CLOUDFORMATION_UPDATE_RESOURCES == (
        "UpgradeNeutraliser",
        "UpgradeNeutraliserFunction",
        "UpgradeNeutraliserFunctionLogGroup",
    )


def test_the_module_holds_no_neutraliser(tmp_path):
    out, text = _translate(tmp_path, "UpgradeNeutraliser")
    assert "neutraliser" not in text.lower()
    report = json.loads((out / "translation-report.json").read_text())["resources"]
    assert set(report) == {"WorkingBucket", "HookRole"}
    manifest = json.loads((out / "idp-terraform.json").read_text())
    assert "neutraliser" not in json.dumps(manifest).lower()
    assert 'resource "aws_s3_bucket" "working_bucket"' in text


def test_the_same_resources_under_another_name_are_translated(tmp_path):
    """Control: the fixture's trio translates when it is not the neutraliser, so
    the test above is not passing because nothing of that shape is ever emitted."""
    out, text = _translate(tmp_path, "OtherHook")
    report = json.loads((out / "translation-report.json").read_text())["resources"]
    assert {"OtherHook", "OtherHookFunction", "OtherHookFunctionLogGroup"} <= set(
        report
    )
    assert 'resource "aws_lambda_invocation" "other_hook"' in text
    assert 'resource "aws_lambda_function" "other_hook_function"' in text


@pytest.mark.parametrize("variant", [None, "headless", "govcloud"])
def test_no_variant_of_the_main_module_holds_it(variant, tmp_path):
    args = [str(REPO / "template.yaml"), "--offline", "--out", str(tmp_path / "m")]
    if variant:
        args += ["--variant", variant]
    assert main(args) == 0
    for path in (tmp_path / "m").rglob("*.tf"):
        assert "upgrade_neutraliser" not in path.read_text(encoding="utf-8"), path
