"""Offline tests for the CloudFormation -> Terraform translator."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from idp_tf.awscc_schema import AwsccSchema
from idp_tf.translate import TranslationError, Translator

SCHEMA = {
    "format_version": "1.0",
    "provider_schemas": {
        "registry.terraform.io/hashicorp/awscc": {
            "resource_schemas": {
                "awscc_sqs_queue": {
                    "block": {
                        "attributes": {
                            "queue_name": {"type": "string", "optional": True},
                            "visibility_timeout": {"type": "number", "optional": True},
                            "redrive_policy": {"type": "string", "optional": True},
                            "arn": {"type": "string", "computed": True},
                            "id": {"type": "string", "computed": True},
                            "tags": {
                                "nested_type": {
                                    "nesting_mode": "set",
                                    "attributes": {
                                        "key": {"type": "string", "required": True},
                                        "value": {"type": "string", "required": True},
                                    },
                                },
                                "optional": True,
                            },
                        }
                    }
                }
            }
        }
    },
}


@pytest.fixture
def schema(tmp_path: Path) -> AwsccSchema:
    p = tmp_path / "schema.json"
    p.write_text(json.dumps(SCHEMA))
    return AwsccSchema(p)


def render(template: dict, schema: AwsccSchema, mode: str = "aws") -> dict[str, str]:
    return Translator(template, schema, mode=mode).render()


def queue(**props) -> dict:
    return {"Resources": {"Q": {"Type": "AWS::SQS::Queue", "Properties": props}}}


def _resource(main_tf: str, header: str) -> str:
    """The body of the block opening with ``header``, up to its closing brace."""
    start = main_tf.index(header + " {\n")
    return main_tf[start : main_tf.index("\n}\n", start) + 3]


def test_awscc_attributes_are_matched_exactly(schema):
    # Covers the comparison mode: attribute names are read from the awscc schema.
    out = render(queue(QueueName="q", VisibilityTimeout=30), schema, "awscc")["main.tf"]
    assert 'resource "awscc_sqs_queue" "q"' in out
    assert 'queue_name = "q"' in out
    assert "visibility_timeout = 30" in out


def test_aws_attributes_are_the_names_the_mapper_gives(schema):
    """In the default mode the attribute names are the hand mapping's, not a
    snake_case of the CloudFormation property (QueueName -> name, not queue_name)."""
    out = render(queue(QueueName="q", VisibilityTimeout=30), schema)["main.tf"]
    assert "awscc_" not in out
    q = _resource(out, 'resource "aws_sqs_queue" "q"')
    assert '\n  name = "q"\n' in q, q
    assert "\n  visibility_timeout_seconds = 30\n" in q, q


def test_unknown_property_fails_instead_of_being_dropped(schema):
    with pytest.raises(TranslationError, match="NoSuchProperty"):
        render(queue(NoSuchProperty=1), schema)


def test_unknown_type_fails(schema):
    t = {"Resources": {"X": {"Type": "AWS::Nope::Thing", "Properties": {}}}}
    with pytest.raises(TranslationError, match="AWS::Nope::Thing"):
        render(t, schema)


def test_json_valued_string_attribute_is_jsonencoded(schema):
    out = render(queue(RedrivePolicy={"maxReceiveCount": 3}), schema)["main.tf"]
    assert "redrive_policy = jsonencode(" in out
    assert '"maxReceiveCount" = 3' in out


def test_sub_escapes_literal_interpolation_and_resolves_names(schema):
    t = queue(QueueName={"Fn::Sub": "${AWS::StackName}-${!Literal}-%{x}"})
    q = _resource(render(t, schema)["main.tf"], 'resource "aws_sqs_queue" "q"')
    assert '\n  name = "${var.stack_name}-$${Literal}-%%{x}"\n' in q, q


def test_condition_becomes_count_and_references_use_one(schema):
    t = {
        "Parameters": {"Flag": {"Type": "String", "Default": ""}},
        "Conditions": {"On": {"Fn::Not": [{"Fn::Equals": [{"Ref": "Flag"}, ""]}]}},
        "Resources": {
            "Q": {"Type": "AWS::SQS::Queue", "Condition": "On", "Properties": {}},
        },
        "Outputs": {"Arn": {"Value": {"Fn::GetAtt": ["Q", "Arn"]}}},
    }
    files = render(t, schema)
    q = _resource(files["main.tf"], 'resource "aws_sqs_queue" "q"')
    assert "\n  count = local.c_on ? 1 : 0\n" in q, q
    assert (
        'output "Arn" {\n  value = one(aws_sqs_queue.q[*].arn)\n}'
        in files["outputs.tf"]
    )
    assert "c_on = !(" in files["locals.tf"]


def test_novalue_list_items_are_removed_with_concat(schema):
    # A list-valued property of an aws mapping (a function's Layers); the aws
    # queue's Tags become a map, so they cannot carry the list shape.
    t = {
        "Parameters": {"Flag": {"Type": "String", "Default": ""}},
        "Conditions": {"On": {"Fn::Equals": [{"Ref": "Flag"}, "x"]}},
        "Resources": {
            "Fn": {
                "Type": "AWS::Lambda::Function",
                "Properties": {
                    "Role": "arn:x",
                    "Code": {"S3Bucket": "b", "S3Key": "k"},
                    "Handler": "index.handler",
                    "Runtime": "python3.12",
                    "Layers": [
                        "arn:l1",
                        {"Fn::If": ["On", "arn:l2", {"Ref": "AWS::NoValue"}]},
                    ],
                },
            }
        },
    }
    out = render(t, schema)["main.tf"]
    assert '\n  layers = concat(["arn:l1"], (local.c_on ? ["arn:l2"] : []))\n' in out, (
        out
    )


def test_novalue_map_entries_use_merge(schema):
    t = {
        "Conditions": {"On": {"Fn::Equals": ["a", "a"]}},
        "Resources": {
            "Q": {
                "Type": "AWS::SQS::Queue",
                "Properties": {
                    "RedrivePolicy": {
                        "a": 1,
                        "b": {"Fn::If": ["On", 2, {"Ref": "AWS::NoValue"}]},
                    }
                },
            }
        },
    }
    out = render(t, schema)["main.tf"]
    assert "jsonencode(merge(" in out


def test_parameter_named_stack_name_does_not_collide(schema):
    t = queue(QueueName={"Ref": "StackName"})
    t["Parameters"] = {"StackName": {"Type": "String"}}
    files = render(t, schema)
    assert 'variable "param_stack_name"' in files["variables.tf"]
    assert 'variable "stack_name"' in files["variables.tf"]
    q = _resource(files["main.tf"], 'resource "aws_sqs_queue" "q"')
    assert "\n  name = var.param_stack_name\n" in q, q


def test_custom_resource_goes_through_the_bridge(schema):
    t = {
        "Resources": {
            "Fn": {
                "Type": "AWS::Lambda::Function",
                "Properties": {
                    "Role": "arn:x",
                    "Code": {"S3Bucket": "b", "S3Key": "k"},
                    "Handler": "index.handler",
                    "Runtime": "python3.12",
                },
            },
            "C": {
                "Type": "Custom::Thing",
                "Properties": {"ServiceToken": {"Fn::GetAtt": ["Fn", "Arn"]}, "X": 1},
            },
        },
        "Outputs": {"V": {"Value": {"Fn::GetAtt": ["C", "Value"]}}},
    }
    tr = Translator(t, schema)
    files = tr.render()
    assert 'resource "aws_lambda_invocation" "c"' in files["main.tf"]
    assert 'lifecycle_scope = "CRUD"' in files["main.tf"]
    assert (
        "jsondecode(aws_lambda_invocation.c.result).Data.Value" in files["outputs.tf"]
    )
    assert tr.custom_tokens == ["aws_lambda_function.fn.arn"]


def test_hand_mapped_type_rejects_unmapped_property(schema):
    t = {
        "Resources": {
            "L": {
                "Type": "AWS::Logs::LogGroup",
                "Properties": {"RetentionInDays": 7, "DataProtectionPolicy": {}},
            }
        }
    }
    with pytest.raises(TranslationError, match="DataProtectionPolicy"):
        render(t, schema)


def test_iam_role_splits_policies_and_dependents_wait_for_them(schema):
    t = {
        "Resources": {
            "R": {
                "Type": "AWS::IAM::Role",
                "Properties": {
                    "AssumeRolePolicyDocument": {"Version": "2012-10-17"},
                    "Policies": [{"PolicyName": "p", "PolicyDocument": {"a": 1}}],
                    "ManagedPolicyArns": ["arn:m"],
                },
            },
            "Fn": {
                "Type": "AWS::Lambda::Function",
                "Properties": {
                    "Role": {"Fn::GetAtt": ["R", "Arn"]},
                    "Code": {"S3Bucket": "b", "S3Key": "k"},
                },
            },
        }
    }
    out = render(t, schema)["main.tf"]
    assert 'resource "aws_iam_role_policy" "r_p"' in out
    assert 'resource "aws_iam_role_policy_attachment" "r"' in out
    fn = out[out.index('resource "aws_lambda_function"') :]
    # Dependants wait on the role's propagation wait, which itself waits on
    # every policy and attachment of the role.
    assert "time_sleep.r_iam_wait" in fn
    sleep = out[out.index('resource "time_sleep" "r_iam_wait"') :]
    sleep = sleep[: sleep.index("\n}")]
    assert "aws_iam_role_policy.r_p" in sleep
    assert "aws_iam_role_policy_attachment.r" in sleep
    # The label releases up to 0.6.17 used, which an upgrade must not replace
    # in place (aws_mappers.ROLE_SLEEP_SUFFIX).
    assert 'resource "time_sleep" "r_iam" ' not in out
    assert "create_before_destroy = true" in sleep
    # Longer than the slowest IAM propagation measured for a new role passed to
    # Lambda (14.2 s, aws_mappers.ROLE_SLEEP_DURATION), which the provider does not
    # retry.
    assert 'create_duration = "20s"' in sleep
    # A function name is required by the provider and absent here.
    assert "function_name = " in fn


def lambda_fn(**extra) -> dict:
    props = {"Role": "arn:x", "Code": {"S3Bucket": "b", "S3Key": "k"}}
    props.update(extra)
    return {"Type": "AWS::Lambda::Function", "Properties": props}


def test_nested_if_block_becomes_mutually_exclusive_dynamic_blocks(schema):
    vpc = {
        "Fn::If": [
            "A",
            {"SubnetIds": ["s1"], "SecurityGroupIds": ["g"]},
            {
                "Fn::If": [
                    "B",
                    {"SubnetIds": ["s2"], "SecurityGroupIds": ["g"]},
                    {"Ref": "AWS::NoValue"},
                ]
            },
        ]
    }
    t = {
        "Conditions": {
            "A": {"Fn::Equals": ["1", "1"]},
            "B": {"Fn::Equals": ["1", "2"]},
        },
        "Resources": {"F": lambda_fn(VpcConfig=vpc)},
    }
    out = render(t, schema)["main.tf"]
    assert out.count('dynamic "vpc_config"') == 2
    assert "for_each = (local.c_a) ? [1] : []" in out
    assert "for_each = (!local.c_a && local.c_b) ? [1] : []" in out


def test_inline_zipfile_becomes_a_deterministic_zip_shipped_in_the_module(schema):
    import io
    import zipfile

    t = {"Resources": {"F": lambda_fn(Runtime="python3.12", Code={"ZipFile": "x=1"})}}
    tr = Translator(t, schema)
    out = tr.render()["main.tf"]
    assert 'filename = "${path.module}/zips/f_zipfile.zip"' in out
    assert 'filebase64sha256("${path.module}/zips/f_zipfile.zip")' in out
    first = tr.assets["zips/f_zipfile.zip"]
    again = Translator(t, schema)
    again.render()
    assert again.assets["zips/f_zipfile.zip"] == first  # byte-identical
    assert zipfile.ZipFile(io.BytesIO(first)).read("index.py") == b"x=1"


def test_inline_code_importing_cfnresponse_gets_the_stand_in(schema):
    import io
    import zipfile

    code = {"ZipFile": "import cfnresponse\ndef handler(e, c): pass"}
    t = {"Resources": {"F": lambda_fn(Runtime="python3.12", Code=code)}}
    tr = Translator(t, schema)
    tr.render()
    names = zipfile.ZipFile(io.BytesIO(tr.assets["zips/f_zipfile.zip"])).namelist()
    assert sorted(names) == ["cfnresponse.py", "index.py"]


def test_json_text_literal_is_minified_in_source_order(schema):
    # Covers the comparison mode: awscc compares JSON text byte for byte.
    t = queue(RedrivePolicy='{\n  "z": 1,\n  "a": 2\n}')
    out = render(t, schema, "awscc")["main.tf"]
    assert 'redrive_policy = "{\\"z\\":1,\\"a\\":2}"' in out


def test_a_json_text_literal_on_an_aws_mapping_is_sent_as_written(schema):
    """A ``("json", ...)`` property the template gives as text is written as
    that text: aws_sqs_queue normalises the document, so neither the whitespace
    nor the key order is a diff, and re-encoding it would only change what the
    service is sent. A document given as an object is jsonencode()d."""
    text = render(queue(RedrivePolicy='{\n  "z": 1,\n  "a": 2\n}'), schema)["main.tf"]
    q = _resource(text, 'resource "aws_sqs_queue" "q"')
    assert '\n  redrive_policy = "{\\n  \\"z\\": 1,\\n  \\"a\\": 2\\n}"\n' in q, q
    obj = render(queue(RedrivePolicy={"z": 1}), schema)["main.tf"]
    assert "\n  redrive_policy = jsonencode({" in obj, obj


def test_queue_policy_becomes_one_resource_per_queue(schema):
    t = {
        "Resources": {
            "P": {
                "Type": "AWS::SQS::QueuePolicy",
                "Properties": {"Queues": ["u1", "u2"], "PolicyDocument": {"a": 1}},
            }
        }
    }
    out = render(t, schema)["main.tf"]
    assert 'resource "aws_sqs_queue_policy" "p_queues_0"' in out
    assert 'resource "aws_sqs_queue_policy" "p_queues_1"' in out


def test_an_sqs_event_source_keeps_its_concurrency_cap(schema):
    t = {
        "Resources": {
            "M": {
                "Type": "AWS::Lambda::EventSourceMapping",
                "Properties": {
                    "EventSourceArn": "arn",
                    "FunctionName": "fn",
                    "BatchSize": 1,
                    "ScalingConfig": {"MaximumConcurrency": 2},
                },
            }
        }
    }
    out = render(t, schema)["main.tf"]
    block = re.search(r"scaling_config \{\s*maximum_concurrency\s*=\s*2\s*\}", out)
    assert block, out


def test_survey_mode_collects_every_failure(schema):
    t = {
        "Resources": {
            "X": {"Type": "AWS::Nope::One", "Properties": {}},
            "Y": {"Type": "AWS::Nope::Two", "Properties": {}},
        }
    }
    tr = Translator(t, schema, survey=True)
    tr.render()
    assert len(tr.errors) == 2


def test_variable_names_keep_mixed_case_acronyms_whole():
    from idp_tf.translate import variable_name

    assert variable_name("WAFAllowedIPv4Ranges") == "waf_allowed_ipv4_ranges"
    assert variable_name("ExternalIdPOIDCClientId") == "external_idp_oidc_client_id"
    assert variable_name("AdminEmail") == "admin_email"


def test_every_function_carries_the_idp_stack_name_tag(schema):
    """Run-time code finds a deployment's functions by stack-name tag;
    CloudFormation's own key is reserved, so the module sets idp:stack-name."""
    t = {"Resources": {"F": lambda_fn(Tags=[{"Key": "a", "Value": "b"}])}}
    out = render(t, schema)["main.tf"]
    assert '"idp:stack-name" = var.stack_name' in out
    assert '"a" = "b"' in out


def test_a_retained_unnamed_table_gets_a_stable_suffix(schema):
    t = {
        "Resources": {
            "T": {
                "Type": "AWS::DynamoDB::Table",
                "DeletionPolicy": "Retain",
                "Properties": {
                    "KeySchema": [{"AttributeName": "k", "KeyType": "HASH"}],
                    "AttributeDefinitions": [
                        {"AttributeName": "k", "AttributeType": "S"}
                    ],
                    "BillingMode": "PAY_PER_REQUEST",
                },
            }
        }
    }
    out = render(t, schema)["main.tf"]
    assert 'resource "time_static" "t_name_suffix"' in out
    assert "time_static.t_name_suffix.unix" in out


def _role(**extra) -> dict:
    return {
        "Type": "AWS::IAM::Role",
        "DeletionPolicy": "Retain",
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
        **extra,
    }


def test_a_role_deleted_with_the_deployment_is_not_retained(schema):
    """``IdpDeleteWithDeployment`` marks a Retain that is for an update removing
    the resource, not for deleting the deployment (#2964): the module destroys it,
    while a plain Retain still keeps its resource out of the destroy."""
    t = {
        "Resources": {
            "Kept": _role(),
            "Gone": _role(Metadata={"IdpDeleteWithDeployment": True}),
            "NotTrue": _role(Metadata={"IdpDeleteWithDeployment": "true"}),
        }
    }
    tr = Translator(t, schema, mode="aws")
    assert sorted(tr.retained) == ["Kept", "NotTrue"]
    assert not any(".gone" in a for a in tr.retained_addresses())


def test_generated_names_of_stateful_resources_survive_a_change_in_derivation(schema):
    """A generated table name or bucket prefix forces replacement when it
    changes; replacement would delete an existing deployment's data."""
    t = {
        "Resources": {
            "T": {
                "Type": "AWS::DynamoDB::Table",
                "Properties": {
                    "KeySchema": [{"AttributeName": "k", "KeyType": "HASH"}],
                    "AttributeDefinitions": [
                        {"AttributeName": "k", "AttributeType": "S"}
                    ],
                },
            },
            "B": {"Type": "AWS::S3::Bucket", "Properties": {}},
            "N": {"Type": "AWS::S3::Bucket", "Properties": {"BucketName": "fixed"}},
        }
    }
    out = render(t, schema)["main.tf"]
    assert "ignore_changes = [name]" in out
    assert "ignore_changes = [bucket_prefix]" in out
    named = out[out.index('resource "aws_s3_bucket" "n"') :]
    assert "ignore_changes" not in named[: named.index("\n}")]


def test_sam_expansion_needs_no_region_in_the_environment(monkeypatch, tmp_path):
    """CI's hermetic runs carry no AWS region, and SAM refuses to run without
    one unless it is given a session; the expansion must not depend on either."""
    from idp_tf.expand import expand

    for var in ("AWS_REGION", "AWS_DEFAULT_REGION", "AWS_PROFILE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "none"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "none"))
    out = expand(
        {
            "Transform": "AWS::Serverless-2016-10-31",
            "Resources": {
                "Fn": {
                    "Type": "AWS::Serverless::Function",
                    "Properties": {
                        "Runtime": "python3.12",
                        "Handler": "index.handler",
                        "CodeUri": "s3://bucket/key.zip",
                    },
                }
            },
        }
    )
    assert out["Resources"]["Fn"]["Type"] == "AWS::Lambda::Function"


# ------------------------------------------------- the bridge's key and logs
def _bridge_template(
    key_waits_on: str | None = "Check", with_bucket: bool = True
) -> dict:
    """A root with a custom resource (so a bridge), a key its log group uses,
    and, optionally, a bucket that logs to a logging bucket."""
    fn = {
        "Type": "AWS::Lambda::Function",
        "Properties": {
            "Role": "arn:x",
            "Code": {"S3Bucket": "b", "S3Key": "k"},
            "Handler": "index.handler",
            "Runtime": "python3.12",
        },
    }
    resources: dict = {
        "CheckFunction": fn,
        "Check": {
            "Type": "Custom::StacknameCheck",
            "Properties": {
                "ServiceToken": {"Fn::GetAtt": ["CheckFunction", "Arn"]},
                "InputString": {"Ref": "AWS::StackName"},
                "MaxLength": 25,
            },
        },
        "Other": {
            "Type": "Custom::Thing",
            "Properties": {"ServiceToken": {"Fn::GetAtt": ["CheckFunction", "Arn"]}},
        },
        "Key": {"Type": "AWS::KMS::Key", "Properties": {"Description": "k"}},
        "Group": {
            "Type": "AWS::Logs::LogGroup",
            "Properties": {
                "KmsKeyId": {"Fn::GetAtt": ["Key", "Arn"]},
                "RetentionInDays": 30,
            },
        },
    }
    if key_waits_on:
        resources["Key"]["DependsOn"] = key_waits_on
    if with_bucket:
        resources["Logs"] = {"Type": "AWS::S3::Bucket", "DependsOn": "Check"}
        resources["Data"] = {
            "Type": "AWS::S3::Bucket",
            "Properties": {
                "LoggingConfiguration": {"DestinationBucketName": {"Ref": "Logs"}}
            },
        }
    return {"Resources": resources}


@pytest.fixture
def vendored() -> AwsccSchema:
    from idp_tf.cli import VENDORED_SCHEMA

    return AwsccSchema(VENDORED_SCHEMA)


def _block(text: str, header: str) -> str:
    start = text.index(header)
    return text[start : text.index("\n}\n", start)]


def test_the_bridge_mirrors_the_key_and_logging_bucket_of_the_template(vendored):
    from idp_tf.static_files import bridge_tf

    tr = Translator(_bridge_template(), vendored)
    files = tr.render()
    assert tr.bridge_kms_key() == "aws_kms_key.key.arn"
    assert tr.bridge_access_log_bucket() == "aws_s3_bucket.logs.id"
    bridge = bridge_tf(
        None,
        kms_key=tr.bridge_kms_key(),
        access_log_bucket=tr.bridge_access_log_bucket(),
    )
    group = _block(bridge, 'resource "aws_cloudwatch_log_group" "cfn_bridge"')
    assert "kms_key_id        = aws_kms_key.key.arn" in group
    logging = _block(bridge, 'resource "aws_s3_bucket_logging" "cfn_bridge"')
    assert "target_bucket = aws_s3_bucket.logs.id" in logging
    assert 'target_prefix = "cfn-bridge-logs/${var.stack_name}/"' in logging
    # The key waited on the stack-name check, which the bridge runs: that edge
    # is left out (stack_name's validation enforces the check at plan), and
    # nothing else loses its DependsOn.
    key = _block(files["main.tf"], 'resource "aws_kms_key" "key"')
    assert "aws_lambda_invocation.check" not in key
    logs = _block(files["main.tf"], 'resource "aws_s3_bucket" "logs"')
    assert "aws_lambda_invocation.check" in logs
    assert tr.bridge_dropped_deps == {("Key", "Check")}
    tr.render()
    assert [w for w in tr.report.warnings if "DependsOn Check left out" in w] == [
        "Key: DependsOn Check left out, so the custom-resource bridge can use the "
        "key; stack_name's validation enforces Check at plan"
    ]


def test_a_key_that_waits_on_another_custom_resource_is_not_used(vendored):
    """The bridge runs every custom resource, so a key waiting on one the
    root's validation does not stand in for would be a cycle: no key."""
    tr = Translator(_bridge_template(key_waits_on="Other"), vendored)
    files = tr.render()
    assert tr.bridge_kms_key() is None
    assert tr.bridge_dropped_deps == set()
    key = _block(files["main.tf"], 'resource "aws_kms_key" "key"')
    assert "aws_lambda_invocation.other" in key


def test_a_stack_name_check_looser_than_the_validation_is_not_dropped(vendored):
    t = _bridge_template()
    t["Resources"]["Check"]["Properties"]["MaxLength"] = 24
    tr = Translator(t, vendored)
    tr.render()
    assert tr.bridge_kms_key() is None
    assert tr.bridge_dropped_deps == set()


def test_a_template_with_neither_gives_a_bridge_without_either(vendored):
    from idp_tf.static_files import bridge_tf

    t = _bridge_template(key_waits_on=None, with_bucket=False)
    del t["Resources"]["Group"]["Properties"]["KmsKeyId"]
    tr = Translator(t, vendored)
    tr.render()
    assert tr.bridge_kms_key() is None and tr.bridge_access_log_bucket() is None
    bridge = bridge_tf(None)
    assert "kms_key_id" not in bridge
    assert "aws_s3_bucket_logging" not in bridge


@pytest.mark.parametrize("vpc", [None, ("vpc_config {}", "true")])
def test_the_bridge_function_waits_for_its_role_to_be_passable(vpc):
    """A principal whose iam:PassRole reads the role's tags is refused CreateFunction
    for some seconds after the role is created, and the provider does not retry it."""
    from idp_tf.static_files import bridge_tf

    bridge = bridge_tf(None, vpc=vpc)
    function = _block(bridge, 'resource "aws_lambda_function" "cfn_bridge"')
    assert "time_sleep.cfn_bridge_iam" in function.split("depends_on", 1)[1]
    sleep = _block(bridge, 'resource "time_sleep" "cfn_bridge_iam"')
    assert 'create_duration = "30s"' in sleep
    assert "aws_lambda_function" not in sleep


_VPC = {
    "Fn::If": [
        "DeployInVPC",
        {
            "SecurityGroupIds": [{"Ref": "LambdaSecurityGroupId"}],
            "SubnetIds": {"Ref": "PrivateSubnetIds"},
        },
        {"Ref": "AWS::NoValue"},
    ]
}


def _vpc_bridge_template() -> dict:
    """``_bridge_template`` with the template's DeployInVPC shape: its function
    is attached to the VPC under ``!If [DeployInVPC, ..., NoValue]``."""
    t = _bridge_template()
    t["Parameters"] = {
        "DeployInVPC": {"Type": "String", "Default": "false"},
        "LambdaSecurityGroupId": {"Type": "String", "Default": ""},
        "PrivateSubnetIds": {"Type": "CommaDelimitedList", "Default": ""},
    }
    t["Conditions"] = {"DeployInVPC": {"Fn::Equals": [{"Ref": "DeployInVPC"}, "true"]}}
    t["Resources"]["CheckFunction"]["Properties"]["VpcConfig"] = _VPC
    return t


def test_the_bridge_is_in_the_vpc_under_the_templates_own_condition(vendored):
    """#2737: the bridge's vpc_config is the template functions' own, block for
    block, so it is attached exactly when DeployInVPC is true, and its role is
    given the Lambda VPC access policy under the same guard, which the
    function waits for."""
    from idp_tf.static_files import bridge_tf

    tr = Translator(_vpc_bridge_template(), vendored)
    files = tr.render()
    own = _block(files["main.tf"], 'resource "aws_lambda_function" "check_function"')
    vpc = tr.bridge_vpc_config()
    assert vpc is not None
    body, guard = vpc
    assert guard == "local.c_deploy_in_vpc"

    def lines(text: str) -> str:
        return "\n".join(line.strip() for line in text.strip().splitlines())

    assert lines(body) in lines(own)
    bridge = bridge_tf(None, vpc=vpc)
    fn = _block(bridge, 'resource "aws_lambda_function" "cfn_bridge"')
    assert 'dynamic "vpc_config"' in fn
    assert "for_each = (local.c_deploy_in_vpc) ? [1] : []" in fn
    assert re.search(r"subnet_ids\s+= var\.private_subnet_ids\n", fn)
    assert re.search(r"security_group_ids\s+= \[var\.lambda_security_group_id\]", fn)
    assert re.search(
        r"depends_on = \[[^\]]*aws_iam_role_policy_attachment\.cfn_bridge_vpc\]", fn
    )
    grant = _block(bridge, 'resource "aws_iam_role_policy_attachment" "cfn_bridge_vpc"')
    # Keyed by the policy's name, like the translated roles' attachments.
    assert re.search(
        r"for_each\s+= \(local\.c_deploy_in_vpc\) \? tomap\(\{ "
        r'"AWSLambdaVPCAccessExecutionRole" = "[^"]+" \}\) : tomap\(\{\}\)\n',
        grant,
    )
    assert re.search(r"policy_arn\s+= each\.value", grant)
    assert re.search(r"role\s+= aws_iam_role\.cfn_bridge\.name", grant)
    assert "policy/service-role/AWSLambdaVPCAccessExecutionRole" in grant
    assert "${local.pseudo.partition}" in grant


def test_the_bridge_takes_the_most_common_unconditional_vpc_config(vendored):
    """A function with a Condition of its own is not counted, and the majority
    shape wins over a function attached some other way."""
    t = _vpc_bridge_template()
    t["Conditions"]["Other"] = {"Fn::Equals": ["1", "2"]}
    other = {"SubnetIds": ["s9"], "SecurityGroupIds": ["g9"]}
    fn = t["Resources"]["CheckFunction"]
    t["Resources"]["Second"] = json.loads(json.dumps(fn))
    t["Resources"]["Odd"] = json.loads(json.dumps(fn))
    t["Resources"]["Odd"]["Properties"]["VpcConfig"] = other
    for i in range(3):
        cond = json.loads(json.dumps(fn))
        cond["Condition"] = "Other"
        cond["Properties"]["VpcConfig"] = other
        t["Resources"][f"Conditional{i}"] = cond
    tr = Translator(t, vendored)
    tr.render()
    vpc = tr.bridge_vpc_config()
    assert vpc is not None and vpc[1] == "local.c_deploy_in_vpc"
    assert "s9" not in vpc[0]


def test_an_unconditional_vpc_config_gives_an_unconditional_bridge(vendored):
    """A function always in the VPC: the bridge's block is a plain one and its
    grant has no condition."""
    from idp_tf.static_files import bridge_tf

    t = _vpc_bridge_template()
    t["Resources"]["CheckFunction"]["Properties"]["VpcConfig"] = _VPC["Fn::If"][1]
    tr = Translator(t, vendored)
    tr.render()
    vpc = tr.bridge_vpc_config()
    assert vpc is not None and vpc[1] == "true"
    assert vpc[0].startswith("vpc_config {") and "dynamic" not in vpc[0]
    bridge = bridge_tf(None, vpc=vpc)
    grant = _block(bridge, 'resource "aws_iam_role_policy_attachment" "cfn_bridge_vpc"')
    assert "count" not in grant and "?" not in grant
    assert re.search(r'for_each\s+= tomap\(\{ "AWSLambdaVPCAccessExecutionRole"', grant)
    fn = _block(bridge, 'resource "aws_lambda_function" "cfn_bridge"')
    assert re.search(r"^  vpc_config \{$", fn, re.M)


def test_a_vpc_config_the_bridge_cannot_use_is_reported(vendored):
    """A VpcConfig naming something that waits for a custom resource would be a
    cycle: the bridge stays out of the VPC, and the report says so."""
    t = _vpc_bridge_template()
    t["Resources"]["Sg"] = {
        "Type": "AWS::EC2::SecurityGroup",
        "DependsOn": "Other",
        "Properties": {"GroupDescription": "g", "VpcId": "vpc-1"},
    }
    t["Resources"]["CheckFunction"]["Properties"]["VpcConfig"] = {
        "SubnetIds": {"Ref": "PrivateSubnetIds"},
        "SecurityGroupIds": [{"Fn::GetAtt": ["Sg", "GroupId"]}],
    }
    tr = Translator(t, vendored)
    tr.render()
    assert tr.bridge_vpc_config() is None
    assert tr.bridge_vpc_config() is None
    notes = [w for w in tr.report.warnings if "bridge is not in the VPC" in w]
    assert notes == [
        "1 function(s) set a VpcConfig the custom-resource bridge cannot use "
        "without waiting for a custom resource, so the bridge is not in the VPC"
    ]


def test_a_template_with_no_function_in_a_vpc_gives_a_bridge_outside_it(vendored):
    from idp_tf.static_files import bridge_tf

    tr = Translator(_bridge_template(), vendored)
    tr.render()
    assert tr.bridge_vpc_config() is None
    bridge = bridge_tf(None, vpc=None)
    assert "vpc_config" not in bridge
    assert "cfn_bridge_vpc" not in bridge
    assert (
        "depends_on = [aws_iam_role_policy.cfn_bridge, time_sleep.cfn_bridge_iam]\n"
        in bridge
    )


def test_nested_modules_inherit_the_bridge_key_and_logging_bucket(vendored):
    child = {
        "Parameters": {"KeyArn": {"Type": "String"}},
        "Resources": {
            "Thing": {
                "Type": "Custom::Thing",
                "Properties": {"ServiceToken": "arn:fn"},
            }
        },
    }
    t = _bridge_template()
    t["Resources"]["Pattern"] = {
        "Type": "AWS::CloudFormation::Stack",
        "Properties": {
            "TemplateURL": "./p/.aws-sam/packaged.yaml",
            "Parameters": {"KeyArn": {"Fn::GetAtt": ["Key", "Arn"]}},
        },
    }
    tr = Translator(t, vendored, nested_loader=lambda url: child)
    files = tr.render()
    module = _block(files["main.tf"], 'module "pattern"')
    assert "cfn_bridge_kms_key_arn = aws_kms_key.key.arn" in module
    assert "cfn_bridge_access_log_bucket = aws_s3_bucket.logs.id" in module
    sub = tr.children["pattern"]
    sub_files = sub.render()
    for name in ("cfn_bridge_kms_key_arn", "cfn_bridge_access_log_bucket"):
        declared = _block(sub_files["variables.tf"], f'variable "{name}"')
        assert not re.search(r"^\s*default\s*=", declared, re.M), declared
    assert sub.bridge_kms_key() == "var.cfn_bridge_kms_key_arn"
    assert sub.bridge_access_log_bucket() == "var.cfn_bridge_access_log_bucket"
    # A root with neither passes null, and the child's bridge then has neither.
    bare = _bridge_template(key_waits_on=None, with_bucket=False)
    del bare["Resources"]["Group"]["Properties"]["KmsKeyId"]
    bare["Resources"]["Pattern"] = t["Resources"]["Pattern"]
    bare["Resources"]["Key2"] = {"Type": "AWS::KMS::Key", "Properties": {}}
    bare["Resources"]["Pattern"]["Properties"]["Parameters"] = {
        "KeyArn": {"Fn::GetAtt": ["Key2", "Arn"]}
    }
    tr2 = Translator(bare, vendored, nested_loader=lambda url: child)
    module2 = _block(tr2.render()["main.tf"], 'module "pattern"')
    assert "cfn_bridge_kms_key_arn = null" in module2
    assert "cfn_bridge_access_log_bucket = null" in module2
    assert tr2.children["pattern"].bridge_kms_key() is None
    assert tr2.children["pattern"].bridge_access_log_bucket() is None


def test_a_nested_parameter_left_out_with_novalue_takes_its_default(vendored):
    """CloudFormation applies the nested Default when the value is AWS::NoValue."""
    child = {
        "Parameters": {
            "Subnets": {"Type": "CommaDelimitedList", "Default": ""},
            "Name": {"Type": "String", "Default": "fallback"},
        },
        "Resources": {
            "Thing": {"Type": "Custom::Thing", "Properties": {"ServiceToken": "arn:fn"}}
        },
    }
    t = _bridge_template()
    t["Parameters"] = {
        **(t.get("Parameters") or {}),
        "Use": {"Type": "String", "Default": "false"},
        "Picked": {"Type": "CommaDelimitedList", "Default": ""},
    }
    t["Conditions"] = {
        **(t.get("Conditions") or {}),
        "UseIt": {"Fn::Equals": [{"Ref": "Use"}, "true"]},
    }
    no_value = {"Ref": "AWS::NoValue"}
    t["Resources"]["Pattern"] = {
        "Type": "AWS::CloudFormation::Stack",
        "Properties": {
            "TemplateURL": "./p/.aws-sam/packaged.yaml",
            "Parameters": {
                "Subnets": {
                    "Fn::If": [
                        "UseIt",
                        {"Fn::Join": [",", {"Ref": "Picked"}]},
                        no_value,
                    ]
                },
                "Name": {"Fn::If": ["UseIt", "given", no_value]},
            },
        },
    }
    tr = Translator(t, vendored, nested_loader=lambda url: child)
    module = _block(tr.render()["main.tf"], 'module "pattern"')
    assert "null" not in module.split("subnets", 1)[1].splitlines()[0], module
    assert re.search(r'subnets\s*=\s*compact\(split\(",", \(.* : ""\)\)\)', module), (
        module
    )
    assert re.search(r'name\s*=\s*\(.*"given" : "fallback"\)', module), module

    child["Parameters"]["Name"].pop("Default")
    with pytest.raises(TranslationError, match="no Default"):
        Translator(t, vendored, nested_loader=lambda url: child).render()


def test_the_bridge_bucket_aborts_incomplete_uploads_bucket_wide():
    from idp_tf.static_files import bridge_tf

    lifecycle = _block(
        bridge_tf(None), 'resource "aws_s3_bucket_lifecycle_configuration" "cfn_bridge"'
    )
    rule = lifecycle[lifecycle.index('id     = "abort-incomplete-uploads"') :]
    assert "filter {}" in rule
    assert "days_after_initiation = 1" in rule


def test_the_bridge_bucket_is_force_destroy_and_named_by_the_bridge_function():
    """``idp-cli delete --terraform`` leaves ``force_destroy`` buckets for
    destroy to empty, and that is what keeps the bridge's physical-ID records
    until every custom resource's Delete has run (idp_sdk ``state_buckets``).
    Destroy deletes the bucket after the function naming it, and every
    invocation depends on the function, so both halves are needed."""
    from idp_tf.static_files import bridge_tf

    bridge = bridge_tf(None)
    bucket = _block(bridge, 'resource "aws_s3_bucket" "cfn_bridge"')
    assert "force_destroy = true" in bucket
    function = _block(bridge, 'resource "aws_lambda_function" "cfn_bridge"')
    assert "BRIDGE_BUCKET = aws_s3_bucket.cfn_bridge.id" in function


def test_a_parameter_named_like_a_bridge_variable_does_not_collide(schema):
    t = queue(QueueName={"Ref": "CfnBridgeKmsKeyArn"})
    t["Parameters"] = {"CfnBridgeKmsKeyArn": {"Type": "String"}}
    files = render(t, schema)
    q = _resource(files["main.tf"], 'resource "aws_sqs_queue" "q"')
    assert "\n  name = var.param_cfn_bridge_kms_key_arn\n" in q, q


def _sse(bridge: str) -> str:
    return _block(
        bridge,
        'resource "aws_s3_bucket_server_side_encryption_configuration" "cfn_bridge"',
    )


def test_the_bridge_bucket_is_encrypted_with_the_key_when_there_is_one():
    """The bucket holds custom-resource responses (which can carry a handler's
    outputs) and the resource directory, so it takes the stack key the
    template's own buckets use, and the bridge role, which writes every
    object handlers and responses put there, may use the key through S3."""
    from idp_tf.static_files import bridge_tf

    key = "awscc_kms_key.key.arn"
    bridge = bridge_tf(None, kms_key=key)
    sse = _sse(bridge)
    assert re.search(r'^\s*sse_algorithm\s*=\s*"aws:kms"$', sse, re.M), sse
    assert re.search(rf"^\s*kms_master_key_id\s*=\s*{re.escape(key)}$", sse, re.M)
    assert re.search(r"^\s*bucket_key_enabled\s*=\s*true$", sse, re.M)
    assert "AES256" not in bridge
    policy = _block(bridge, 'resource "aws_iam_role_policy" "cfn_bridge"')
    grant = re.search(
        r'Action\s*=\s*\["kms:GenerateDataKey", "kms:Decrypt"\]\s*'
        rf"Resource\s*=\s*{re.escape(key)}\s*"
        r'Condition\s*=\s*\{ StringEquals = \{ "kms:ViaService" = '
        r'"s3\.\$\{local\.pseudo\.region\}\.\$\{local\.pseudo\.dns_suffix\}" \} \}',
        policy,
    )
    assert grant, policy


def test_the_bridge_bucket_keeps_sse_s3_without_a_key():
    from idp_tf.static_files import bridge_tf

    bridge = bridge_tf(None)
    assert re.search(r'^\s*sse_algorithm\s*=\s*"AES256"$', _sse(bridge), re.M)
    assert "kms" not in bridge.lower()


def _waf_logging_template(**extra) -> dict:
    return {
        "Resources": {
            "Acl": {
                "Type": "AWS::WAFv2::WebACL",
                "Properties": {
                    "Scope": "REGIONAL",
                    "DefaultAction": {"Block": {}},
                    "VisibilityConfig": {
                        "SampledRequestsEnabled": True,
                        "CloudWatchMetricsEnabled": True,
                        "MetricName": "m",
                    },
                },
            },
            "AclLogs": {
                "Type": "AWS::WAFv2::LoggingConfiguration",
                "Properties": {
                    "ResourceArn": {"Fn::GetAtt": ["Acl", "Arn"]},
                    "LogDestinationConfigs": [
                        "arn:partition:logs:region:account:log-group:aws-waf-logs-x"
                    ],
                    **extra,
                },
            },
        }
    }


def test_a_waf_logging_configuration_maps_to_the_aws_provider(vendored):
    main_tf = Translator(_waf_logging_template(), vendored).render()["main.tf"]
    block = _block(
        main_tf, 'resource "aws_wafv2_web_acl_logging_configuration" "acl_logs"'
    )
    assert "resource_arn = aws_wafv2_web_acl.acl.arn" in block
    assert re.search(r"log_destination_configs = \[\s*\"arn:", block), block


def test_a_waf_logging_setting_the_mapping_does_not_carry_fails(vendored):
    t = _waf_logging_template(RedactedFields=[{"UriPath": {}}])
    with pytest.raises(TranslationError, match="RedactedFields"):
        Translator(t, vendored).render()


# -- nested templates by their published S3 URL ---------------------------------


class _RecordingS3:
    def __init__(self, body: str):
        self.body, self.calls = body, []

    def download_file(self, bucket, key, target):
        self.calls.append((bucket, key))
        Path(target).write_text(self.body)


@pytest.mark.parametrize(
    ("url", "region"),
    [
        # what the publisher writes in us-east-1: the global endpoint, no region
        ("https://s3.amazonaws.com/bkt/pre/0.6/abc.template", "us-east-1"),
        ("https://s3.us-west-2.amazonaws.com/bkt/pre/0.6/abc.template", "us-west-2"),
        (
            "https://s3-eu-central-1.amazonaws.com/bkt/pre/0.6/abc.template",
            "eu-central-1",
        ),
    ],
)
def test_a_published_nested_template_url_is_read_from_its_region(
    tmp_path, monkeypatch, url, region
):
    import boto3
    from idp_tf.cli import s3_loader

    fake = _RecordingS3("AWSTemplateFormatVersion: '2010-09-09'\nResources: {}\n")
    seen = {}

    def client(service, region_name=None):
        seen["service"], seen["region"] = service, region_name
        return fake

    monkeypatch.setattr(boto3, "client", client)
    template = s3_loader(tmp_path / "cache")(url)
    assert template.get("Resources") == {}
    assert seen == {"service": "s3", "region": region}
    assert fake.calls == [("bkt", "pre/0.6/abc.template")]


def test_a_url_that_is_not_s3_is_still_refused(tmp_path):
    from idp_tf.cli import TranslationError, s3_loader

    with pytest.raises(TranslationError, match="cannot read nested TemplateURL"):
        s3_loader(tmp_path)("https://example.com/bkt/abc.template")


# ------------------------------------------------------------ template Rules
def _rules_template(rules: dict, **params) -> dict:
    return {
        "Parameters": {
            "Mode": {"Type": "String", "Default": "a"},
            "Name": {"Type": "String", "Default": ""},
            "Ids": {"Type": "CommaDelimitedList", "Default": ""},
            "Count": {"Type": "Number", "Default": 1},
            **params,
        },
        "Rules": rules,
        "Resources": {},
    }


def test_each_rule_assertion_becomes_a_plan_time_precondition(schema):
    files = render(
        _rules_template(
            {
                "NameWhenB": {
                    "RuleCondition": {"Fn::Equals": [{"Ref": "Mode"}, "b"]},
                    "Assertions": [
                        {
                            "Assert": {
                                "Fn::Not": [{"Fn::Equals": [{"Ref": "Name"}, ""]}]
                            },
                            "AssertDescription": "Name is required when Mode=b",
                        },
                        {"Assert": {"Fn::Equals": ["", {"Ref": "Name"}]}},
                    ],
                },
                "Always": {
                    "Assertions": [
                        {
                            "Assert": {"Fn::Equals": [{"Ref": "Count"}, 1]},
                            "AssertDescription": "Count must be 1",
                        }
                    ]
                },
            }
        ),
        schema,
    )
    rules = files["rules.tf"]
    named = _block(rules, 'resource "terraform_data" "cfn_rule_name_when_b"')
    checks = re.findall(
        r"precondition \{\n\s*condition = (.*)\n\s*error_message = (.*)\n", named
    )
    assert checks == [
        (
            '!(tostring(var.mode) == "b") || !(tostring(var.name) == "")',
            '"Name is required when Mode=b"',
        ),
        (
            '!(tostring(var.mode) == "b") || ("" == tostring(var.name))',
            '"Template rule NameWhenB failed."',
        ),
    ]
    always = _block(rules, 'resource "terraform_data" "cfn_rule_always"')
    assert (
        "condition = (tostring(var.count) == tostring(1))\n"
        '      error_message = "Count must be 1"'
    ) in always
    assert "rules.tf" not in render(queue(), schema)


def test_every_rule_function_the_translator_supports_renders(schema):
    def one(expr: dict) -> str:
        files = render(
            _rules_template({"R": {"Assertions": [{"Assert": expr}]}}), schema
        )
        return re.search(r"condition = (.*)\n", files["rules.tf"]).group(1)

    ids = "[for v in var.ids : tostring(v)]"
    mode_is = {"Fn::Equals": [{"Ref": "Mode"}, "a"]}
    assert one({"Fn::Contains": [["a", "b"], {"Ref": "Mode"}]}) == (
        'contains(["a", "b"], tostring(var.mode))'
    )
    assert one({"Fn::Contains": [{"Ref": "Ids"}, "x"]}) == f'contains({ids}, "x")'
    assert one({"Fn::EachMemberEquals": [{"Ref": "Ids"}, "x"]}) == (
        f'alltrue([for m in {ids} : m == "x"])'
    )
    assert one({"Fn::EachMemberIn": [{"Ref": "Ids"}, ["x", "y"]]}) == (
        f'alltrue([for m in {ids} : contains(["x", "y"], m)])'
    )
    assert one({"Fn::And": [mode_is, {"Fn::Or": [mode_is, mode_is]}]}) == (
        '((tostring(var.mode) == "a") && ((tostring(var.mode) == "a") || '
        '(tostring(var.mode) == "a")))'
    )
    assert one({"Fn::Equals": [{"Ref": "AWS::Region"}, "us-east-1"]}) == (
        '(tostring(local.pseudo.region) == "us-east-1")'
    )


@pytest.mark.parametrize(
    ("rule", "message"),
    [
        (
            {"Assertions": [{"Assert": {"Fn::Equals": [{"Fn::RefAll": "x"}, "y"]}}]},
            "unsupported rule operand",
        ),
        (
            {"Assertions": [{"Assert": {"Fn::ValueOf": ["Name", "Tag"]}}]},
            "unsupported rule function Fn::ValueOf",
        ),
        (
            {"Assertions": [{"Assert": {"Fn::If": ["C", "a", "b"]}}]},
            "unsupported rule function Fn::If",
        ),
        (
            {"Assertions": [{"Assert": {"Condition": "C"}}]},
            "unsupported rule function Condition",
        ),
        (
            {"Assertions": [{"Assert": {"Ref": "Mode"}}]},
            "unsupported rule function Ref",
        ),
        (
            {"Assertions": [{"Assert": {"Fn::Equals": [{"Ref": "Ids"}, ""]}}]},
            "Ids is a list",
        ),
        (
            {"Assertions": [{"Assert": {"Fn::Equals": [{"Ref": "Q"}, ""]}}]},
            "unsupported rule operand",
        ),
        (
            {"Assertions": [{"Assert": {"Fn::Equals": [{"Ref": "AWS::NoValue"}, ""]}}]},
            "unsupported rule operand",
        ),
        (
            {"Assertions": [{"Assert": {"Fn::Contains": [{"Ref": "Mode"}, "a"]}}]},
            "unsupported rule list operand",
        ),
        ({"Assertions": []}, "a rule needs Assertions"),
        ({"Assertion": []}, "unsupported rule keys"),
        ({"Assertions": [{"Description": "x"}]}, "unsupported assertion 0"),
    ],
)
def test_a_rule_the_translator_cannot_render_fails_the_translation(
    schema, rule, message
):
    t = _rules_template({"R": rule})
    t["Resources"] = queue()["Resources"]
    with pytest.raises(TranslationError, match=re.escape(message)):
        render(t, schema)


def test_a_rule_resource_name_may_not_shadow_a_resource(schema):
    t = _rules_template(
        {"Q": {"Assertions": [{"Assert": {"Fn::Equals": [{"Ref": "Mode"}, "a"]}}]}}
    )
    t["Resources"] = {"CfnRuleQ": queue()["Resources"]["Q"]}
    with pytest.raises(TranslationError, match="also a resource name"):
        render(t, schema)


def _vpc_tree(
    rules: dict, child_condition: dict, passed: Any, resources: dict | None = None
) -> str:
    """The parent's module block for a child whose condition reads VpcId."""
    child = {
        "Parameters": {"VpcId": {"Type": "String", "Default": ""}},
        "Conditions": {"InVpc": child_condition},
        "Resources": {},
    }
    parent = {
        "Parameters": {
            "DeployInVPC": {"Type": "String", "Default": "false"},
            "VpcId": {"Type": "String", "Default": ""},
        },
        "Conditions": {"DeployInVPC": {"Fn::Equals": [{"Ref": "DeployInVPC"}, "true"]}},
        "Rules": rules,
        "Resources": {
            "Pattern": {
                "Type": "AWS::CloudFormation::Stack",
                "Properties": {
                    "TemplateURL": "./p/.aws-sam/packaged.yaml",
                    "Parameters": {"VpcId": passed},
                },
            },
            **(resources or {}),
        },
    }
    from idp_tf.cli import VENDORED_SCHEMA

    tr = Translator(
        parent, AwsccSchema(VENDORED_SCHEMA), nested_loader=lambda url: child
    )
    return _block(tr.render()["main.tf"], 'module "pattern"')


NOT_EMPTY = {"Fn::Not": [{"Fn::Equals": [{"Ref": "VpcId"}, ""]}]}
VPC_RULE = {
    "RuleCondition": {"Fn::Equals": [{"Ref": "DeployInVPC"}, "true"]},
    "Assertions": [{"Assert": NOT_EMPTY}],
}
PASSED_IF_IN_VPC = {"Fn::If": ["DeployInVPC", {"Ref": "VpcId"}, ""]}


def test_a_rule_backed_emptiness_test_gets_a_plan_known_stand_in():
    """The pattern stack's VpcId: the parent's Rule refuses an empty VpcId when
    DeployInVPC holds, so the child's only question (is it empty?) is answered
    by the template and a VPC created in the same apply can be planned."""
    module = _vpc_tree({"R": VPC_RULE}, NOT_EMPTY, PASSED_IF_IN_VPC)
    assert 'vpc_id = (local.c_deploy_in_vpc ? var.vpc_id : "")' in module
    assert 'vpc_id__cond = (local.c_deploy_in_vpc ? "present" : "")' in module
    # Either operand order, and a rule with no RuleCondition at all.
    flipped = {"Fn::Not": [{"Fn::Equals": ["", {"Ref": "VpcId"}]}]}
    always = {"Assertions": [{"Assert": flipped}]}
    module = _vpc_tree({"R": always}, flipped, {"Ref": "VpcId"})
    assert 'vpc_id__cond = "present"' in module


UNCHANGED = 'vpc_id__cond = (local.c_deploy_in_vpc ? var.vpc_id : "")'


@pytest.mark.parametrize(
    ("rules", "child_condition", "passed", "expected"),
    [
        # No rule: nothing guarantees the value.
        ({}, NOT_EMPTY, PASSED_IF_IN_VPC, UNCHANGED),
        # The rule applies under a different condition than the branch taken.
        (
            {
                "R": {
                    "RuleCondition": {"Fn::Equals": [{"Ref": "DeployInVPC"}, "yes"]},
                    "Assertions": [{"Assert": NOT_EMPTY}],
                }
            },
            NOT_EMPTY,
            PASSED_IF_IN_VPC,
            UNCHANGED,
        ),
        # The rule asserts something other than non-emptiness.
        (
            {
                "R": {
                    "RuleCondition": VPC_RULE["RuleCondition"],
                    "Assertions": [
                        {"Assert": {"Fn::Equals": [{"Ref": "VpcId"}, "vpc-1"]}}
                    ],
                }
            },
            NOT_EMPTY,
            PASSED_IF_IN_VPC,
            UNCHANGED,
        ),
        # The rule's condition is not known to hold where the value is passed.
        ({"R": VPC_RULE}, NOT_EMPTY, {"Ref": "VpcId"}, "vpc_id__cond = var.vpc_id"),
        # The value is passed where the rule's condition does NOT hold.
        (
            {"R": VPC_RULE},
            NOT_EMPTY,
            {"Fn::If": ["DeployInVPC", "", {"Ref": "VpcId"}]},
            'vpc_id__cond = (local.c_deploy_in_vpc ? "" : var.vpc_id)',
        ),
        # The rule guarantees a different parameter.
        (
            {
                "R": {
                    "RuleCondition": VPC_RULE["RuleCondition"],
                    "Assertions": [
                        {
                            "Assert": {
                                "Fn::Not": [
                                    {"Fn::Equals": [{"Ref": "DeployInVPC"}, ""]}
                                ]
                            }
                        }
                    ],
                }
            },
            NOT_EMPTY,
            PASSED_IF_IN_VPC,
            UNCHANGED,
        ),
        # The child asks more than whether the value is empty.
        (
            {"R": VPC_RULE},
            {"Fn::Equals": [{"Ref": "VpcId"}, "vpc-1"]},
            PASSED_IF_IN_VPC,
            UNCHANGED,
        ),
        (
            {"R": VPC_RULE},
            {"Fn::And": [NOT_EMPTY, {"Fn::Equals": [{"Ref": "VpcId"}, "vpc-1"]}]},
            PASSED_IF_IN_VPC,
            UNCHANGED,
        ),
    ],
)
def test_an_emptiness_input_without_a_rule_guarantee_keeps_its_value(
    rules, child_condition, passed, expected
):
    assert expected in _vpc_tree(rules, child_condition, passed)


def test_a_resource_value_without_a_rule_guarantee_stays_opaque():
    """A resource's id is never empty, so the stand-in for one with no rule
    behind it is the opaque placeholder every ``__cond`` input gets."""
    module = _vpc_tree(
        {"R": VPC_RULE},
        NOT_EMPTY,
        {"Fn::If": ["DeployInVPC", {"Ref": "Vpc"}, ""]},
        resources={"Vpc": {"Type": "AWS::SQS::Queue", "Properties": {}}},
    )
    assert 'vpc_id__cond = (local.c_deploy_in_vpc ? "opaque-Vpc" : "")' in module


def test_a_list_parameter_is_never_given_the_emptiness_stand_in():
    """A list-typed child parameter keeps the text-to-list conversion its
    ``__cond`` input always had, even when its condition compares it with ""."""
    child = {
        "Parameters": {"Ids": {"Type": "CommaDelimitedList", "Default": ""}},
        "Conditions": {"Has": {"Fn::Not": [{"Fn::Equals": [{"Ref": "Ids"}, ""]}]}},
        "Resources": {},
    }
    parent = {
        "Parameters": {"Ids": {"Type": "String", "Default": ""}},
        "Rules": {
            "R": {
                "Assertions": [
                    {"Assert": {"Fn::Not": [{"Fn::Equals": [{"Ref": "Ids"}, ""]}]}}
                ]
            }
        },
        "Resources": {
            "Pattern": {
                "Type": "AWS::CloudFormation::Stack",
                "Properties": {
                    "TemplateURL": "./p/.aws-sam/packaged.yaml",
                    "Parameters": {"Ids": {"Ref": "Ids"}},
                },
            }
        },
    }
    from idp_tf.cli import VENDORED_SCHEMA

    tr = Translator(
        parent, AwsccSchema(VENDORED_SCHEMA), nested_loader=lambda url: child
    )
    module = _block(tr.render()["main.tf"], 'module "pattern"')
    assert 'ids__cond = compact(split(",", var.ids))' in module


# ---------------------------------- a supplied deployment key (#2016)
#: The two shapes of the CustomerManagedKmsKeyArn check: the image bootstrap's
#: kms-key-check mode, and the function of its own that published releases have.
KEY_CHECK_SHAPES = {
    "bootstrap-mode": {
        "Type": "Custom::IdpImageBootstrap",
        "Properties": {"Mode": "kms-key-check"},
    },
    "own-function": {"Type": "Custom::CustomerManagedKmsKeyCheck", "Properties": {}},
}


@pytest.fixture(params=sorted(KEY_CHECK_SHAPES))
def key_check_shape(request) -> str:
    return request.param


def _supplied_key_template(shape: str = "bootstrap-mode") -> dict:
    """The main template's shape: a key created only when no ARN is supplied,
    a check that echoes the ARN and that the key waits on, and a log group and a
    bucket that use the supplied ARN (through the check) or the created key."""
    t = _bridge_template(key_waits_on=["Check", "KeyCheck"], with_bucket=False)
    t["Parameters"] = {"KeyArnParam": {"Type": "String", "Default": ""}}
    t["Conditions"] = {
        "UseSupplied": {"Fn::Not": [{"Fn::Equals": [{"Ref": "KeyArnParam"}, ""]}]},
        "CreateOwn": {"Fn::Equals": [{"Ref": "KeyArnParam"}, ""]},
    }
    r = t["Resources"]
    r["KeyCheck"] = {
        "Type": KEY_CHECK_SHAPES[shape]["Type"],
        "Properties": {
            **KEY_CHECK_SHAPES[shape]["Properties"],
            "ServiceToken": {"Fn::GetAtt": ["CheckFunction", "Arn"]},
            "KeyArn": {"Ref": "KeyArnParam"},
        },
    }
    r["Key"]["Condition"] = "CreateOwn"
    chosen_arn = {
        "Fn::If": [
            "UseSupplied",
            {"Fn::GetAtt": ["KeyCheck", "KeyArn"]},
            {"Fn::GetAtt": ["Key", "Arn"]},
        ]
    }
    r["Group"]["Properties"]["KmsKeyId"] = chosen_arn
    r["Data"] = {
        "Type": "AWS::S3::Bucket",
        "Properties": {
            "BucketEncryption": {
                "ServerSideEncryptionConfiguration": [
                    {
                        "ServerSideEncryptionByDefault": {
                            "SSEAlgorithm": "aws:kms",
                            "KMSMasterKeyID": {
                                "Fn::If": [
                                    "UseSupplied",
                                    {"Fn::GetAtt": ["KeyCheck", "KeyArn"]},
                                    {"Ref": "Key"},
                                ]
                            },
                        }
                    }
                ]
            }
        },
    }
    return t


def test_a_supplied_key_reads_the_parameter_not_the_checks_result(
    vendored, key_check_shape
):
    """The check echoes its KeyArn, so Terraform reads the variable: nothing
    waits for the invocation, and the value is known at plan."""
    tr = Translator(_supplied_key_template(key_check_shape), vendored)
    main = tr.render()["main.tf"]
    group = _block(main, 'resource "aws_cloudwatch_log_group" "group"')
    assert (
        "kms_key_id = (local.c_use_supplied ? var.key_arn_param : "
        "one(aws_kms_key.key[*].arn))"
    ) in group
    assert "aws_lambda_invocation.key_check" not in group


def test_a_key_reference_through_fn_if_is_still_an_arn_for_s3(
    vendored, key_check_shape
):
    """``Ref`` on a key is its id; the provider's S3 encryption takes an ARN,
    on each branch of a conditional reference alike."""
    tr = Translator(_supplied_key_template(key_check_shape), vendored)
    main = tr.render()["main.tf"]
    assert (
        "kms_master_key_id = (local.c_use_supplied ? var.key_arn_param : "
        "one(aws_kms_key.key[*].arn))"
    ) in main


def test_the_bridge_uses_a_conditional_key_and_drops_the_checks_edge(
    vendored, key_check_shape
):
    tr = Translator(_supplied_key_template(key_check_shape), vendored)
    files = tr.render()
    assert tr.bridge_kms_key() == (
        "(local.c_use_supplied ? var.key_arn_param : one(aws_kms_key.key[*].arn))"
    )
    assert tr.bridge_dropped_deps == {("Key", "Check"), ("Key", "KeyCheck")}
    key = _block(files["main.tf"], 'resource "aws_kms_key" "key"')
    assert "aws_lambda_invocation.key_check" not in key
    assert any(
        "DependsOn KeyCheck left out" in w and "creation-fixed" in w
        for w in tr.report.warnings
    )


def test_another_bootstrap_mode_is_not_an_echoed_key_check(vendored):
    """Only the kms-key-check mode echoes KeyArn: a bootstrap resource in another
    mode is read through the invocation, like any custom resource."""
    t = _supplied_key_template("bootstrap-mode")
    t["Resources"]["KeyCheck"]["Properties"]["Mode"] = "copy"
    tr = Translator(t, vendored)
    group = _block(
        tr.render()["main.tf"], 'resource "aws_cloudwatch_log_group" "group"'
    )
    assert "var.key_arn_param" not in group


def test_a_conditional_value_with_a_novalue_branch_is_not_the_bridges_key(vendored):
    t = _bridge_template(key_waits_on=None, with_bucket=False)
    t["Conditions"] = {"C": {"Fn::Equals": ["a", "a"]}}
    t["Resources"]["Group"]["Properties"]["KmsKeyId"] = {
        "Fn::If": ["C", {"Fn::GetAtt": ["Key", "Arn"]}, {"Ref": "AWS::NoValue"}]
    }
    tr = Translator(t, vendored)
    tr.render()
    assert tr.bridge_kms_key() is None


def _stage_logging_template(destination: Any, conditional: bool = False) -> dict:
    setting = {"DestinationArn": destination, "Format": "{}"}
    return {
        "Conditions": {"Logs": {"Fn::Equals": ["a", "a"]}},
        "Resources": {
            "Logs": {"Type": "AWS::Logs::LogGroup", "Properties": {}},
            "Stage": {
                "Type": "AWS::ApiGateway::Stage",
                "Properties": {
                    "RestApiId": "api",
                    "StageName": "api",
                    "AccessLogSetting": (
                        {"Fn::If": ["Logs", setting, {"Ref": "AWS::NoValue"}]}
                        if conditional
                        else setting
                    ),
                },
            },
            # The same GetAtt where the consumer needs CloudFormation's form.
            "Param": {
                "Type": "AWS::SSM::Parameter",
                "Properties": {"Type": "String", "Value": {"Fn::GetAtt": "Logs.Arn"}},
            },
        },
    }


@pytest.mark.parametrize("conditional", [False, True], ids=["plain", "fn-if"])
@pytest.mark.parametrize(
    "getatt", [{"Fn::GetAtt": ["Logs", "Arn"]}, {"Fn::GetAtt": "Logs.Arn"}]
)
def test_a_stage_access_log_destination_is_the_bare_log_group_arn(
    vendored, conditional, getatt
):
    """#2006: API Gateway stores the stage's access-log destination without the
    ``:*`` CloudFormation's log-group Arn carries, so writing that form re-plans
    after every apply. Only that property loses the suffix."""
    main_tf = Translator(
        _stage_logging_template(getatt, conditional), vendored
    ).render()["main.tf"]
    stage = _block(main_tf, 'resource "aws_api_gateway_stage" "stage"')
    (line,) = [ln.strip() for ln in stage.splitlines() if "destination_arn" in ln]
    assert line == "destination_arn = aws_cloudwatch_log_group.logs.arn", line
    param = _block(main_tf, 'resource "aws_ssm_parameter" "param"')
    assert 'value = "${aws_cloudwatch_log_group.logs.arn}:*"' in param, param


def test_a_stage_destination_that_is_not_a_log_group_arn_is_left_alone(vendored):
    firehose = (
        "arn:aws:firehose:us-east-1:111122223333:deliverystream/amazon-apigateway-x"
    )
    main_tf = Translator(_stage_logging_template(firehose), vendored).render()[
        "main.tf"
    ]
    stage = _block(main_tf, 'resource "aws_api_gateway_stage" "stage"')
    assert f'destination_arn = "{firehose}"' in stage, stage


def test_under_awscc_mode_the_stage_destination_trims_cloud_controls_suffix(vendored):
    """``--mode awscc`` makes the log group awscc_logs_log_group, whose arn is
    Cloud Control's and so already CloudFormation's ``:*`` form."""
    template = _stage_logging_template({"Fn::GetAtt": ["Logs", "Arn"]})
    main_tf = Translator(template, vendored, mode="awscc").render()["main.tf"]
    stage = _block(main_tf, 'resource "awscc_apigateway_stage" "stage"')
    (line,) = [ln.strip() for ln in stage.splitlines() if "destination_arn" in ln]
    assert line == 'destination_arn = trimsuffix(awscc_logs_log_group.logs.arn, ":*")'
    param = _block(main_tf, 'resource "awscc_ssm_parameter" "param"')
    assert "value = awscc_logs_log_group.logs.arn" in param, param


def test_a_stage_destination_naming_another_type_keeps_its_arn(vendored):
    """Only a log group's Arn carries the suffix; any other resource's GetAtt Arn
    (a Firehose stream in a real template) is written as it is."""
    template = _stage_logging_template({"Fn::GetAtt": ["Queue", "Arn"]})
    template["Resources"]["Queue"] = {"Type": "AWS::SQS::Queue", "Properties": {}}
    main_tf = Translator(template, vendored).render()["main.tf"]
    stage = _block(main_tf, 'resource "aws_api_gateway_stage" "stage"')
    assert "destination_arn = aws_sqs_queue.queue.arn" in stage, stage


@pytest.mark.parametrize("mode", ["aws", "hybrid", "awscc"])
def test_the_internal_bare_arn_attribute_is_refused_on_other_types(vendored, mode):
    from idp_tf.translate import BARE_ARN_ATTR

    template = _stage_logging_template({"Fn::GetAtt": ["Queue", BARE_ARN_ATTR]})
    template["Resources"]["Queue"] = {"Type": "AWS::SQS::Queue", "Properties": {}}
    with pytest.raises(TranslationError):
        Translator(template, vendored, mode=mode).render()
