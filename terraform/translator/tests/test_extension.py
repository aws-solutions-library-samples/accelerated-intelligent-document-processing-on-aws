# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Extension templates translate with HostValueSource fixed to ssm (``--extension``).

Covers the pre-pass (``idp_tf.extension.prepare``), the Parameter Store dynamic
references (``Translator.ssm_parameter``), the HTTP API mappers, and every in-tree
extension translated end to end: no export, no unresolved ``{{resolve:`` text, one
data source per host value the extension declares, and no label stack.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from idp_tf import extension
from idp_tf.awscc_schema import AwsccSchema
from idp_tf.cli import VENDORED_SCHEMA, extension_templates, main
from idp_tf.expand import expand, load_template
from idp_tf.translate import TranslationError, Translator

REPO = Path(__file__).resolve().parents[3]
EXTENSIONS = extension_templates(REPO)


def _pair(name: str) -> dict:
    return {
        "Fn::If": [
            "HostValuesFromSsm",
            {"Fn::Sub": "{{resolve:ssm:/idp/${MainStackName}/" + name + "}}"},
            {"Fn::ImportValue": {"Fn::Sub": "${MainStackName}-" + name}},
        ]
    }


def _template(resources: dict, **extra) -> dict:
    return {
        "Parameters": {
            "MainStackName": {"Type": "String"},
            "HostValueSource": {
                "Type": "String",
                "Default": "exports",
                "AllowedValues": ["exports", "ssm"],
            },
        },
        "Conditions": {
            "HostValuesFromSsm": {"Fn::Equals": [{"Ref": "HostValueSource"}, "ssm"]},
            **extra.pop("conditions", {}),
        },
        "Resources": resources,
        **extra,
    }


def _queue(**props) -> dict:
    return {"Type": "AWS::SQS::Queue", "Properties": props}


# ------------------------------------------------------------------ prepare
def test_the_contract_names_are_the_feature_sdks():
    from idp_feature_sdk import host_values

    assert extension.SOURCE_PARAMETER == host_values.SOURCE_PARAMETER
    assert extension.SOURCE_SSM == host_values.SOURCE_SSM
    assert extension.CONDITION == host_values.CONDITION


def test_the_pair_folds_to_its_parameter_store_branch():
    out = extension.prepare(
        _template(
            {"Q": _queue(KmsMasterKeyId=_pair("CustomerManagedEncryptionKeyArn"))}
        )
    )
    assert "HostValueSource" not in out["Parameters"]
    assert "Conditions" not in out
    assert out["Resources"]["Q"]["Properties"]["KmsMasterKeyId"] == {
        "Fn::Sub": "{{resolve:ssm:/idp/${MainStackName}/CustomerManagedEncryptionKeyArn}}"
    }


def test_a_condition_built_on_the_source_folds_and_others_stay():
    out = extension.prepare(
        _template(
            {
                "OnExports": {**_queue(), "Condition": "FromExports"},
                "OnSsm": {**_queue(), "Condition": "HostValuesFromSsm"},
                "Other": {**_queue(), "Condition": "HasBoundary"},
            },
            conditions={
                "FromExports": {"Fn::Not": [{"Condition": "HostValuesFromSsm"}]},
                "HasBoundary": {"Fn::Not": [{"Fn::Equals": [{"Ref": "B"}, ""]}]},
                "Both": {
                    "Fn::And": [
                        {"Condition": "HasBoundary"},
                        {"Condition": "FromExports"},
                    ]
                },
                "Either": {
                    "Fn::Or": [
                        {"Condition": "HasBoundary"},
                        {"Condition": "HostValuesFromSsm"},
                    ]
                },
            },
        )
    )
    assert set(out["Resources"]) == {"OnSsm", "Other"}
    assert "Condition" not in out["Resources"]["OnSsm"]
    assert out["Resources"]["Other"]["Condition"] == "HasBoundary"
    # Both is false (one side is), Either is true: both fold away; HasBoundary,
    # which reads a parameter, stays.
    assert set(out["Conditions"]) == {"HasBoundary"}


def test_a_condition_that_still_names_a_folded_one_reads_a_constant():
    out = extension.prepare(
        _template(
            {"Q": {**_queue(), "Condition": "Mixed"}},
            conditions={
                "Mixed": {
                    "Fn::And": [
                        {"Fn::Equals": [{"Ref": "B"}, "x"]},
                        {"Condition": "HostValuesFromSsm"},
                    ]
                }
            },
        )
    )
    assert out["Conditions"]["Mixed"]["Fn::And"][1] == {"Fn::Equals": ["true", "true"]}


def test_the_neutraliser_and_every_dependency_on_it_are_left_out():
    out = extension.prepare(
        _template(
            {
                "UpgradeNeutraliserRole": {"Type": "AWS::IAM::Role", "Properties": {}},
                "A": {**_queue(), "DependsOn": "UpgradeNeutraliser"},
                "B": {**_queue(), "DependsOn": ["UpgradeNeutraliser", "A"]},
            }
        )
    )
    assert set(out["Resources"]) == {"A", "B"}
    assert "DependsOn" not in out["Resources"]["A"]
    assert out["Resources"]["B"]["DependsOn"] == ["A"]


def test_globals_and_outputs_fold_too():
    out = extension.prepare(
        _template(
            {"Q": _queue()},
            Globals={"Function": {"Environment": {"Variables": {"T": _pair("X")}}}},
            Outputs={
                "Kept": {"Value": _pair("Y")},
                "Gone": {"Value": "z", "Condition": "Never"},
            },
            conditions={"Never": {"Fn::Not": [{"Condition": "HostValuesFromSsm"}]}},
        )
    )
    assert "Fn::If" not in json.dumps(out["Globals"])
    assert set(out["Outputs"]) == {"Kept"}


@pytest.mark.parametrize(
    "parameters, fragment",
    [
        ({}, "declares no HostValueSource"),
        (
            {"HostValueSource": {"Type": "String", "AllowedValues": ["exports"]}},
            "does not allow 'ssm'",
        ),
    ],
)
def test_a_template_outside_the_contract_is_refused(parameters, fragment):
    with pytest.raises(extension.ExtensionError, match=fragment):
        extension.prepare({"Parameters": parameters, "Resources": {}})


def test_a_wrong_condition_is_refused():
    t = _template({})
    t["Conditions"]["HostValuesFromSsm"] = {"Fn::Equals": ["a", "b"]}
    with pytest.raises(extension.ExtensionError, match="does not evaluate to true"):
        extension.prepare(t)


def test_an_import_outside_the_pair_is_refused_naming_where():
    t = _template({"Q": _queue(QueueName={"Fn::ImportValue": "Host-QueueName"})})
    with pytest.raises(extension.ExtensionError, match=r"Resources\.Q\.Properties"):
        extension.prepare(t)


# ------------------------------------------------- Parameter Store references
def _translate(template: dict) -> dict[str, str]:
    tr = Translator(expand(template), AwsccSchema(VENDORED_SCHEMA))
    return tr.render()


def test_a_parameter_store_reference_is_a_data_source():
    files = _translate(
        extension.prepare(_template({"Q": _queue(QueueName=_pair("QueueName"))}))
    )
    assert (
        "data.aws_ssm_parameter.ssm_idp_queue_name.insecure_value" in files["main.tf"]
    )
    assert files["ssm_parameters.tf"] == (
        'data "aws_ssm_parameter" "ssm_idp_queue_name" {\n'
        '  name = "/idp/${var.main_stack_name}/QueueName"\n'
        "}\n"
    )
    assert "resolve:" not in "".join(files.values())


def test_a_literal_parameter_store_reference_is_a_data_source_too():
    files = _translate({"Resources": {"Q": _queue(QueueName="{{resolve:ssm:/a/b}}")}})
    assert 'name = "/a/b"' in files["ssm_parameters.tf"]


def test_one_name_read_twice_is_one_data_source():
    files = _translate(
        extension.prepare(
            _template(
                {"A": _queue(QueueName=_pair("N")), "B": _queue(QueueName=_pair("N"))}
            )
        )
    )
    assert files["ssm_parameters.tf"].count("data ") == 1


@pytest.mark.parametrize(
    "value",
    [
        "prefix-{{resolve:ssm:/a/b}}",
        "{{resolve:ssm:/a/b:3}}",
        "{{resolve:ssm-secure:/a/b}}",
        "{{resolve:secretsmanager:s:SecretString:k}}",
    ],
)
def test_any_other_dynamic_reference_is_refused(value):
    with pytest.raises(TranslationError, match="unsupported dynamic reference"):
        _translate({"Resources": {"Q": _queue(QueueName=value)}})


# ------------------------------------------------------------ every extension
def test_the_extension_list_is_derived_and_not_empty():
    """Non-vacuity, and the reach of the derivation: a directory with feature.yaml."""
    assert "feature-platform/sample-feature/template.yaml" in EXTENSIONS
    assert not any("main-stack-extensions" in t for t in EXTENSIONS)
    assert len(EXTENSIONS) == len(
        list((REPO / "feature-platform").glob("*/feature.yaml"))
    )


def _registered_host_values(template: Path) -> set[str]:
    resources = load_template(template)["Resources"]
    return {
        name
        for res in resources.values()
        if isinstance(res, dict)
        for name in (res.get("Properties") or {}).get("HostValues") or []
    }


@pytest.mark.parametrize("template", EXTENSIONS)
def test_every_extension_translates_reading_parameter_store_only(template, tmp_path):
    out = tmp_path / "m"
    assert (
        main([str(REPO / template), "--offline", "--extension", "--out", str(out)]) == 0
    )
    hcl = "".join(p.read_text() for p in out.rglob("*.tf"))
    assert "ImportValue" not in hcl and "resolve:" not in hcl
    assert "aws_cloudformation_stack" not in hcl, "an extension module has no label"
    read = set(
        re.findall(
            r'name = "/idp/\$\{var\.main_stack_name\}/(\w+)"',
            (out / "ssm_parameters.tf").read_text(),
        )
    )
    from idp_feature_sdk.host_values import HOST_VALUE_NAMES

    assert read and read <= set(HOST_VALUE_NAMES)
    # What the module reads is what the extension tells the host it reads.
    assert read == _registered_host_values(REPO / template)
    manifest = json.loads((out / "idp-terraform.json").read_text())
    assert manifest["extension"] is True
    assert "HostValueSource" not in manifest["parameters"]
    assert {"MainStackName", "FeatureBucket"} <= set(manifest["parameters"])
    assert "UpgradeNeutraliser" not in {r["logicalId"] for r in manifest["resources"]}
    assert not list(out.rglob("removed.tf")), "an extension forgets nothing"


def test_an_extension_module_forgets_no_awscc_address(tmp_path):
    """The main module forgets the old awscc address of every resource it adopts
    (``cli.tree_adopted_awscc``); an extension module has no earlier release that
    used awscc, so it writes no ``removed`` block for one, although its manifest
    lists adoptions for the adoptable types it holds (here a queue)."""
    t = tmp_path / "template.json"
    t.write_text(json.dumps(_template({"Q": _queue(QueueName="q")})))
    out = tmp_path / "m"
    assert main([str(t), "--offline", "--extension", "--out", str(out)]) == 0
    manifest = json.loads((out / "idp-terraform.json").read_text())
    assert [e["from"] for e in manifest["adoptions"]] == ["awscc_sqs_queue.q"]
    assert not list(out.rglob("removed.tf"))


def test_an_unsupported_resource_type_refuses_naming_the_resource(tmp_path, capsys):
    t = tmp_path / "template.yaml"
    source = (REPO / "feature-platform/sample-feature/template.yaml").read_text()
    assert source.count("\nResources:\n") == 1
    t.write_text(
        source.replace(
            "\nResources:\n",
            "\nResources:\n  Strays:\n    Type: AWS::Logs::MetricFilter\n"
            "    Properties:\n      LogGroupName: g\n      FilterPattern: x\n"
            "      MetricTransformations: []\n",
        ),
        encoding="utf-8",
    )
    assert main([str(t), "--offline", "--extension", "--out", str(tmp_path / "m")]) == 1
    err = capsys.readouterr().err
    assert "Strays" in err and "AWS::Logs::MetricFilter" in err
    assert not (tmp_path / "m" / "idp-terraform.json").exists()


def test_the_main_template_is_not_an_extension(tmp_path, capsys):
    assert (
        main(
            [
                str(REPO / "feature-platform/main-stack-extensions/template.yaml"),
                "--offline",
                "--extension",
                "--out",
                str(tmp_path / "m"),
            ]
        )
        == 1
    )
    assert "declares no HostValueSource" in capsys.readouterr().err


def test_extension_takes_no_label(tmp_path):
    with pytest.raises(SystemExit):
        main(
            [
                str(REPO / EXTENSIONS[0]),
                "--extension",
                "--label-template",
                str(REPO / EXTENSIONS[0]),
                "--out",
                str(tmp_path),
            ]
        )


# --------------------------------------------------------------- HTTP API
def _http_api_files(**body_extra) -> dict[str, str]:
    body = {
        "openapi": "3.0.1",
        "info": {"title": {"Ref": "AWS::StackName"}, "version": "1.0"},
        "paths": {},
        **body_extra,
    }
    return _translate(
        {
            "Resources": {
                "Api": {"Type": "AWS::ApiGatewayV2::Api", "Properties": {"Body": body}},
                "Stage": {
                    "Type": "AWS::ApiGatewayV2::Stage",
                    "Properties": {
                        "ApiId": {"Ref": "Api"},
                        "StageName": "$default",
                        "AutoDeploy": True,
                        "Tags": {"httpapi:createdBy": "SAM"},
                    },
                },
            },
            "Outputs": {"E": {"Value": {"Fn::GetAtt": ["Api", "ApiEndpoint"]}}},
        }
    )


def test_an_http_api_is_named_by_its_title_and_carries_its_body_cors_and_tags():
    files = _http_api_files(
        **{
            "x-amazon-apigateway-cors": {"allowOrigins": ["*"], "maxAge": 600},
            "tags": [{"name": "k", "x-amazon-apigateway-tag-value": "v"}],
        }
    )
    main_tf = files["main.tf"]
    assert 'resource "aws_apigatewayv2_api" "api"' in main_tf
    assert re.search(r"\bname\s+= var\.stack_name", main_tf)
    assert re.search(r'protocol_type\s+= "HTTP"', main_tf)
    assert re.search(r'\bversion\s+= "1.0"', main_tf)
    assert "body = jsonencode(" in main_tf
    assert re.search(
        r'cors_configuration \{\s+allow_origins = \["\*"\]\s+max_age\s+= 600', main_tf
    )
    assert '"k" = "v"' in main_tf
    assert "api_id = aws_apigatewayv2_api.api.id" in main_tf
    assert "aws_apigatewayv2_api.api.api_endpoint" in files["outputs.tf"]


def test_an_http_api_body_carries_the_providers_default_tags():
    """The provider tags the API only at CreateApi and then re-imports the body,
    which leaves the body's tags alone: without the default tags in the body, an
    API the first apply created lacks the runner's idp:extension-runner tag and
    the next plan adds it."""
    files = _http_api_files(
        tags=[{"name": "k", "x-amazon-apigateway-tag-value": "v"}],
    )
    main_tf = files["main.tf"]
    assert 'data "aws_default_tags" "api" {}' in main_tf
    body = main_tf[main_tf.index("body = jsonencode(merge(") :]
    body = body[
        : body.index("cors_configuration") if "cors_configuration" in body else None
    ]
    assert "for k, v in data.aws_default_tags.api.tags" in body
    assert '"x-amazon-apigateway-tag-value" = v' in body
    # A default tag the body already names is not given twice.
    assert 'if !contains(["k"], k)' in body


@pytest.mark.parametrize(
    "body_extra, fragment",
    [
        ({"x-amazon-apigateway-cors": {"allowEverything": True}}, "not supported"),
        ({"openapi": None, "swagger": "2.0"}, None),
    ],
)
def test_an_http_api_body_the_mapper_does_not_know_is_refused(body_extra, fragment):
    body_extra = {k: v for k, v in body_extra.items() if v is not None}
    if "swagger" in body_extra:
        with pytest.raises(TranslationError, match="not an OpenAPI 3"):
            _translate(
                {
                    "Resources": {
                        "Api": {
                            "Type": "AWS::ApiGatewayV2::Api",
                            "Properties": {"Body": {"swagger": "2.0", "info": {}}},
                        }
                    }
                }
            )
        return
    with pytest.raises(TranslationError, match=fragment):
        _http_api_files(**body_extra)


def test_an_http_api_without_a_body_is_refused():
    with pytest.raises(TranslationError):
        _translate(
            {
                "Resources": {
                    "Api": {
                        "Type": "AWS::ApiGatewayV2::Api",
                        "Properties": {"Name": "n", "ProtocolType": "HTTP"},
                    }
                }
            }
        )


# ------------------------------------------------------ state machine Join
def test_a_definition_joined_from_literal_lines_is_literal_text():
    files = _translate(
        {
            "Resources": {
                "R": {
                    "Type": "AWS::IAM::Role",
                    "Properties": {"AssumeRolePolicyDocument": {"Statement": []}},
                },
                "F": {
                    "Type": "AWS::StepFunctions::StateMachine",
                    "Properties": {
                        "RoleArn": {"Fn::GetAtt": ["R", "Arn"]},
                        "DefinitionSubstitutions": {
                            "Arn": {"Fn::GetAtt": ["R", "Arn"]}
                        },
                        "DefinitionString": {
                            "Fn::Join": [
                                "\n",
                                [
                                    '{"StartAt": "A",',
                                    '"States": {"A": {"Resource": "${Arn}"}}}',
                                ],
                            ]
                        },
                    },
                },
            }
        }
    )
    assert "aws_iam_role.r.arn" in files["main.tf"]
    assert "${Arn}" not in files["main.tf"]


@pytest.mark.parametrize(
    "definition",
    [
        {
            "Definition": {
                "StartAt": "A",
                "States": {"A": {"Type": "Pass", "Comment": "{{resolve:ssm:/a/b}}"}},
            }
        },
        {
            "DefinitionString": {
                "Fn::Join": [
                    "\n",
                    ['{"StartAt": "A",', '"Comment": "{{resolve:ssm:/a/b}}"}'],
                ]
            }
        },
    ],
)
def test_a_dynamic_reference_inside_a_state_machine_definition_is_refused(definition):
    """The mapper builds the definition text itself, past expr()'s check."""
    with pytest.raises(TranslationError, match="left as literal text"):
        _translate(
            {
                "Resources": {
                    "R": {
                        "Type": "AWS::IAM::Role",
                        "Properties": {"AssumeRolePolicyDocument": {"Statement": []}},
                    },
                    "F": {
                        "Type": "AWS::StepFunctions::StateMachine",
                        "Properties": {
                            "RoleArn": {"Fn::GetAtt": ["R", "Arn"]},
                            **definition,
                        },
                    },
                }
            }
        )


def _http_api_templates() -> list[str]:
    return [
        t
        for t in EXTENSIONS
        if any(
            isinstance(r, dict) and r.get("Type") == "AWS::Serverless::HttpApi"
            for r in load_template(REPO / t)["Resources"].values()
        )
    ]


def test_the_http_api_extension_list_is_not_empty():
    assert len(_http_api_templates()) >= 6


@pytest.mark.parametrize("template", _http_api_templates())
def test_every_extension_http_api_stage_writes_an_access_log(template, tmp_path):
    """Every extension HTTP API's stage logs its requests to a log group of the
    template's own, encrypted with the host's key and with a retention, and the
    Terraform module carries the same setting on its stage."""
    resources = load_template(REPO / template)["Resources"]
    for lid, res in resources.items():
        if res.get("Type") != "AWS::Serverless::HttpApi":
            continue
        settings = (res.get("Properties") or {}).get("AccessLogSettings")
        assert settings, f"{template}: {lid} sets no AccessLogSettings"
        dest = settings["DestinationArn"]["Fn::GetAtt"]
        name, attr = dest.split(".", 1) if isinstance(dest, str) else dest
        assert attr == "Arn"
        group = resources[name]
        assert group["Type"] == "AWS::Logs::LogGroup"
        props = group["Properties"]
        assert props.get("RetentionInDays"), f"{template}: {name} has no retention"
        kms = props.get("KmsKeyId")
        assert kms == _pair("CustomerManagedEncryptionKeyArn"), kms
        assert "$context.requestId" in settings["Format"]

    out = tmp_path / "m"
    assert (
        main([str(REPO / template), "--offline", "--extension", "--out", str(out)]) == 0
    )
    hcl = (out / "main.tf").read_text()
    stages = re.findall(
        r'resource "aws_apigatewayv2_stage" "\w+" \{\n(.*?)\n\}\n', hcl, re.S
    )
    assert stages
    for body in stages:
        m = re.search(
            r"access_log_settings \{\s*destination_arn\s*=\s*"
            r"aws_cloudwatch_log_group\.(\w+)\.arn\n",
            body,
        )
        assert m, body
        group = re.search(
            rf'resource "aws_cloudwatch_log_group" "{m.group(1)}" \{{\n(.*?)\n\}}\n',
            hcl,
            re.S,
        )
        assert group, m.group(1)
        assert "kms_key_id" in group.group(1)
        assert "retention_in_days" in group.group(1)


def _bridge_logging(out: Path) -> str | None:
    """The bridge's aws_s3_bucket_logging block in the module at ``out``."""
    m = re.search(
        r'resource "aws_s3_bucket_logging" "cfn_bridge" \{\n(.*?)\n\}\n',
        (out / "bridge.tf").read_text(),
        re.S,
    )
    return m.group(1) if m else None


@pytest.mark.parametrize("template", EXTENSIONS)
def test_every_extension_bridge_bucket_logs_somewhere(template, tmp_path):
    """The bridge bucket logs where the template's buckets do, and in a template
    whose buckets log nowhere (or that has none) to the host's logging bucket:
    a root variable, null by default, that the installer sets from the host value
    LoggingBucketName, named in the manifest. The logging then has a count, so a
    host that does not publish the value (null) leaves the bucket unlogged."""
    out = tmp_path / "m"
    assert (
        main([str(REPO / template), "--offline", "--extension", "--out", str(out)]) == 0
    )
    manifest = json.loads((out / "idp-terraform.json").read_text())
    logging = _bridge_logging(out)
    assert logging is not None, f"{template}: the bridge bucket logs nowhere"
    variables = (out / "variables.tf").read_text()
    own = any(
        "LoggingConfiguration" in (r.get("Properties") or {})
        for r in load_template(REPO / template)["Resources"].values()
        if isinstance(r, dict) and r.get("Type") == "AWS::S3::Bucket"
    )
    if own:
        assert manifest["bridgeAccessLogBucketVariable"] is None
        assert "count" not in logging
        assert 'variable "cfn_bridge_access_log_bucket"' not in variables
    else:
        assert manifest["bridgeAccessLogBucketVariable"] == (
            "cfn_bridge_access_log_bucket"
        )
        assert "target_bucket = var.cfn_bridge_access_log_bucket" in logging
        assert re.search(
            r"count\s*=\s*var\.cfn_bridge_access_log_bucket == null \? 0 : "
            r'\(var\.cfn_bridge_access_log_bucket == "" \? 0 : 1\)',
            logging,
        ), logging
        block = re.search(
            r'variable "cfn_bridge_access_log_bucket" \{\n(.*?)\n\}\n', variables, re.S
        )
        assert block and re.search(r"default\s*=\s*null", block.group(1))


def test_most_extensions_read_the_hosts_logging_bucket():
    """Only pii-anonymizer has buckets of its own that log; every other in-tree
    extension's bridge depends on the host value."""
    own = [
        t
        for t in EXTENSIONS
        if any(
            "LoggingConfiguration" in (r.get("Properties") or {})
            for r in load_template(REPO / t)["Resources"].values()
            if isinstance(r, dict) and r.get("Type") == "AWS::S3::Bucket"
        )
    ]
    assert own == ["feature-platform/pii-anonymizer/template.yaml"]


def test_the_main_module_declares_no_host_logging_variable(tmp_path):
    """The main template's bridge logs to its own logging bucket; the root
    variable is an extension module's only."""
    t = tmp_path / "template.json"
    t.write_text(json.dumps(_template({"Q": _queue(QueueName="q")})))
    tr = Translator(expand(json.loads(t.read_text())), AwsccSchema(VENDORED_SCHEMA))
    tr.render()
    assert tr.bridge_access_log_bucket() is None
    assert not tr.bridge_access_log_optional()
    assert tr.bridge_access_log_variable() is None


def test_an_extension_without_custom_resources_declares_no_host_logging_variable(
    tmp_path,
):
    """With no custom resource there is no bridge, so the module neither declares
    the host logging variable nor names one in its manifest: no input exists that
    nothing reads."""
    t = tmp_path / "template.json"
    t.write_text(json.dumps(_template({"Q": _queue(QueueName="q")})))
    out = tmp_path / "m"
    assert main([str(t), "--offline", "--extension", "--out", str(out)]) == 0
    assert not (out / "bridge.tf").exists()
    assert "cfn_bridge_access_log_bucket" not in (out / "variables.tf").read_text()
    manifest = json.loads((out / "idp-terraform.json").read_text())
    assert manifest["bridgeAccessLogBucketVariable"] is None
