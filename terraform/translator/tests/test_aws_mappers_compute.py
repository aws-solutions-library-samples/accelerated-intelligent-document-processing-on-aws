"""The compute family's hashicorp/aws mappings (idp_tf.aws_mappers_compute).

Each test translates a small template in ``aws`` mode against the vendored awscc
schema, so the types count as adopted from awscc, as they are for every
deployment of an earlier release.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from idp_tf import aws_mappers_compute as compute
from idp_tf import completeness, mapper_registry
from idp_tf.awscc_schema import AwsccSchema
from idp_tf.expand import OFFLINE_BUCKET
from idp_tf.hclfmt import format_hcl
from idp_tf.translate import TranslationError, Translator

SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "awscc.json"


@pytest.fixture(scope="module")
def schema() -> AwsccSchema:
    return AwsccSchema(SCHEMA)


FUNCTION = {
    "Type": "AWS::Lambda::Function",
    "Properties": {
        "Role": {"Ref": "RoleArn"},
        "Handler": "index.handler",
        "Runtime": "python3.12",
        "Code": {"S3Bucket": "code-bucket", "S3Key": "fn.zip"},
    },
}


def template(resources: dict[str, Any], outputs: dict[str, Any] | None = None):
    t: dict[str, Any] = {
        "Parameters": {
            "RoleArn": {"Type": "String"},
            "SubnetId": {"Type": "String"},
            "VpcId": {"Type": "String"},
            "AmiId": {"Type": "String"},
            "ProfileArn": {"Type": "String"},
            "QueueArn": {"Type": "String"},
            "LogGroupArn": {"Type": "String"},
            "Timeout": {"Type": "Number"},
            "Deploy": {"Type": "String"},
        },
        "Conditions": {"DoDeploy": {"Fn::Equals": [{"Ref": "Deploy"}, "yes"]}},
        "Resources": resources,
    }
    if outputs:
        t["Outputs"] = {k: {"Value": v} for k, v in outputs.items()}
    return t


def translate(schema: AwsccSchema, t: dict[str, Any]) -> tuple[Translator, dict]:
    tr = Translator(t, schema, mode="aws")
    # Laid out as the CLI writes it (terraform fmt's alignment).
    files = {k: unalign(format_hcl(v)) for k, v in tr.render().items()}
    return tr, files


def unalign(text: str) -> str:
    """terraform fmt's alignment of ``=`` taken out, so an assertion names an
    argument and its value without depending on its neighbours' lengths."""
    return re.sub(r"(\S) {2,}= ", r"\1 = ", text)


def block(text: str, header: str) -> str:
    """The resource block whose header line starts with ``header``."""
    start = text.index(header)
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    raise AssertionError(header)


def adoptions(tr: Translator, lid: str) -> list[tuple[str, str]]:
    plan = tr.plans[lid]
    assert mapper_registry.needs_adoption(tr, plan)
    return mapper_registry.adoption_targets(tr, plan)


def assert_complete(tr: Translator) -> None:
    """Every value the template sets appears in the HCL it became."""
    missing, _ = completeness.check(tr)
    assert not missing, [m.describe() for m in missing]


# ------------------------------------------------------------ alias / version
def dmn_template(**version_props) -> dict[str, Any]:
    return template(
        {
            "Engine": FUNCTION,
            "EngineVersion": {
                "Type": "AWS::Lambda::Version",
                "Properties": {
                    "FunctionName": {"Ref": "Engine"},
                    "Description": {"Fn::Sub": "engine ${Deploy}"},
                    **version_props,
                },
            },
            "EngineAlias": {
                "Type": "AWS::Lambda::Alias",
                "Properties": {
                    "FunctionName": {"Ref": "Engine"},
                    "FunctionVersion": {"Fn::GetAtt": ["EngineVersion", "Version"]},
                    "Name": "live",
                },
            },
        },
        outputs={
            "AliasArn": {"Ref": "EngineAlias"},
            "VersionArn": {"Ref": "EngineVersion"},
            "VersionNumber": {"Fn::GetAtt": ["EngineVersion", "Version"]},
        },
    )


def test_version_carries_the_functions_published_version(schema):
    tr, files = translate(schema, dmn_template())
    main = files["main.tf"]
    version = block(main, 'resource "terraform_data" "engine_version"')
    assert "arn = aws_lambda_function.engine.qualified_arn" in version
    assert "version = aws_lambda_function.engine.version" in version
    assert 'description = "engine ${var.deploy}"' in version
    alias = block(main, 'resource "aws_lambda_alias" "engine_alias"')
    assert "function_name = aws_lambda_function.engine.function_name" in alias
    assert "function_version = terraform_data.engine_version.output.version" in alias
    assert 'name = "live"' in alias
    outputs = files["outputs.tf"]
    assert "aws_lambda_alias.engine_alias.arn" in outputs
    assert "terraform_data.engine_version.output.arn" in outputs
    assert "terraform_data.engine_version.output.version" in outputs
    assert_complete(tr)


def test_version_is_forgotten_and_the_alias_imported(schema):
    tr, _ = translate(schema, dmn_template())
    assert adoptions(tr, "EngineVersion") == []
    assert adoptions(tr, "EngineAlias") == [
        ("aws_lambda_alias.engine_alias", "{function_name}/{name}")
    ]


def test_a_function_a_version_names_publishes(schema):
    # hashicorp/aws has no version resource: the function publishes it, so the
    # alias moves to each new version as CloudFormation's does.
    tr, files = translate(schema, dmn_template())
    function = block(files["main.tf"], 'resource "aws_lambda_function" "engine"')
    assert "publish = true" in function
    assert compute.published_functions(tr) == {"Engine"}
    # Only that function: any other publishes a version on every change.
    assert files["main.tf"].count("\n  publish = true\n") == 1


def test_version_refuses_what_it_does_not_map(schema):
    with pytest.raises(TranslationError, match="CodeSha256"):
        translate(schema, dmn_template(CodeSha256="abc"))
    t = dmn_template()
    t["Resources"]["EngineVersion"]["Properties"]["FunctionName"] = "some-function"
    with pytest.raises(TranslationError, match="Ref to a function"):
        translate(schema, t)
    t = dmn_template()
    t["Resources"]["EngineAlias"]["Properties"]["RoutingConfig"] = {}
    with pytest.raises(TranslationError, match="RoutingConfig"):
        translate(schema, t)


# ------------------------------------------------------- event invoke config
def invoke_config(destination_config: Any) -> dict[str, Any]:
    props: dict[str, Any] = {
        "FunctionName": {"Ref": "Fn"},
        "Qualifier": "$LATEST",
        "MaximumEventAgeInSeconds": 3600,
        "MaximumRetryAttempts": 2,
    }
    if destination_config is not None:
        props["DestinationConfig"] = destination_config
    return template(
        {
            "Fn": FUNCTION,
            "Cfg": {"Type": "AWS::Lambda::EventInvokeConfig", "Properties": props},
        }
    )


def test_event_invoke_config_updates_in_place(schema):
    tr, files = translate(
        schema, invoke_config({"OnFailure": {"Destination": {"Ref": "QueueArn"}}})
    )
    cfg = block(
        files["main.tf"], 'resource "aws_lambda_function_event_invoke_config" "cfg"'
    )
    assert "function_name = aws_lambda_function.fn.function_name" in cfg
    assert 'qualifier = "$LATEST"' in cfg
    assert "maximum_event_age_in_seconds = 3600" in cfg
    assert "maximum_retry_attempts = 2" in cfg
    assert "on_failure {\n      destination = var.queue_arn" in cfg
    assert "on_success" not in cfg
    # The awscc path's UPDATED_BY_REPLACEMENT does not apply here.
    assert "lifecycle" not in cfg
    assert "terraform_data" not in files["main.tf"]
    assert adoptions(tr, "Cfg") == [
        (
            "aws_lambda_function_event_invoke_config.cfg",
            "{function_name}:{qualifier}",
        )
    ]
    assert_complete(tr)


@pytest.mark.parametrize(
    "empty", [{}, {"OnFailure": {}}, {"OnSuccess": {"Ref": "AWS::NoValue"}}]
)
def test_event_invoke_config_without_destinations_writes_no_block(schema, empty):
    _, files = translate(schema, invoke_config(empty))
    assert "destination_config" not in files["main.tf"]


def test_event_invoke_config_refuses_unknown_destination_keys(schema):
    with pytest.raises(TranslationError, match="OnDiscard"):
        translate(schema, invoke_config({"OnDiscard": {"Destination": "x"}}))


# ------------------------------------------------------------ layer version
def layer(**extra) -> dict[str, Any]:
    return template(
        {
            "Layer": {
                "Type": "AWS::Lambda::LayerVersion",
                "Properties": {
                    "LayerName": {"Fn::Sub": "${AWS::StackName}-common"},
                    "Description": "common code",
                    "Content": {"S3Bucket": "artifacts", "S3Key": "layers/c.zip"},
                    "CompatibleRuntimes": ["python3.12", "python3.13"],
                    **extra,
                },
            },
        },
        outputs={"LayerArn": {"Ref": "Layer"}},
    )


def test_layer_version(schema):
    tr, files = translate(schema, layer())
    hcl = block(files["main.tf"], 'resource "aws_lambda_layer_version" "layer"')
    assert 'layer_name = "${var.stack_name}-common"' in hcl
    assert 'description = "common code"' in hcl
    assert 's3_bucket = "artifacts"' in hcl
    assert 's3_key = "layers/c.zip"' in hcl
    assert 'compatible_runtimes = ["python3.12", "python3.13"]' in hcl
    # A new version exists before the old one is deleted, as in CloudFormation.
    assert "create_before_destroy = true" in hcl
    assert "skip_destroy" not in hcl
    assert "aws_lambda_layer_version.layer.arn" in files["outputs.tf"]
    # Not adopted: an imported version never republishes its content, so the
    # old awscc version is destroyed and the module publishes a new one.
    assert not mapper_registry.needs_adoption(tr, tr.plans["Layer"])
    assert mapper_registry.not_adopted_reason(tr, tr.plans["Layer"])
    assert_complete(tr)


def test_layer_version_refuses_an_unmapped_property(schema):
    with pytest.raises(TranslationError, match="Unknown"):
        translate(schema, layer(Unknown=1))


# ------------------------------------------------------------- function URL
def test_function_url(schema):
    t = template(
        {
            "Fn": FUNCTION,
            "Url": {
                "Type": "AWS::Lambda::Url",
                "Properties": {
                    "TargetFunctionArn": {"Ref": "Fn"},
                    "AuthType": "AWS_IAM",
                    "InvokeMode": "RESPONSE_STREAM",
                    "Cors": {
                        "AllowCredentials": False,
                        "AllowMethods": ["POST"],
                        "AllowHeaders": ["content-type", "x-idp-id-token"],
                        "AllowOrigins": ["*"],
                        "MaxAge": 600,
                    },
                },
            },
        },
        outputs={
            "Endpoint": {"Fn::GetAtt": ["Url", "FunctionUrl"]},
            "Target": {"Fn::GetAtt": ["Url", "FunctionArn"]},
        },
    )
    tr, files = translate(schema, t)
    url = block(files["main.tf"], 'resource "aws_lambda_function_url" "url"')
    assert "function_name = aws_lambda_function.fn.function_name" in url
    assert 'authorization_type = "AWS_IAM"' in url
    assert 'invoke_mode = "RESPONSE_STREAM"' in url
    for line in (
        "allow_credentials = false",
        'allow_methods = ["POST"]',
        'allow_headers = ["content-type", "x-idp-id-token"]',
        'allow_origins = ["*"]',
        "max_age = 600",
    ):
        assert line in url
    assert "aws_lambda_function_url.url.function_url" in files["outputs.tf"]
    assert "aws_lambda_function_url.url.function_arn" in files["outputs.tf"]
    assert adoptions(tr, "Url") == [
        ("aws_lambda_function_url.url", "{target_function_arn}")
    ]
    assert_complete(tr)


# ------------------------------------------------------------ state machine
DEFINITION = (
    '{\n  "TimeoutSeconds": ${Timeout},\n'
    '  "States": {"A": {"Resource": "arn:${Partition}:states:::lambda:invoke",\n'
    '    "Parameters": {"FunctionName": "${Fn}", "Ctx.$": "$$.Execution.Id",\n'
    '      "Keep": "${NotSubstituted}", "Pct": "%{x}", "Back": "a\\\\b"}}}\n}\n'
)


def state_machine(**props) -> dict[str, Any]:
    base: dict[str, Any] = {
        "StateMachineName": {"Fn::Sub": "${AWS::StackName}-Workflow"},
        "RoleArn": {"Ref": "RoleArn"},
        "DefinitionS3Location": {"Bucket": "artifacts", "Key": "sm/workflow.json"},
        "DefinitionSubstitutions": {
            "Timeout": {"Ref": "Timeout"},
            "Partition": {"Ref": "AWS::Partition"},
            "Fn": {"Fn::GetAtt": ["Fn", "Arn"]},
        },
        "Tags": [{"Key": "stateMachine:createdBy", "Value": "SAM"}],
    }
    base.update(props)
    base = {k: v for k, v in base.items() if v is not None}
    return template(
        {
            "Fn": FUNCTION,
            "Sm": {"Type": "AWS::StepFunctions::StateMachine", "Properties": base},
        },
        outputs={
            "SmArn": {"Ref": "Sm"},
            "SmArn2": {"Fn::GetAtt": ["Sm", "Arn"]},
            "SmName": {"Fn::GetAtt": ["Sm", "Name"]},
        },
    )


@pytest.fixture
def published(monkeypatch):
    calls = []

    def read(bucket, key, version):
        calls.append((bucket, key, version))
        return DEFINITION.encode()

    monkeypatch.setattr(compute, "read_definition_object", read)
    monkeypatch.setattr(compute, "_DEFINITION_CACHE", {})
    return calls


def test_state_machine_from_s3_with_substitutions(schema, published):
    tr, files = translate(schema, state_machine())
    sm = block(files["main.tf"], 'resource "aws_sfn_state_machine" "sm"')
    assert published == [("artifacts", "sm/workflow.json", None)]
    assert "# definition: s3://artifacts/sm/workflow.json" in sm
    assert (
        'definition = templatefile("${path.module}/statemachines/sm.asl.tftpl", {' in sm
    )
    assert "Timeout = var.timeout" in sm
    assert "Partition = local.pseudo.partition" in sm
    assert "Fn = aws_lambda_function.fn.arn" in sm
    assert 'name = "${var.stack_name}-Workflow"' in sm
    assert "role_arn = var.role_arn" in sm
    assert '"stateMachine:createdBy" = "SAM"' in sm
    # CloudFormation's defaults, written so the read-back always matches.
    assert 'level = "OFF"' in sm
    assert "include_execution_data = false" in sm
    assert "enabled = false" in sm
    body = tr.assets["statemachines/sm.asl.tftpl"].decode()
    assert '"TimeoutSeconds": ${Timeout},' in body
    assert '"arn:${Partition}:states:::lambda:invoke"' in body
    assert '"FunctionName": "${Fn}"' in body
    # Not a substitution: written so the template renders it literally.
    assert '"Keep": "${"$"}{NotSubstituted}"' in body
    assert '"Ctx.$": "${"$"}$.Execution.Id"' in body
    assert '"Pct": "${"%"}{x}"' in body
    assert '"Back": "a\\\\b"' in body
    outputs = files["outputs.tf"]
    assert "value = aws_sfn_state_machine.sm.arn" in block(outputs, 'output "SmArn"')
    assert "value = aws_sfn_state_machine.sm.arn" in block(outputs, 'output "SmArn2"')
    assert "value = aws_sfn_state_machine.sm.name" in block(outputs, 'output "SmName"')
    assert adoptions(tr, "Sm") == [("aws_sfn_state_machine.sm", "{arn}")]
    assert_complete(tr)


def test_state_machine_logging_and_tracing(schema, published):
    t = state_machine(
        StateMachineType="STANDARD",
        LoggingConfiguration={
            "Level": "ALL",
            "IncludeExecutionData": True,
            "Destinations": [
                {"CloudWatchLogsLogGroup": {"LogGroupArn": {"Ref": "LogGroupArn"}}}
            ],
        },
        TracingConfiguration={"Enabled": {"Fn::If": ["DoDeploy", True, False]}},
    )
    tr, files = translate(schema, t)
    sm = block(files["main.tf"], 'resource "aws_sfn_state_machine" "sm"')
    assert 'type = "STANDARD"' in sm
    assert 'level = "ALL"' in sm
    assert "include_execution_data = true" in sm
    assert "log_destination = var.log_group_arn" in sm
    assert "enabled = (local.c_do_deploy ? true : false)" in sm
    assert sm.count("logging_configuration") == 1
    assert sm.count("tracing_configuration") == 1
    assert_complete(tr)


def test_state_machine_offline_reads_the_checkout(schema):
    key = "src/lambda/backfill_gsi_attributes/statemachine.asl.json"
    t = state_machine(
        DefinitionS3Location={"Bucket": OFFLINE_BUCKET, "Key": key},
        DefinitionSubstitutions={"BackfillWorkerFunctionArn": {"Ref": "RoleArn"}},
    )
    tr, _ = translate(schema, t)
    source = (compute.REPO_ROOT / key).read_text()
    body = tr.assets["statemachines/sm.asl.tftpl"].decode()
    assert "${BackfillWorkerFunctionArn}" in source
    assert body == compute.render_template(
        compute.split_substitutions(source, {"BackfillWorkerFunctionArn"}),
        lambda k: "${" + k + "}",
        quoted=False,
    )


def test_state_machine_inline_definition_string(schema):
    t = state_machine(
        DefinitionS3Location=None,
        DefinitionString='{"Comment": "${Fn} in ${Partition}", "X": "${Other}"}',
    )
    _, files = translate(schema, t)
    sm = block(files["main.tf"], 'resource "aws_sfn_state_machine" "sm"')
    assert (
        'definition = "{\\"Comment\\": \\"${aws_lambda_function.fn.arn} in '
        '${local.pseudo.partition}\\", \\"X\\": \\"${"$"}{Other}\\"}"'
    ) in sm


def test_state_machine_refuses(schema, published):
    with pytest.raises(TranslationError, match="EncryptionConfiguration"):
        translate(schema, state_machine(EncryptionConfiguration={}))
    with pytest.raises(TranslationError, match="NoValue"):
        translate(
            schema,
            state_machine(
                DefinitionSubstitutions={
                    "Fn": {"Fn::If": ["DoDeploy", "a", {"Ref": "AWS::NoValue"}]}
                }
            ),
        )
    with pytest.raises(TranslationError, match="exactly one"):
        translate(schema, state_machine(DefinitionString="{}"))
    with pytest.raises(TranslationError, match="not supported"):
        translate(schema, state_machine(DefinitionSubstitutions={"a-b": "x"}))


NASTY = 'a$${A} $${X} ${X} %{ if x } %%{ $$ $ ${A}${A} \\" \n\t${A}$ $%{ ${A}%'


def _cfn_substitute(text: str, subs: dict[str, str]) -> str:
    for k, v in subs.items():
        text = text.replace("${" + k + "}", v)
    return text


@pytest.mark.skipif(shutil.which("terraform") is None, reason="needs terraform")
@pytest.mark.parametrize("quoted", [False, True])
def test_rendered_template_reads_back_as_cloudformation_substitutes(tmp_path, quoted):
    """Terraform itself renders the escaped text: the result is exactly the
    string CloudFormation's substitution produces, for every sequence the HCL
    template syntax gives a meaning to."""
    parts = compute.split_substitutions(NASTY, {"A"})
    if quoted:
        rendered = compute.render_template(parts, lambda k: '${"V"}', quoted=True)
        expr = f'jsonencode("{rendered}")\n'
    else:
        (tmp_path / "t.tftpl").write_text(
            compute.render_template(parts, lambda k: "${" + k + "}", quoted=False)
        )
        expr = 'jsonencode(templatefile("t.tftpl", {A = "V"}))\n'
    r = subprocess.run(
        ["terraform", "console"],
        input=expr,
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=True,
    )
    assert json.loads(json.loads(r.stdout.strip())) == _cfn_substitute(
        NASTY, {"A": "V"}
    )


# ------------------------------------------------------------ security group
def security_group(**props) -> dict[str, Any]:
    base: dict[str, Any] = {
        "GroupDescription": {"Fn::Sub": "Lambdas of ${AWS::StackName}"},
        "VpcId": {"Ref": "VpcId"},
        "SecurityGroupEgress": [
            {
                "IpProtocol": "tcp",
                "FromPort": 443,
                "ToPort": 443,
                "CidrIp": "0.0.0.0/0",
                "Description": "HTTPS out",
            }
        ],
        "Tags": [{"Key": "Name", "Value": {"Fn::Sub": "${AWS::StackName}-sg"}}],
    }
    base.update(props)
    base = {k: v for k, v in base.items() if v is not None}
    return template(
        {
            "Sg": {
                "Type": "AWS::EC2::SecurityGroup",
                "Condition": "DoDeploy",
                "Properties": base,
            }
        },
        outputs={
            "SgRef": {"Ref": "Sg"},
            "SgId": {"Fn::GetAtt": ["Sg", "GroupId"]},
        },
    )


def test_security_group(schema):
    tr, files = translate(schema, security_group())
    sg = block(files["main.tf"], 'resource "aws_security_group" "sg"')
    assert "count = local.c_do_deploy ? 1 : 0" in sg
    assert 'description = "Lambdas of ${var.stack_name}"' in sg
    assert "vpc_id = var.vpc_id" in sg
    assert '"Name" = "${var.stack_name}-sg"' in sg
    egress = block(sg, "egress")
    for line in (
        'protocol = "tcp"',
        "from_port = 443",
        "to_port = 443",
        'cidr_blocks = ["0.0.0.0/0"]',
        'description = "HTTPS out"',
    ):
        assert line in egress
    assert sg.count("egress {") == 1
    # The template leaves GroupName unset: a generated name, kept.
    assert 'name = "${substr("${var.stack_name}-Sg", 0, 246)}' in sg
    assert "ignore_changes = [name]" in sg
    for out in ("SgRef", "SgId"):
        assert "one(aws_security_group.sg[*].id)" in block(
            files["outputs.tf"], f'output "{out}"'
        )
    assert adoptions(tr, "Sg") == [("aws_security_group.sg", "{group_id}")]
    assert_complete(tr)


def test_security_group_without_egress_keeps_the_default_rule(schema):
    _, files = translate(schema, security_group(SecurityGroupEgress=None))
    egress = block(files["main.tf"], "egress")
    assert 'protocol = "-1"' in egress
    assert 'cidr_blocks = ["0.0.0.0/0"]' in egress
    assert "from_port = 0" in egress


def test_security_group_refuses_ingress_and_unknown_rule_keys(schema):
    with pytest.raises(TranslationError, match="SecurityGroupIngress"):
        translate(schema, security_group(SecurityGroupIngress=[]))
    rule = {"IpProtocol": "tcp", "FromPort": 1, "ToPort": 2, "CidrIpv6": "::/0"}
    with pytest.raises(TranslationError, match="CidrIpv6"):
        translate(schema, security_group(SecurityGroupEgress=[rule]))


# ------------------------------------------------- launch template / instance
def bastion(lt_name: bool = True) -> dict[str, Any]:
    data = {
        "ImageId": {"Ref": "AmiId"},
        "InstanceType": "t3.small",
        "IamInstanceProfile": {"Arn": {"Ref": "ProfileArn"}},
        "SecurityGroupIds": [{"Ref": "Sg"}],
        "BlockDeviceMappings": [
            {
                "DeviceName": "/dev/xvda",
                "Ebs": {
                    "VolumeSize": 20,
                    "VolumeType": "gp3",
                    "Encrypted": True,
                    "KmsKeyId": {"Ref": "RoleArn"},
                    "DeleteOnTermination": True,
                },
            }
        ],
        "MetadataOptions": {"HttpTokens": "required"},
        "Monitoring": {"Enabled": True},
    }
    lt_props: dict[str, Any] = {"LaunchTemplateData": data}
    if lt_name:
        lt_props["LaunchTemplateName"] = {"Fn::Sub": "${AWS::StackName}Bastion"}
    return template(
        {
            "Sg": security_group()["Resources"]["Sg"],
            "Lt": {
                "Type": "AWS::EC2::LaunchTemplate",
                "Condition": "DoDeploy",
                "Properties": lt_props,
            },
            "Host": {
                "Type": "AWS::EC2::Instance",
                "Condition": "DoDeploy",
                "Properties": {
                    "LaunchTemplate": {
                        "LaunchTemplateId": {"Ref": "Lt"},
                        "Version": {"Fn::GetAtt": ["Lt", "LatestVersionNumber"]},
                    },
                    "SubnetId": {"Ref": "SubnetId"},
                    "Tags": [{"Key": "Name", "Value": "bastion"}],
                },
            },
        },
        outputs={"HostId": {"Ref": "Host"}},
    )


def test_launch_template_and_instance(schema):
    tr, files = translate(schema, bastion())
    main = files["main.tf"]
    lt = block(main, 'resource "aws_launch_template" "lt"')
    for line in (
        "count = local.c_do_deploy ? 1 : 0",
        'name = "${var.stack_name}Bastion"',
        "image_id = var.ami_id",
        'instance_type = "t3.small"',
        "arn = var.profile_arn",
        "vpc_security_group_ids = [one(aws_security_group.sg[*].id)]",
        'device_name = "/dev/xvda"',
        "volume_size = 20",
        'volume_type = "gp3"',
        "encrypted = true",
        "kms_key_id = var.role_arn",
        "delete_on_termination = true",
        'http_tokens = "required"',
        "enabled = true",
    ):
        assert line in lt, line
    assert "update_default_version" not in lt
    host = block(main, 'resource "aws_instance" "host"')
    assert "id = one(aws_launch_template.lt[*].id)" in host
    assert "version = one(aws_launch_template.lt[*].latest_version)" in host
    assert "subnet_id = var.subnet_id" in host
    assert '"Name" = "bastion"' in host
    assert "lifecycle" not in host
    assert "one(aws_instance.host[*].id)" in files["outputs.tf"]
    assert adoptions(tr, "Lt") == [("aws_launch_template.lt", "{launch_template_id}")]
    assert adoptions(tr, "Host") == [("aws_instance.host", "{instance_id}")]
    assert_complete(tr)


def test_unnamed_launch_template_gets_a_kept_name(schema):
    _, files = translate(schema, bastion(lt_name=False))
    lt = block(files["main.tf"], 'resource "aws_launch_template" "lt"')
    assert 'name = "${substr("${var.stack_name}-Lt", 0, 119)}' in lt
    assert "ignore_changes = [name]" in lt


def test_launch_template_refuses_unmapped_data(schema):
    t = bastion()
    t["Resources"]["Lt"]["Properties"]["LaunchTemplateData"]["UserData"] = "eA=="
    with pytest.raises(TranslationError, match="UserData"):
        translate(schema, t)
    t = bastion()
    t["Resources"]["Host"]["Properties"]["ImageId"] = {"Ref": "AmiId"}
    with pytest.raises(TranslationError, match="ImageId"):
        translate(schema, t)


# ------------------------------------------------------------------- ECS
def runner(
    cluster_props: dict[str, Any] | None = None,
    task_props: dict[str, Any] | None = None,
    container: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A cluster and a Fargate task definition shaped like the extension
    Terraform runner's, both under a condition."""
    base_container: dict[str, Any] = {
        "Name": "runner",
        "Essential": True,
        "Image": {"Fn::Sub": "${RoleArn}@sha256:abc"},
        "Environment": [
            {"Name": "STATE_BUCKET", "Value": {"Ref": "SubnetId"}},
            {"Name": "MODE", "Value": "apply"},
        ],
        "LogConfiguration": {
            "LogDriver": "awslogs",
            "Options": {
                "awslogs-group": {"Ref": "LogGroupArn"},
                "awslogs-region": {"Ref": "AWS::Region"},
                "awslogs-stream-prefix": "run",
            },
        },
        "ReadonlyRootFilesystem": False,
        "StopTimeout": 120,
        **(container or {}),
    }
    return template(
        {
            "Role": {
                "Type": "AWS::IAM::Role",
                "Condition": "DoDeploy",
                "Properties": {
                    "AssumeRolePolicyDocument": {
                        "Version": "2012-10-17",
                        "Statement": [
                            {
                                "Effect": "Allow",
                                "Principal": {"Service": "ecs-tasks.amazonaws.com"},
                                "Action": "sts:AssumeRole",
                            }
                        ],
                    }
                },
            },
            "Cluster": {
                "Type": "AWS::ECS::Cluster",
                "Condition": "DoDeploy",
                "Properties": {
                    "ClusterSettings": [
                        {"Name": "containerInsights", "Value": "disabled"}
                    ],
                    "Tags": [{"Key": "Name", "Value": "runner"}],
                    **(cluster_props or {}),
                },
            },
            "Task": {
                "Type": "AWS::ECS::TaskDefinition",
                "Condition": "DoDeploy",
                "Properties": {
                    "RequiresCompatibilities": ["FARGATE"],
                    "NetworkMode": "awsvpc",
                    "Cpu": "1024",
                    "Memory": "4096",
                    "RuntimePlatform": {
                        "CpuArchitecture": "ARM64",
                        "OperatingSystemFamily": "LINUX",
                    },
                    "ExecutionRoleArn": {"Fn::GetAtt": ["Role", "Arn"]},
                    "TaskRoleArn": {"Ref": "Role"},
                    "EphemeralStorage": {"SizeInGiB": 30},
                    "ContainerDefinitions": [base_container],
                    "Tags": [{"Key": "Name", "Value": "runner"}],
                    **(task_props or {}),
                },
            },
        },
        outputs={
            "ClusterName": {"Ref": "Cluster"},
            "ClusterArn": {"Fn::GetAtt": ["Cluster", "Arn"]},
            "TaskArn": {"Ref": "Task"},
            "TaskArnAttr": {"Fn::GetAtt": ["Task", "TaskDefinitionArn"]},
        },
    )


def test_ecs_cluster_and_task_definition(schema):
    tr, files = translate(schema, runner())
    main = files["main.tf"]
    cluster = block(main, 'resource "aws_ecs_cluster" "cluster"')
    for line in (
        "count = local.c_do_deploy ? 1 : 0",
        'name = "${substr("${var.stack_name}-Cluster", 0, 246)}-'
        '${substr(md5("${var.stack_name}-Cluster"), 0, 8)}"',
        'name = "containerInsights"',
        'value = "disabled"',
        '"Name" = "runner"',
    ):
        assert line in cluster, line
    # Not adopted (no awscc release had it), so the generated name is not kept
    # with ignore_changes.
    assert "lifecycle" not in cluster

    task = block(main, 'resource "aws_ecs_task_definition" "task"')
    for line in (
        "count = local.c_do_deploy ? 1 : 0",
        'family = "${substr("${var.stack_name}-Task", 0, 246)}-',
        'requires_compatibilities = ["FARGATE"]',
        'network_mode = "awsvpc"',
        'cpu = "1024"',
        'memory = "4096"',
        'cpu_architecture = "ARM64"',
        'operating_system_family = "LINUX"',
        "execution_role_arn = one(aws_iam_role.role[*].arn)",
        "task_role_arn = one(aws_iam_role.role[*].arn)",
        "size_in_gib = 30",
        "container_definitions = jsonencode([",
        '"name" = "runner"',
        '"essential" = true',
        '"image" = "${var.role_arn}@sha256:abc"',
        '"environment" = [',
        '"value" = var.subnet_id',
        '"value" = "apply"',
        '"logConfiguration" = {',
        '"logDriver" = "awslogs"',
        '"options" = {',
        '"awslogs-group" = var.log_group_arn',
        '"awslogs-region" = local.pseudo.region',
        '"awslogs-stream-prefix" = "run"',
        '"readonlyRootFilesystem" = false',
        '"stopTimeout" = 120',
        "create_before_destroy = true",
    ):
        assert line in task, line
    # No CloudFormation key survives into the API's JSON.
    containers = task.split("container_definitions", 1)[1].split("tags", 1)[0]
    for key in ("Name", "Image", "Essential", "LogDriver", "Options", "Value"):
        assert f'"{key}" =' not in containers, key

    outputs = files["outputs.tf"]
    for name, value in (
        ("ClusterName", "one(aws_ecs_cluster.cluster[*].name)"),
        ("ClusterArn", "one(aws_ecs_cluster.cluster[*].arn)"),
        ("TaskArn", "one(aws_ecs_task_definition.task[*].arn)"),
        ("TaskArnAttr", "one(aws_ecs_task_definition.task[*].arn)"),
    ):
        assert f'output "{name}" {{\n  value = {value}\n}}' in outputs, name

    for lid in ("Cluster", "Task"):
        assert not mapper_registry.needs_adoption(tr, tr.plans[lid])
    assert_complete(tr)


def test_ecs_names_given_in_the_template_are_used(schema):
    _, files = translate(
        schema,
        runner(
            cluster_props={"ClusterName": {"Fn::Sub": "${AWS::StackName}-runner"}},
            task_props={"Family": "runner"},
        ),
    )
    main = files["main.tf"]
    assert 'name = "${var.stack_name}-runner"' in block(
        main, 'resource "aws_ecs_cluster" "cluster"'
    )
    assert 'family = "runner"' in block(
        main, 'resource "aws_ecs_task_definition" "task"'
    )


def test_container_definitions_coerce_strings_and_keep_conditional_entries(schema):
    _, files = translate(
        schema,
        runner(
            container={
                "Essential": "true",
                "StopTimeout": "60",
                "Command": ["apply", {"Ref": "Deploy"}],
                "EntryPoint": ["/bin/run"],
                "WorkingDirectory": "/tmp",
                "User": "1000",
                "Environment": [
                    {"Name": "A", "Value": "1"},
                    {
                        "Fn::If": [
                            "DoDeploy",
                            {"Name": "B", "Value": "2"},
                            {"Ref": "AWS::NoValue"},
                        ]
                    },
                ],
            }
        ),
    )
    task = block(files["main.tf"], 'resource "aws_ecs_task_definition" "task"')
    for line in (
        '"essential" = true',
        '"stopTimeout" = 60',
        '"command" = ["apply", var.deploy]',
        '"entryPoint" = ["/bin/run"]',
        '"workingDirectory" = "/tmp"',
        '"user" = "1000"',
        "concat(",
        "local.c_do_deploy ?",
        '"name" = "B"',
    ):
        assert line in task, line


@pytest.mark.parametrize(
    ("change", "match"),
    [
        ({"task_props": {"Volumes": []}}, "Volumes"),
        ({"cluster_props": {"CapacityProviders": ["FARGATE"]}}, "CapacityProviders"),
        ({"container": {"PortMappings": []}}, "PortMappings"),
        ({"container": {"Essential": "yes"}}, "not a bool"),
        (
            {
                "container": {
                    "LogConfiguration": {"LogDriver": "x", "SecretOptions": []}
                }
            },
            "SecretOptions",
        ),
        ({"container": {"Environment": [{"Name": "A", "Val": "1"}]}}, "Val"),
        ({"task_props": {"ContainerDefinitions": {"Ref": "Deploy"}}}, "literal"),
    ],
)
def test_ecs_refuses_what_it_does_not_map(schema, change, match):
    with pytest.raises(TranslationError, match=match):
        translate(schema, runner(**change))


def test_ecs_refuses_a_container_without_an_image(schema):
    t = runner()
    del t["Resources"]["Task"]["Properties"]["ContainerDefinitions"][0]["Image"]
    with pytest.raises(TranslationError, match="Image"):
        translate(schema, t)


def test_container_keys_are_the_ecs_apis_names():
    """Every JSON key the mapper writes is a member of the ECS API's
    ContainerDefinition shape, with the type it is coerced to; a misspelt key
    would be dropped by the provider's decoder without a word."""
    import botocore.session

    shape = (
        botocore.session.get_session()
        .get_service_model("ecs")
        .shape_for("ContainerDefinition")
    )
    types = {"bool": "boolean", "int": "integer"}
    for cfn_key, (api_key, kind) in compute.CONTAINER_KEYS.items():
        assert api_key in shape.members, cfn_key
        if kind in types:
            assert shape.members[api_key].type_name == types[kind], cfn_key
    log = shape.members["logConfiguration"]
    assert set(compute.LOG_CONFIGURATION_KEYS.values()) <= set(log.members)
    assert set(shape.members["environment"].member.members) == {"name", "value"}


def test_a_task_definition_replacement_is_not_data_loss():
    """A task definition is replaced on every change (an immutable revision);
    the upgrade guard must not refuse that as a stateful replacement."""
    from idp_tf import create_only, safety

    for cfn_type in ("AWS::ECS::Cluster", "AWS::ECS::TaskDefinition"):
        assert cfn_type not in safety.STATEFUL_TYPES
        assert create_only.known(cfn_type)
    assert ("ContainerDefinitions",) in create_only.paths("AWS::ECS::TaskDefinition")


def test_every_type_is_registered():
    assert set(compute.MAPPERS) == {
        "AWS::ECS::Cluster",
        "AWS::ECS::TaskDefinition",
        "AWS::Lambda::Alias",
        "AWS::Lambda::EventInvokeConfig",
        "AWS::Lambda::LayerVersion",
        "AWS::Lambda::Url",
        "AWS::Lambda::Version",
        "AWS::StepFunctions::StateMachine",
        "AWS::EC2::Instance",
        "AWS::EC2::LaunchTemplate",
        "AWS::EC2::SecurityGroup",
    }
    registry = mapper_registry.all_mappers()
    for cfn_type, mapper in compute.MAPPERS.items():
        assert registry[cfn_type] is mapper
