"""Upgrade safety and completeness: the stateful address list, create-only
properties fed by custom resources, ``moved`` blocks, and every property value
reaching the Terraform it became."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import NoReturn

import pytest
from idp_tf import completeness, create_only, moved, safety, translate
from idp_tf.awscc_schema import AwsccSchema, awscc_type_name
from idp_tf.cli import VENDORED_SCHEMA, main, render_tree, tree_checks, tree_resources
from idp_tf.hcl import norm
from idp_tf.translate import Translator

#: Set by ``make terraform-binary-tests`` (a step of ``make terraform-check``, so
#: both CIs) once the gate has filled the cache. There a missing binary or provider
#: is a failure, not a skip: a skip would let these tests stop running unnoticed,
#: which is how they came to run in neither CI.
REQUIRE_TERRAFORM_CACHE = os.environ.get("IDP_REQUIRE_TERRAFORM_CACHE") == "1"


def _no_terraform(reason: str) -> NoReturn:
    """Skip for want of the binary cache, or fail where it is required."""
    if REQUIRE_TERRAFORM_CACHE:
        pytest.fail(f"IDP_REQUIRE_TERRAFORM_CACHE=1, but {reason}")
    pytest.skip(reason)


REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def schema() -> AwsccSchema:
    return AwsccSchema(VENDORED_SCHEMA)


def translated(template: dict, schema: AwsccSchema) -> Translator:
    tr = Translator(template, schema)
    tr.render()
    render_tree(tr)
    return tr


FN = {
    "Type": "AWS::Lambda::Function",
    "Properties": {
        "Role": "arn:x",
        "Code": {"S3Bucket": "b", "S3Key": "k"},
        "Handler": "index.handler",
        "Runtime": "python3.12",
    },
}


def kb_fragment() -> dict:
    """The shape measured live: a custom resource creates the knowledge base, an
    SSM parameter passes its id on, and the data source takes it as the
    create-only KnowledgeBaseId."""
    return {
        "Resources": {
            "Fn": FN,
            "KbCustom": {
                "Type": "Custom::S3VectorsKnowledgeBase",
                "Properties": {
                    "ServiceToken": {"Fn::GetAtt": ["Fn", "Arn"]},
                    "RoleArn": "arn:role",
                },
            },
            "KnowledgeBase": {
                "Type": "AWS::SSM::Parameter",
                "Properties": {
                    "Type": "String",
                    "Value": {"Fn::GetAtt": ["KbCustom", "KnowledgeBaseId"]},
                },
            },
            "S3DataSource": {
                "Type": "AWS::Bedrock::DataSource",
                "Properties": {
                    "Name": "ds",
                    "KnowledgeBaseId": {"Fn::GetAtt": ["KnowledgeBase", "Value"]},
                    "DataSourceConfiguration": {
                        "Type": "S3",
                        "S3Configuration": {"BucketArn": "arn:aws:s3:::b"},
                    },
                },
            },
        }
    }


# ------------------------------------------------------------------ A: stateful
def test_stateful_addresses_are_computed_from_the_type_list(schema):
    t = {
        "Resources": {
            "B": {"Type": "AWS::S3::Bucket", "Properties": {}},
            "Q": {"Type": "AWS::SQS::Queue", "Properties": {}},
            "T": {
                "Type": "AWS::DynamoDB::Table",
                "Condition": "C",
                "Properties": {
                    "KeySchema": [{"AttributeName": "k", "KeyType": "HASH"}],
                    "AttributeDefinitions": [
                        {"AttributeName": "k", "AttributeType": "S"}
                    ],
                },
            },
        },
        "Conditions": {"C": {"Fn::Equals": ["a", "a"]}},
    }
    tr = translated(t, schema)
    assert safety.stateful_addresses(tr) == [
        "aws_dynamodb_table.t",
        "aws_s3_bucket.b",
    ]


def test_the_stateful_and_not_stateful_lists_do_not_overlap():
    assert not set(safety.STATEFUL_TYPES) & set(safety.NOT_STATEFUL)


def test_a_parameter_with_a_second_writer_is_stateful(schema):
    t = {
        "Resources": {
            "SettingsParameter": {
                "Type": "AWS::SSM::Parameter",
                "Properties": {"Type": "String", "Value": "{}"},
            },
            "Other": {
                "Type": "AWS::SSM::Parameter",
                "Properties": {"Type": "String", "Value": "x"},
            },
        }
    }
    tr = translated(t, schema)
    assert safety.stateful_addresses(tr) == ["awscc_ssm_parameter.settings_parameter"]


# --------------------------------------------- B: create-only from custom output
def test_a_custom_output_reaching_a_stateful_create_only_property_fails(
    schema, monkeypatch
):
    monkeypatch.setattr(translate, "STABLE_CUSTOM_OUTPUTS", {})
    tr = translated(kb_fragment(), schema)
    errors, _, edges = tree_checks(tr)
    (edge,) = [e for e in edges if e.logical_id == "S3DataSource"]
    assert edge.prop == "KnowledgeBaseId"
    assert edge.sources == ("KbCustom",)
    assert edge.stateful and not edge.handled
    assert any("STABLE_CUSTOM_OUTPUTS" in e and "S3DataSource" in e for e in errors)


def test_a_stable_output_is_ignored_and_replaced_only_by_its_other_inputs(
    schema,
):
    tr = translated(kb_fragment(), schema)
    errors, stale, edges = tree_checks(tr)
    assert not errors, errors
    assert [e.handled for e in edges if e.logical_id == "S3DataSource"] == [True]
    main_tf = tr.emitted["S3DataSource"]
    assert "ignore_changes = [knowledge_base_id]" in main_tf
    assert (
        "replace_triggered_by = [terraform_data.s3_data_source_knowledge_base_id_key]"
        in main_tf
    )
    key = main_tf[: main_tf.index('resource "awscc_bedrock_data_source"')]
    # The key reads the custom resource's name, not its unknown output, and
    # goes through the SSM parameter to the value it carries.
    assert 'input = "custom-resource:KbCustom.KnowledgeBaseId"' in key
    assert "aws_lambda_invocation" not in key and "awscc_ssm_parameter" not in key


def test_a_not_stateful_edge_is_reported_without_failing(schema):
    t = {
        "Resources": {
            "Fn": FN,
            "Lower": {
                "Type": "Custom::GetLowercase",
                "Properties": {
                    "ServiceToken": {"Fn::GetAtt": ["Fn", "Arn"]},
                    "InputString": "ABC",
                },
            },
            "Group": {
                "Type": "AWS::Logs::LogGroup",
                "Properties": {"LogGroupName": {"Fn::GetAtt": ["Lower", "Out"]}},
            },
        }
    }
    tr = translated(t, schema)
    errors, _, edges = tree_checks(tr)
    assert not errors, errors
    assert [(e.logical_id, e.prop, e.stateful) for e in edges] == [
        ("Group", "LogGroupName", False)
    ]


def test_a_value_that_is_not_create_only_is_no_edge(schema):
    t = kb_fragment()
    ds = t["Resources"]["S3DataSource"]["Properties"]
    ds["KnowledgeBaseId"] = "fixed"
    ds["Description"] = {"Fn::GetAtt": ["KbCustom", "KnowledgeBaseId"]}
    tr = translated(t, schema)
    assert [e for e in safety.custom_output_edges(tr)] == []


# ------------------------------------- B2: types Cloud Control cannot update
def eic_fragment(**props) -> dict:
    """An EventInvokeConfig the way the templates write one: OnFailure set,
    OnSuccess unset, which Lambda reads back as an empty object (#2183)."""
    return {
        "Resources": {
            "Fn": FN,
            "Dlq": {"Type": "AWS::SQS::Queue", "Properties": {}},
            "Eic": {
                "Type": "AWS::Lambda::EventInvokeConfig",
                "Properties": {
                    "FunctionName": {"Ref": "Fn"},
                    "Qualifier": "$LATEST",
                    "MaximumRetryAttempts": 2,
                    "DestinationConfig": {
                        "OnFailure": {"Destination": {"Fn::GetAtt": ["Dlq", "Arn"]}}
                    },
                    **props,
                },
            },
        }
    }


def _lifecycle(block: str) -> str:
    return block[block.index("lifecycle {") :]


def test_an_event_invoke_config_is_replaced_rather_than_updated(schema):
    tr = translated(eic_fragment(), schema)
    main_tf = tr.emitted["Eic"]
    head, resource = main_tf.split('resource "awscc_lambda_event_invoke_config"')
    life = _lifecycle(resource)
    # Every settable property is ignored by the update and drives a replacement
    # through the key, so awscc never sends Cloud Control an update.
    assert "ignore_changes = [maximum_retry_attempts, destination_config]" in life
    assert "replace_triggered_by = [terraform_data.eic_settings_key]" in life
    assert 'resource "terraform_data" "eic_settings_key"' in head
    assert "maximum_retry_attempts = 2" in head
    assert "destination_config" in head and "awscc_sqs_queue.dlq.arn" in head
    # The create-only properties replace the resource anyway; they stay out
    # of both lists so their own diff still reads as one.
    assert "function_name" not in life and "qualifier" not in life
    assert "function_name" not in head and "qualifier" not in head


def test_a_conditional_event_invoke_config_keys_on_its_own_instance(schema):
    t = eic_fragment()
    t["Conditions"] = {"On": {"Fn::Equals": ["a", "a"]}}
    t["Resources"]["Eic"]["Condition"] = "On"
    main_tf = translated(t, schema).emitted["Eic"]
    head, resource = main_tf.split('resource "awscc_lambda_event_invoke_config"')
    assert "count = " in head and "count = " in resource
    assert (
        "replace_triggered_by = [terraform_data.eic_settings_key[count.index]]"
        in _lifecycle(resource)
    )


# ------------------------------------------------------- whole standard template
@pytest.fixture(scope="module")
def standard(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("std") / "m"
    args = [
        str(REPO / "template.yaml"),
        "--offline",
        "--out",
        str(out),
        "--label-template",
        str(REPO / "template.yaml"),
        "--version",
        "0.0.0",
    ]
    assert main(args) == 0
    return out


def test_the_manifest_lists_stateful_addresses_beyond_the_retained_ones(standard):
    meta = json.loads((standard / "idp-terraform.json").read_text())
    stateful = set(meta["statefulAddresses"])
    assert "aws_cognito_user_pool.user_pool" in stateful
    assert "aws_dynamodb_table.tracking_table" in stateful
    # The resource the live upgrade replaced; no DeletionPolicy retains it.
    ds = "module.documentkb.awscc_bedrock_data_source.s3_data_source"
    assert ds in stateful and ds not in meta["retainedAddresses"]


def test_every_stateful_edge_in_the_standard_template_is_handled(standard):
    meta = json.loads((standard / "idp-terraform.json").read_text())
    edges = meta["customOutputEdges"]
    assert edges, "no custom-output edge left; drop the STABLE_CUSTOM_OUTPUTS rows"
    assert all(e["handled"] for e in edges if e["stateful"]), edges
    # Propagation crosses module boundaries: a root resource reads a nested
    # stack's output that is a custom resource's.
    assert any("PATTERNSTACK:BDAOCRProject" in e["sources"] for e in edges)
    text = (standard / "modules" / "documentkb" / "main.tf").read_text()
    # The written module is laid out by `terraform fmt`'s rules: `=` may be padded.
    assert re.search(r"^\s*ignore_changes\s+= \[knowledge_base_id\]$", text, re.M)


def test_no_declaration_is_stale_for_the_standard_template(standard):
    """Each declaration names something in the standard template; a variant may
    remove what one describes, so only this template's run is held to it."""
    from idp_tf.cli import local_loader
    from idp_tf.expand import expand, load_template, offline_placeholders

    t = expand(offline_placeholders(load_template(REPO / "template.yaml")))
    tr = Translator(t, AwsccSchema(VENDORED_SCHEMA), nested_loader=local_loader(REPO))
    tr.directory_readers = True
    tr.render()
    render_tree(tr)
    errors, stale, _ = tree_checks(tr)
    assert not errors and not stale, (errors, stale)


def test_the_vendored_create_only_list_matches_cfn_lint_when_installed():
    pytest.importorskip("cfnlint")
    from cfnlint.schema import PROVIDER_SCHEMA_MANAGER

    data = json.loads((VENDORED_SCHEMA.parent / "create_only.json").read_text())
    differing = []
    for cfn_type, paths in data["types"].items():
        schema = PROVIDER_SCHEMA_MANAGER.get_resource_schema("us-east-1", cfn_type)
        live = sorted(
            p.removeprefix("/properties/")
            for p in schema.schema.get("createOnlyProperties", [])
        )
        if live != paths:
            differing.append(cfn_type)
    if differing:
        pytest.skip(
            f"installed cfn-lint differs for {differing}; the vendored list records "
            f"{data['source']}. Run scripts/refresh_create_only.py with the pinned one"
        )


# ------------------------------------------------------------------ C: moved
def entry(stack, lid, cfn_type, addresses):
    return {
        "stack": stack,
        "logicalId": lid,
        "cfnType": cfn_type,
        "address": addresses[0],
        "addresses": addresses,
    }


BUCKET_OLD = entry(
    "PATTERNSTACK",
    "InputBucket",
    "AWS::S3::Bucket",
    [
        "module.patternstack.aws_s3_bucket.input_bucket",
        "module.patternstack.aws_s3_bucket_versioning.input_bucket_versioning",
    ],
)
BUCKET_NEW = entry(
    "",
    "InputBucket",
    "AWS::S3::Bucket",
    ["aws_s3_bucket.input_bucket", "aws_s3_bucket_versioning.input_bucket_versioning"],
)


def test_a_move_between_nested_stacks_is_inferred_with_its_companions():
    result = moved.plan_moves({"resources": [BUCKET_OLD]}, [BUCKET_NEW], {})
    assert result.moves == [
        (
            "module.patternstack.aws_s3_bucket.input_bucket",
            "aws_s3_bucket.input_bucket",
        ),
        (
            "module.patternstack.aws_s3_bucket_versioning.input_bucket_versioning",
            "aws_s3_bucket_versioning.input_bucket_versioning",
        ),
    ]


def test_an_ambiguous_move_is_not_inferred():
    other = entry(
        "OTHER", "InputBucket", "AWS::S3::Bucket", ["module.other.x.input_bucket"]
    )
    result = moved.plan_moves({"resources": [BUCKET_OLD]}, [BUCKET_NEW, other], {})
    assert result.moves == []


def test_a_declared_rename_moves_the_resource_and_renames_its_companions():
    old = entry(
        "",
        "Tracking",
        "AWS::DynamoDB::Table",
        ["aws_dynamodb_table.tracking", "time_static.tracking_name_suffix"],
    )
    new = entry(
        "",
        "TrackingTable",
        "AWS::DynamoDB::Table",
        ["aws_dynamodb_table.tracking_table", "time_static.tracking_table_name_suffix"],
    )
    renames = {"Tracking": {"from": "Tracking", "to": "TrackingTable", "reason": "r"}}
    result = moved.plan_moves({"resources": [old]}, [new], renames)
    assert result.moves == [
        ("aws_dynamodb_table.tracking", "aws_dynamodb_table.tracking_table"),
        ("time_static.tracking_name_suffix", "time_static.tracking_table_name_suffix"),
    ]
    # Without the table it is a delete and a create, which the plan guard refuses.
    assert moved.plan_moves({"resources": [old]}, [new], {}).moves == []


def test_a_renamed_nested_stack_moves_as_one_module():
    old = [
        entry("KB", "KB", "AWS::CloudFormation::Stack", ["module.kb"]),
        entry("KB", "T", "AWS::DynamoDB::Table", ["module.kb.aws_dynamodb_table.t"]),
    ]
    old[0]["stack"] = ""
    new = [
        entry("", "DOCUMENTKB", "AWS::CloudFormation::Stack", ["module.documentkb"]),
        entry(
            "DOCUMENTKB",
            "T",
            "AWS::DynamoDB::Table",
            ["module.documentkb.aws_dynamodb_table.t"],
        ),
    ]
    renames = {"KB": {"from": "KB", "to": "DOCUMENTKB", "reason": "r"}}
    result = moved.plan_moves({"resources": old}, new, renames)
    assert result.moves == [("module.kb", "module.documentkb")]


def test_a_type_change_is_reported_not_moved():
    new = dict(BUCKET_NEW, cfnType="AWS::S3Express::DirectoryBucket")
    result = moved.plan_moves({"resources": [BUCKET_NEW]}, [new], {})
    assert result.moves == [] and "different type" in result.warnings[0]


def test_a_rename_naming_nothing_fails():
    renames = {"A": {"from": "A", "to": "Nowhere", "reason": "r"}}
    result = moved.plan_moves({}, [BUCKET_NEW], renames)
    assert "has no Nowhere" in result.errors[0]


def test_earlier_moves_are_kept_and_one_whose_source_exists_again_is_dropped():
    previous = {
        "moves": [
            {"from": "aws_x.a", "to": "aws_x.b"},
            {"from": "aws_y.c", "to": "aws_y.d"},
        ]
    }
    live = {"aws_x.b", "aws_y.c", "aws_y.d"}
    kept, warnings = moved.carry_history(previous, [("aws_x.b0", "aws_x.b")], live)
    assert kept == [("aws_x.a", "aws_x.b"), ("aws_x.b0", "aws_x.b")]
    assert "aws_y.c exists again" in warnings[0]


def test_a_chain_of_moves_is_followed_to_a_live_address():
    previous = {"moves": [{"from": "aws_x.a", "to": "aws_x.b"}]}
    kept, _ = moved.carry_history(previous, [("aws_x.b", "aws_x.c")], {"aws_x.c"})
    assert kept == [("aws_x.a", "aws_x.b"), ("aws_x.b", "aws_x.c")]


def test_the_committed_rename_table_loads():
    assert isinstance(moved.load_renames(), dict)


def _cached_terraform():
    cache = Path(
        os.environ.get("TERRAFORM_CHECK_CACHE", "~/.cache/idp-terraform-check")
    ).expanduser()
    # The oldest cached release, by version number (a string sort puts 1.7.5
    # after 1.17.1): the floor `required_version` admits, which is the release
    # the deployments still to be upgraded are most likely to be running.
    found = sorted(
        cache.glob("bin/terraform/*/*/terraform"),
        key=lambda p: tuple(int(n) for n in p.parents[1].name.split(".")),
    )
    plugins = cache / "plugins"
    if not found or not (plugins / "registry.terraform.io").is_dir():
        return None
    return found[0], plugins


def _validate(root: Path) -> dict:
    cached = _cached_terraform()
    if cached is None:
        _no_terraform(
            "no cached terraform binary and providers; run `make terraform-check`"
        )
    exe, plugins = cached
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "_tf_gate_for_moved", REPO / "scripts" / "terraform_check.py"
    )
    assert spec and spec.loader
    gate = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = gate
    spec.loader.exec_module(gate)
    (root / gate.OVERRIDE_FILE).write_text(gate.override_tf(gate.gate_providers([])))
    env = {**os.environ, "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1"}
    env.pop("TF_CLI_ARGS", None)
    init = subprocess.run(  # nosec B603 - fixed argv, no shell
        [
            str(exe),
            "init",
            "-backend=false",
            "-input=false",
            "-no-color",
            f"-plugin-dir={plugins}",
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if init.returncode != 0:
        _no_terraform(
            f"offline init failed (provider cache incomplete?): {init.stderr}"
        )
    out = subprocess.run(  # nosec B603 - fixed argv, no shell
        [str(exe), "validate", "-json", "-no-color"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return json.loads(out.stdout)


def test_moves_from_a_previous_release_are_written_and_validate(standard, tmp_path):
    """A nested-stack move (inferred) and a logical-id rename (declared) against
    the real standard module, then ``terraform validate`` on the result."""
    meta = json.loads((standard / "idp-terraform.json").read_text())
    previous = {"resources": [], "moves": []}
    for e in meta["resources"]:
        e = json.loads(json.dumps(e))
        if e["logicalId"] == "InputBucket" and e["stack"] == "":
            # Last release, the bucket was in the pattern stack.
            e["stack"] = "PATTERNSTACK"
            e["addresses"] = [f"module.patternstack.{a}" for a in e["addresses"]]
            e["address"] = f"module.patternstack.{e['address']}"
        elif e["logicalId"] == "TrackingTable" and e["stack"] == "":
            # Last release, the table was called Tracking.
            e["logicalId"] = "Tracking"
            e["addresses"] = [
                a.replace("tracking_table", "tracking") for a in e["addresses"]
            ]
            e["address"] = e["address"].replace("tracking_table", "tracking")
        previous["resources"].append(e)
    prev_path = tmp_path / "previous.json"
    prev_path.write_text(json.dumps(previous))
    renames = tmp_path / "renames.yaml"
    renames.write_text(
        "renames:\n  - from: Tracking\n    to: TrackingTable\n    reason: test\n"
    )
    out = tmp_path / "m"
    args = [
        str(REPO / "template.yaml"),
        "--offline",
        "--out",
        str(out),
        "--previous-manifest",
        str(prev_path),
        "--renames",
        str(renames),
    ]
    assert main(args) == 0
    text = (out / "moved.tf").read_text()
    assert (
        "from = module.patternstack.aws_s3_bucket.input_bucket\n"
        "  to   = aws_s3_bucket.input_bucket" in text
    )
    assert (
        "from = aws_dynamodb_table.tracking\n  to   = aws_dynamodb_table.tracking_table"
        in text
    )
    new_meta = json.loads((out / "idp-terraform.json").read_text())
    assert {
        "from": "aws_dynamodb_table.tracking",
        "to": "aws_dynamodb_table.tracking_table",
    } in new_meta["moves"]
    report = _validate(out)
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert report["valid"] and not errors, errors[:5]


# --------------------------------------------------------------- D: completeness
def test_a_value_a_mapper_drops_is_reported(schema):
    """Simulates a mapper that reads a property and writes nothing for one of
    its values: the shape of a guardrail wired to an empty string."""
    t = {
        "Parameters": {"GuardrailId": {"Type": "String", "Default": "gr-123"}},
        "Resources": {
            "L": {
                "Type": "AWS::Logs::LogGroup",
                "Properties": {
                    "RetentionInDays": 30,
                    "LogGroupName": {"Fn::Sub": "/idp/${GuardrailId}/logs"},
                },
            }
        },
    }
    tr = translated(t, schema)
    missing, _ = completeness.check(tr)
    assert missing == []
    tr.emitted["L"] = (
        tr.emitted["L"].replace("var.guardrail_id", '""').replace("30", "null")
    )
    missing, _ = completeness.check(tr)
    assert sorted(m.value for m in missing) == ["30", "Ref GuardrailId"]


def test_a_parameter_a_module_call_drops_is_reported(schema):
    child = {
        "Parameters": {"GuardrailId": {"Type": "String", "Default": ""}},
        "Resources": {"W": {"Type": "AWS::CloudFormation::WaitConditionHandle"}},
    }
    t = {
        "Parameters": {"GuardrailId": {"Type": "String", "Default": "gr-123"}},
        "Resources": {
            "Pattern": {
                "Type": "AWS::CloudFormation::Stack",
                "Properties": {
                    "TemplateURL": "./p/.aws-sam/packaged.yaml",
                    "Parameters": {"GuardrailId": {"Ref": "GuardrailId"}},
                },
            }
        },
    }
    tr = Translator(t, schema, nested_loader=lambda url: child)
    tr.render()
    render_tree(tr)
    assert completeness.check(tr)[0] == []
    tr.emitted["Pattern"] = tr.emitted["Pattern"].replace(
        "guardrail_id = var.guardrail_id", 'guardrail_id = ""'
    )
    (m,) = completeness.check(tr)[0]
    assert (m.logical_id, m.path, m.value) == (
        "Pattern",
        "Parameters/GuardrailId",
        "Ref GuardrailId",
    )


def test_a_dynamodb_sub_property_the_mapper_does_not_read_fails(schema):
    t = {
        "Resources": {
            "T": {
                "Type": "AWS::DynamoDB::Table",
                "Properties": {
                    "KeySchema": [{"AttributeName": "k", "KeyType": "HASH"}],
                    "AttributeDefinitions": [
                        {"AttributeName": "k", "AttributeType": "S"}
                    ],
                    "TimeToLiveSpecification": {
                        "AttributeName": "ttl",
                        "Enabled": True,
                        "Unknown": 1,
                    },
                },
            }
        }
    }
    with pytest.raises(translate.TranslationError, match="Unknown"):
        Translator(t, schema).render()


def test_point_in_time_recovery_period_is_carried(schema):
    t = {
        "Resources": {
            "T": {
                "Type": "AWS::DynamoDB::Table",
                "Properties": {
                    "KeySchema": [{"AttributeName": "k", "KeyType": "HASH"}],
                    "AttributeDefinitions": [
                        {"AttributeName": "k", "AttributeType": "S"}
                    ],
                    "PointInTimeRecoverySpecification": {
                        "PointInTimeRecoveryEnabled": True,
                        "RecoveryPeriodInDays": 7,
                    },
                },
            }
        }
    }
    tr = translated(t, schema)
    assert "recovery_period_in_days = 7" in tr.emitted["T"]
    assert completeness.check(tr)[0] == []


def test_the_manifest_records_every_address_a_resource_became(standard):
    meta = json.loads((standard / "idp-terraform.json").read_text())
    by_id = {(e["stack"], e["logicalId"]): e for e in meta["resources"]}
    bucket = by_id[("", "InputBucket")]
    assert bucket["address"] == "aws_s3_bucket.input_bucket"
    assert "aws_s3_bucket_versioning.input_bucket_versioning" in bucket["addresses"]
    assert by_id[("", "DOCUMENTKB")]["addresses"] == ["module.documentkb"]
    assert ("DOCUMENTKB", "S3DataSource") in by_id
    _ = tree_resources  # the function the manifest is built with


def test_a_hand_mapper_force_new_path_counts_as_create_only(schema, monkeypatch):
    """The registry lists only TableName for a table; the provider also replaces
    it for a key-schema change, which the mapper declares in force_new."""
    t = {
        "Resources": {
            "Fn": FN,
            "Name": {
                "Type": "Custom::GetLowercase",
                "Properties": {"ServiceToken": {"Fn::GetAtt": ["Fn", "Arn"]}},
            },
            "T": {
                "Type": "AWS::DynamoDB::Table",
                "Properties": {
                    "KeySchema": [
                        {
                            "AttributeName": {"Fn::GetAtt": ["Name", "Key"]},
                            "KeyType": "HASH",
                        }
                    ],
                    "AttributeDefinitions": [
                        {"AttributeName": "k", "AttributeType": "S"}
                    ],
                },
            },
        }
    }
    tr = translated(t, schema)
    (edge,) = safety.custom_output_edges(tr)
    assert (edge.logical_id, edge.prop, edge.stateful) == (
        "T",
        "KeySchema/AttributeName",
        True,
    )
    from idp_tf import aws_mappers_storage

    monkeypatch.setattr(aws_mappers_storage.DynamoDbTableMapper, "force_new", ())
    assert safety.custom_output_edges(translated(t, schema)) == []


def _pool_and_user() -> dict:
    return {
        "Resources": {
            "Pool": {
                "Type": "AWS::Cognito::UserPool",
                "Properties": {
                    "UserPoolName": "p",
                    "UsernameConfiguration": {"CaseSensitive": False},
                },
            },
            "Admin": {
                "Type": "AWS::Cognito::UserPoolUser",
                "Properties": {
                    "UserPoolId": {"Ref": "Pool"},
                    "Username": "a@example.com",
                    "UserAttributes": [{"Name": "email", "Value": "a@example.com"}],
                    "DesiredDeliveryMediums": ["EMAIL"],
                },
            },
        }
    }


def test_a_user_pool_keeps_the_username_configuration_it_was_created_with(schema):
    # Cognito cannot change UsernameConfiguration after creation, so the only
    # thing a difference can do is replace the pool and delete every user in it.
    # A pool adopted with `import` (created case sensitive) must not be replaced.
    tr = translated(_pool_and_user(), schema)
    pool = tr.emitted["Pool"]
    assert "case_sensitive = false" in pool
    assert "ignore_changes = [username_configuration]" in pool
    assert completeness.check(tr)[0] == []


def test_a_pool_user_is_never_rewritten_after_creation(schema):
    # Every UserPoolUser property is create-only under CloudFormation. Cognito
    # adds attributes the template does not name (email_verified, sub); treating
    # them as drift would strip them from an adopted user.
    tr = translated(_pool_and_user(), schema)
    user = tr.emitted["Admin"]
    assert (
        "ignore_changes = [attributes, desired_delivery_mediums, message_action]"
        in user
    )
    assert completeness.check(tr)[0] == []


def _all_mappers() -> dict:
    from idp_tf.aws_mappers import MAPPERS
    from idp_tf.aws_mappers_storage import STORAGE_MAPPERS

    return {**MAPPERS, **STORAGE_MAPPERS}


#: Every mapper that ignores a difference in an argument the template sets. Each
#: member is registered, with its own reason, in scripts/tests/gate_exemptions.json
#: under ``terraform/translator/idp_tf/aws_mappers.py::ignore_changes``.
PINNED_IGNORE_CHANGES = {
    "AWS::Cognito::UserPool": ("username_configuration",),
    "AWS::Cognito::UserPoolUser": (
        "attributes",
        "desired_delivery_mediums",
        "message_action",
    ),
}


def test_the_mappers_that_ignore_changes_are_pinned():
    """A hand mapper's ``ignore_changes`` stops Terraform acting on a property,
    so each one is a deliberate difference from CloudFormation and is registered
    in ``scripts/tests/gate_exemptions.json``. The set is pinned here: adding one
    fails this test until it is audited and the pinned set updated with it. Every
    mapper is read, not only SpecMapper instances, and
    ``test_every_ignore_changes_the_translator_emits_is_declared`` is what makes
    a lifecycle block written inline in a mapper's emit fail too."""
    found = {
        cfn_type: tuple(getattr(mapper, "ignore_changes", ()))
        for cfn_type, mapper in _all_mappers().items()
        if getattr(mapper, "ignore_changes", ())
    }
    assert found == PINNED_IGNORE_CHANGES


RESOURCE_HEADER = re.compile(r'^resource "([^"]+)" "[^"]+" \{$', re.M)
IGNORE_CHANGES = re.compile(r"ignore_changes\s+= \[([^\]]*)\]")


def _emitted_ignore_changes(root: Path) -> dict[str, set[str]]:
    """Every argument named in an ``ignore_changes`` under ``root``, by the
    resource type of the block it sits in."""
    found: dict[str, set[str]] = {}
    for path in sorted(root.rglob("*.tf")):
        text = path.read_text()
        heads = list(RESOURCE_HEADER.finditer(text))
        assert (
            len(IGNORE_CHANGES.findall(text[: heads[0].start()] if heads else text))
            == 0
        ), path
        for i, head in enumerate(heads):
            end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
            for m in IGNORE_CHANGES.finditer(text, head.end(), end):
                names = {a.strip() for a in m.group(1).split(",") if a.strip()}
                found.setdefault(head.group(1), set()).update(names)
    return found


def _translate_owned_ignores(schema: AwsccSchema) -> dict[str, set[str]]:
    """The arguments translate.py's own tables ignore, by awscc type. They are
    accounted for there (each entry carries its reason, and a stale one fails the
    translation), so they are excluded from the mapper pin, not counted twice."""
    owned: dict[str, set[str]] = {}
    for (cfn_type, _), (attrs, _) in translate.LIFECYCLE_OVERRIDES.items():
        owned.setdefault(awscc_type_name(cfn_type), set()).update(attrs)
    for cfn_type, _, prop in translate.STABLE_CUSTOM_OUTPUTS:
        found = schema.hint(cfn_type).attr(prop)
        assert found is not None, (cfn_type, prop)
        owned.setdefault(awscc_type_name(cfn_type), set()).add(found[0])
    # Tags the registry makes create-only are set at creation and kept
    # (translate.tags_are_create_only), for every type the vendored schemas cover.
    for cfn_type in create_only._load():
        if not schema.has(cfn_type):
            continue
        tag = schema.tag_attribute(cfn_type)
        if tag and translate.tags_are_create_only(cfn_type, tag[0]):
            owned.setdefault(awscc_type_name(cfn_type), set()).add(tag[0])
    return owned


@pytest.fixture(scope="module")
def standard_tree(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("std") / "m"
    args = [str(REPO / "template.yaml"), "--offline", "--out", str(out)]
    args += ["--label-template", str(REPO / "template.yaml"), "--version", "0.0.0"]
    assert main(args) == 0
    return out


#: The argument kept when the translator, not the template, chose a resource's
#: name (GENERATED_NAME_LIFECYCLE and GENERATED_NAME_ROLE_LIFECYCLE). The template
#: sets nothing there, so no difference it declares is ignored; renaming would
#: replace the resource, which test_offline_templates and test_translate cover.
GENERATED_NAME_KEPT = {
    "aws_dynamodb_table": {"name"},
    "aws_iam_role": {"name", "name_prefix"},
    "aws_s3_bucket": {"bucket_prefix"},
    # translate.GENERATED_NAMES: an unnamed AWS::IAM::ManagedPolicy.
    "awscc_iam_managed_policy": {"managed_policy_name"},
}


def test_every_ignore_changes_the_translator_emits_is_declared(standard_tree, schema):
    """Scan the generated HCL of the standard template, so an ``ignore_changes``
    a mapper writes inline, without declaring it, fails here rather than
    escaping the pin above. Three sources account for every one: a mapper's
    ``ignore_changes`` (pinned above and registered), a name the translator
    generated (``GENERATED_NAME_KEPT``), and translate.py's ``LIFECYCLE_OVERRIDES``
    and ``STABLE_CUSTOM_OUTPUTS``, which carry their own reasons and staleness
    check and so are kept out of the mapper pin rather than counted twice."""
    mappers = _all_mappers()
    expected: dict[str, set[str]] = {k: set(v) for k, v in GENERATED_NAME_KEPT.items()}
    for cfn_type, attrs in PINNED_IGNORE_CHANGES.items():
        expected.setdefault(mappers[cfn_type].tf_type, set()).update(attrs)
    owned = _translate_owned_ignores(schema)
    assert not set(owned) & set(expected), "a type would be counted twice"
    expected.update(owned)
    emitted = _emitted_ignore_changes(standard_tree)
    # translate.UPDATED_BY_REPLACEMENT ignores whichever settable properties
    # the template sets, so it is bounded by the type's settable attributes
    # rather than pinned to a list, and must reach the HCL at least once.
    for cfn_type in translate.UPDATED_BY_REPLACEMENT:
        tf_type = awscc_type_name(cfn_type)
        assert tf_type not in expected, "a type would be counted twice"
        fixed = {norm(p[0]) for p in create_only.paths(cfn_type)}
        hint = schema.hint(cfn_type)
        settable = {
            tf_name
            for key, (tf_name, _) in hint.attrs.items()
            if key not in fixed and key not in hint.computed_only
        }
        got = emitted.pop(tf_type, set())
        assert got and got <= settable, (cfn_type, got, settable)
    assert emitted == expected


def test_the_key_check_feeds_no_create_only_property(standard):
    """#2016: every supplied-key reference reads CustomerManagedKmsKeyCheck.KeyArn,
    which the handler echoes from its KeyArn property, so Terraform renders the
    variable and no create-only property waits on the invocation's result. Were
    the echo not followed here, every queue, function and repository that takes
    the key would be reported as replaced on any change to the check."""
    meta = json.loads((standard / "idp-terraform.json").read_text())
    edges = meta["customOutputEdges"]
    assert edges, "no custom-output edges at all; the check reads nothing"
    assert not [e for e in edges if "CustomerManagedKmsKeyCheck" in e["sources"]]


def test_the_customer_managed_key_is_kept_like_the_buckets_it_encrypts(standard):
    """#2011: `idp-cli delete --terraform` leaves `retainedAddresses` in place, so
    the key that encrypts the retained buckets must be listed with them; the
    alias is destroyed, so a new deployment of the same name can create its own."""
    meta = json.loads((standard / "idp-terraform.json").read_text())
    retained = set(meta["retainedAddresses"])
    key = "awscc_kms_key.customer_managed_encryption_key"
    assert key in retained
    assert key in meta["statefulAddresses"]
    main = (standard / "main.tf").read_text()
    encrypted = {
        label
        for label, body in re.findall(
            r'^resource "aws_s3_bucket_server_side_encryption_configuration" '
            r'"(\w+)" \{\n(.*?)^\}',
            main,
            re.M | re.S,
        )
        # One instance since CustomerManagedKmsKeyArn can supply the key (#2016).
        if f"{key}." in body or f"{key}[*]." in body
    }
    kept = {
        a.split(".", 1)[1]
        for a in retained
        if a.startswith("aws_s3_bucket_server_side_encryption_configuration.")
    }
    assert encrypted & kept, "no retained bucket is encrypted with the key"
    assert not any("kms_alias" in a for a in retained)


# ------------------------------------------------- C2: inline policies of a role
# An inline policy is identified by its role and its name. Labelled by position,
# a policy inserted ahead of others renamed every later address's policy; the
# replacement of one address was created before the deposed object of another
# address holding the same name was destroyed, which deleted the policy just
# written (a 0.6.15 -> 0.6.16 upgrade lost the state machine's pipeline-hooks
# invoke grant that way).
def _policy(name: str, action: str) -> dict:
    return {
        "PolicyName": name,
        "PolicyDocument": {
            "Version": "2012-10-17",
            "Statement": [{"Effect": "Allow", "Action": action, "Resource": "*"}],
        },
    }


def _role_template(policies: list[dict]) -> dict:
    return {
        "Resources": {
            "SmRole": {
                "Type": "AWS::IAM::Role",
                "Properties": {
                    "AssumeRolePolicyDocument": {"Version": "2012-10-17"},
                    "Policies": policies,
                },
            }
        }
    }


#: SAM names a resource's policies <Role>Policy<n> by position, so inserting one
#: renumbers every later policy: what was SmRolePolicy1 is now SmRolePolicy2.
SAM_BEFORE = [
    _policy("SmRolePolicy0", "a:A"),
    _policy("SmRolePolicy1", "b:B"),
    _policy("DeadLetterQueuePolicy", "sqs:SendMessage"),
    _policy("SmRolePolicy2", "c:C"),
]
SAM_AFTER = [
    _policy("SmRolePolicy0", "new:Front"),
    _policy("SmRolePolicy1", "a:A"),
    _policy("SmRolePolicy2", "b:B"),
    _policy("DeadLetterQueuePolicy", "sqs:SendMessage"),
    _policy("SmRolePolicy3", "new:Middle"),
    _policy("SmRolePolicy4", "c:C"),
]


def _tree_policies(tr: Translator) -> dict[str, tuple[str, str]]:
    """``{address: (role, name expression)}`` of every inline policy."""
    out = {}
    for text in tr.emitted.values():
        for label, body in re.findall(
            r'^resource "aws_iam_role_policy" "([\w-]+)" \{\n(.*?)^\}',
            text,
            re.M | re.S,
        ):
            role = re.search(r"^  role\s*=\s*(.+?)\s*$", body, re.M).group(1)
            name = re.search(r"^  name\s*=\s*(.+?)\s*$", body, re.M).group(1)
            out[f"aws_iam_role_policy.{label}"] = (role, name)
    return out


def _simulated_plan(
    before: dict[str, tuple[str, str]],
    after: dict[str, tuple[str, str]],
    moves: list[tuple[str, str]],
) -> tuple[set, set, set]:
    """What Terraform plans for the inline policies: the (role, name) pairs it
    destroys (an address that is gone, or the deposed object of a replaced
    one), the pairs it creates, and the addresses it replaces. A name change
    forces replacement of an ``aws_iam_role_policy``."""
    targets = dict(moves)

    def resolve(address: str) -> str:
        seen = set()
        while address in targets and address not in seen:
            seen.add(address)
            address = targets[address]
        return address

    destroyed, created, replaced, kept = set(), set(), set(), set()
    for address, obj in before.items():
        now = resolve(address)
        if now not in after:
            destroyed.add(obj)
            continue
        kept.add(now)
        if after[now] != obj:
            replaced.add(now)
            destroyed.add(obj)
            created.add(after[now])
    created |= {obj for a, obj in after.items() if a not in kept}
    return destroyed, created, replaced


def test_inline_policies_are_labelled_by_name(schema):
    out = translated(_role_template(SAM_BEFORE), schema).render()["main.tf"]
    for label, name in [
        ("sm_role_policy0", "SmRolePolicy0"),
        ("sm_role_dead_letter_queue_policy", "DeadLetterQueuePolicy"),
    ]:
        block = out[out.index(f'resource "aws_iam_role_policy" "{label}" {{') :]
        assert block.splitlines()[1] == f'  name = "{name}"'
    assert not re.search(r'"aws_iam_role_policy" "sm_role_[0-9]+"', out)
    sleep = out[out.index('resource "time_sleep" "sm_role_iam"') :]
    sleep = sleep[: sleep.index("\n}")]
    assert "aws_iam_role_policy.sm_role_policy2" in sleep


def test_an_inserted_policy_never_destroys_a_name_the_upgrade_creates(schema):
    """Front and middle insertions renumber SAM's names; every address keeps its
    name, so the upgrade updates policies in place and replaces none."""
    before = _tree_policies(translated(_role_template(SAM_BEFORE), schema))
    after = _tree_policies(translated(_role_template(SAM_AFTER), schema))
    destroyed, created, replaced = _simulated_plan(before, after, [])
    assert replaced == set()
    assert destroyed & created == set()
    assert destroyed == set()
    assert {n for _, n in created} == {'"SmRolePolicy3"', '"SmRolePolicy4"'}


def test_the_positional_labels_are_moved_by_name_on_upgrade(schema, tmp_path):
    """A deployment of a module before format 3 holds ``<role>_<n>`` addresses.
    Each moves to the address now holding the same name, whatever position the
    policy has now, so the upgrade replaces and deletes nothing."""
    previous_module = tmp_path / "prev"
    blocks = []
    for i, p in enumerate(SAM_BEFORE):
        blocks.append(
            f'resource "aws_iam_role_policy" "sm_role_{i}" {{\n'
            f'  name   = "{p["PolicyName"]}"\n'
            "  role   = aws_iam_role.sm_role.name\n"
            "  policy = jsonencode({})\n"
            "}\n"
        )
    previous_module.mkdir()
    (previous_module / "main.tf").write_text("\n".join(blocks))
    old_addresses = [f"aws_iam_role_policy.sm_role_{i}" for i in range(len(SAM_BEFORE))]
    previous = {
        "resources": [
            entry(
                "",
                "SmRole",
                "AWS::IAM::Role",
                ["aws_iam_role.sm_role", *old_addresses],
            )
        ]
    }
    tr = translated(_role_template(SAM_AFTER), schema)
    current = tree_resources(tr)
    names = moved.module_policy_names(previous_module)
    # Publishing passes the previous module as its zip; both read the same.
    zipped = tmp_path / "prev.zip"
    with zipfile.ZipFile(zipped, "w") as zf:
        zf.write(previous_module / "main.tf", "main.tf")
    assert moved.module_policy_names(zipped) == names
    result = moved.plan_moves(previous, current, {}, names)
    assert result.errors == []
    assert set(result.moves) == {
        ("aws_iam_role_policy.sm_role_0", "aws_iam_role_policy.sm_role_policy0"),
        ("aws_iam_role_policy.sm_role_1", "aws_iam_role_policy.sm_role_policy1"),
        (
            "aws_iam_role_policy.sm_role_2",
            "aws_iam_role_policy.sm_role_dead_letter_queue_policy",
        ),
        ("aws_iam_role_policy.sm_role_3", "aws_iam_role_policy.sm_role_policy2"),
    }
    before = {
        a: ("aws_iam_role.sm_role.name", f'"{p["PolicyName"]}"')
        for a, p in zip(old_addresses, SAM_BEFORE)
    }
    destroyed, created, replaced = _simulated_plan(
        before, _tree_policies(tr), result.moves
    )
    assert replaced == set() and destroyed == set()
    assert destroyed & created == set()
    # Without the previous module's names a positional address cannot be paired,
    # and the translation fails rather than letting the upgrade destroy it.
    result = moved.plan_moves(previous, current, {})
    assert len(result.errors) == len(old_addresses)
    assert "--previous-module" in result.errors[0]


def test_a_dropped_policy_is_destroyed_and_nothing_else_moves_onto_it(schema):
    """The format-3 manifest records each policy's name, so the next release
    pairs by name with no module to read."""
    tr = translated(_role_template(SAM_BEFORE), schema)
    previous = {"resources": tree_resources(tr)}
    role = next(e for e in previous["resources"] if e["logicalId"] == "SmRole")
    assert role["inlinePolicies"]["aws_iam_role_policy.sm_role_policy1"] == (
        '"SmRolePolicy1"'
    )
    trimmed = [p for p in SAM_BEFORE if p["PolicyName"] != "SmRolePolicy1"]
    now = translated(_role_template(trimmed), schema)
    result = moved.plan_moves(previous, tree_resources(now), {})
    assert result.moves == [] and result.errors == []
    destroyed, created, replaced = _simulated_plan(
        _tree_policies(tr), _tree_policies(now), result.moves
    )
    assert destroyed == {("aws_iam_role.sm_role.name", '"SmRolePolicy1"')}
    assert created == set() and replaced == set()


def test_two_policy_names_with_one_label_are_refused(schema):
    t = _role_template([_policy("bedrock-read", "a:A"), _policy("bedrock_read", "b:B")])
    with pytest.raises(translate.TranslationError, match="both become"):
        translated(t, schema)


def test_one_label_from_two_roles_is_refused(schema):
    t = {
        "Resources": {
            "Foo": _role_template([_policy("FooBarPolicy", "a:A")])["Resources"][
                "SmRole"
            ],
            "FooBar": _role_template([_policy("FooBarPolicy", "b:B")])["Resources"][
                "SmRole"
            ],
        }
    }
    with pytest.raises(translate.TranslationError, match="foo_bar_policy"):
        tree_resources(translated(t, schema))


def test_positional_moves_from_a_previous_module_validate(standard, tmp_path):
    """The previous release's module and manifest rewritten to the positional
    labels, with every role's list rotated by one so no policy keeps its index;
    the moves pair each address by name, and ``terraform validate`` accepts the
    result."""
    meta = json.loads((standard / "idp-terraform.json").read_text())
    prev_module = tmp_path / "prev"
    shutil.copytree(standard, prev_module, ignore=shutil.ignore_patterns("zips"))
    relabel: dict[str, str] = {}
    previous = {"resources": [], "moves": []}
    for e in meta["resources"]:
        e = json.loads(json.dumps(e))
        policies = e.pop("inlinePolicies", None)
        if policies:
            role_label = e["address"].rsplit(".", 1)[1]
            prefix = e["address"].rsplit("aws_iam_role.", 1)[0]
            ordered = sorted(policies)
            ordered = ordered[1:] + ordered[:1]
            for i, address in enumerate(ordered):
                relabel[address] = f"{prefix}aws_iam_role_policy.{role_label}_{i}"
            e["addresses"] = sorted(relabel.get(a, a) for a in e["addresses"])
        previous["resources"].append(e)
    assert relabel, "the standard template has roles with inline policies"
    for f in prev_module.rglob("*.tf"):
        rel = f.relative_to(prev_module).as_posix().split("/")[:-1]
        prefix = "".join(f"module.{n}." for n in rel[1::2])
        text = f.read_text()
        for old, new in relabel.items():
            if old.startswith(prefix + "aws_iam_role_policy."):
                text = text.replace(
                    f'resource "aws_iam_role_policy" "{old.rsplit(".", 1)[1]}" {{',
                    f'resource "aws_iam_role_policy" "{new.rsplit(".", 1)[1]}" {{',
                )
        f.write_text(text)
    prev_path = tmp_path / "previous.json"
    prev_path.write_text(json.dumps(previous))
    # As publishing passes it: the module's zip, nested modules included.
    prev_zip = tmp_path / "prev.zip"
    with zipfile.ZipFile(prev_zip, "w") as zf:
        for f in sorted(prev_module.rglob("*.tf")):
            zf.write(f, f.relative_to(prev_module).as_posix())
    assert moved.module_policy_names(prev_zip) == moved.module_policy_names(prev_module)
    out = tmp_path / "m"
    args = [
        str(REPO / "template.yaml"),
        "--offline",
        "--out",
        str(out),
        "--label-template",
        str(REPO / "template.yaml"),
        "--version",
        "0.0.1",
        "--previous-manifest",
        str(prev_path),
        "--previous-module",
        str(prev_zip),
    ]
    assert main(args) == 0
    # Each move is in the module holding both ends (moved.place_moves).
    moves = {}
    for f in out.rglob("moved.tf"):
        prefix = "".join(
            f"module.{n}." for n in _module_path(f.relative_to(out).as_posix()) or ()
        )
        for src, dst in _MOVED.findall(f.read_text()):
            moves[prefix + src] = prefix + dst
    assert moves == {new: old for old, new in relabel.items()}
    report = _validate(out)
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert report["valid"] and not errors, errors[:5]


# --------------------------- C3: moves Terraform applies, in every module
FIXTURE_0616 = Path(__file__).parent / "fixtures" / "0.6.16-inline-policies.json"
_MODULE_CALL = re.compile(r'^module "(\w+)" \{\n(.*?)^\}', re.M | re.S)
_MOVED = re.compile(r"from = (\S+)\n\s*to\s*= (\S+)")


def _module_path(rel: str) -> tuple[str, ...] | None:
    parts = rel.split("/")[:-1]
    if len(parts) % 2 or any(p != "modules" for p in parts[::2]):
        return None
    return tuple(parts[1::2])


def _counted_calls(root: Path) -> set[tuple[str, ...]]:
    """The module paths a generated tree calls with ``count``."""
    out = set()
    for f in root.rglob("*.tf"):
        path = _module_path(f.relative_to(root).as_posix())
        if path is None:
            continue
        for name, body in _MODULE_CALL.findall(f.read_text()):
            if re.search(r"^  count\s*=", body, re.M):
                out.add((*path, name))
    return out


def _applied_target(
    address: str,
    root: Path,
    old_counted: set[tuple[str, ...]],
    new_counted: set[tuple[str, ...]],
) -> str:
    """Where Terraform puts the state object at ``address`` (manifest form, no
    instance keys) after reading every ``moved.tf`` in ``root``.

    A block in a module's own ``moved.tf`` applies to every instance of that
    module; a block in the root applies only to the address it spells, instance
    keys included, which is the distinction a plan check cannot make for you."""
    path, local = moved._container(address)
    own = root.joinpath(*[p for n in path for p in ("modules", n)]) / "moved.tf"
    if own.is_file():
        blocks = dict(_MOVED.findall(own.read_text()))
        seen = set()
        while local in blocks and local not in seen:
            seen.add(local)
            local = blocks[local]
        if seen:
            return "".join(f"module.{p}." for p in path) + local
    root_moved = root / "moved.tf"
    if root_moved.is_file():
        blocks = dict(_MOVED.findall(root_moved.read_text()))
        state = moved._keyed(address, old_counted)
        if state in blocks:
            return re.sub(r"\[0\]", "", blocks[state])
    return address


def test_no_upgrade_from_0616_destroys_a_policy_name_it_declares(tmp_path):
    """The published 0.6.16 module's inline policies (every module, including
    the ``count``-called knowledge-base and feature-platform stacks), upgraded
    to the current template. Every previous policy whose role still declares
    its name must reach, through the ``moved`` blocks as Terraform applies
    them, the address declaring that name; otherwise the upgrade destroys the
    name the new module creates. A live upgrade lost 11 policies in the two
    ``count``-called modules this way, because their moves were written in the
    root without an instance key and Terraform ignored them."""
    fx = json.loads(FIXTURE_0616.read_text())
    prev_module = tmp_path / "prev"
    texts: dict[tuple[str, ...], list[str]] = {}
    for address, p in fx["inlinePolicies"].items():
        path, local = moved._container(address)
        texts.setdefault(path, []).append(
            f'resource "aws_iam_role_policy" "{local.split(".", 1)[1]}" {{\n'
            f"  name = {p['name']}\n  role = {p['role']}\n}}\n"
        )
    for path, blocks in texts.items():
        where = prev_module.joinpath(*[x for n in path for x in ("modules", n)])
        where.mkdir(parents=True, exist_ok=True)
        (where / "main.tf").write_text("\n".join(blocks))
    prev_manifest = tmp_path / "previous.json"
    prev_manifest.write_text(json.dumps({"resources": fx["resources"]}))
    out = tmp_path / "m"
    args = [
        str(REPO / "template.yaml"),
        "--offline",
        "--out",
        str(out),
        "--label-template",
        str(REPO / "template.yaml"),
        "--version",
        "0.0.1",
        "--previous-manifest",
        str(prev_manifest),
        "--previous-module",
        str(prev_module),
    ]
    assert main(args) == 0
    old_counted = {tuple(p) for p in fx["countedModules"]}
    new_counted = _counted_calls(out)
    assert old_counted and old_counted <= new_counted
    current = moved.module_policy_names(out)
    roles: dict[str, str] = {}
    for f in out.rglob("*.tf"):
        path = _module_path(f.relative_to(out).as_posix())
        if path is None:
            continue
        prefix = "".join(f"module.{n}." for n in path)
        for label, body in re.findall(
            r'^resource "aws_iam_role_policy" "([\w-]+)" \{\n(.*?)^\}',
            f.read_text(),
            re.M | re.S,
        ):
            role = re.search(r"^  role\s*=\s*(.+?)\s*$", body, re.M)
            if role:
                roles[f"{prefix}aws_iam_role_policy.{label}"] = role.group(1)

    def key(address: str, name: str, role: str) -> tuple:
        return (moved._container(address)[0], role.replace("[0]", ""), name)

    declared = {key(a, n, roles.get(a, "")) for a, n in current.items()}
    lost, kept = [], 0
    for address, p in fx["inlinePolicies"].items():
        target = _applied_target(address, out, old_counted, new_counted)
        if current.get(target) == p["name"]:
            kept += 1
        elif key(address, p["name"], p["role"]) in declared:
            lost.append(f"{moved._keyed(address, old_counted)} {p['name']} -> {target}")
    assert not lost, lost
    assert kept, "nothing was paired, so the check above compared nothing"
    # No root block names a resource inside a count-called module without its
    # instance key: Terraform would ignore it without an error.
    root_moved = out / "moved.tf"
    if root_moved.is_file():
        for src, dst in _MOVED.findall(root_moved.read_text()):
            for end in (src, dst):
                assert moved._keyed(re.sub(r"\[0\]", "", end), new_counted) == end


def test_moves_are_applied_inside_a_count_called_module(tmp_path):
    """``place_moves`` output, planned by Terraform: a move inside a module
    called with ``count`` and a move from that module to the root both apply,
    so the plan after them is empty."""
    cached = _cached_terraform()
    if cached is None:
        _no_terraform(
            "no cached terraform binary and providers; run `make terraform-check`"
        )
    exe = cached[0]
    (tmp_path / "child").mkdir()
    (tmp_path / "main.tf").write_text(
        'module "child" {\n  source = "./child"\n  count  = 1\n}\n'
    )
    (tmp_path / "child" / "main.tf").write_text(
        'resource "terraform_data" "p_0" {\n  input = "a"\n}\n'
        'resource "terraform_data" "q" {\n  input = "b"\n}\n'
    )
    env = {**os.environ, "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1"}
    env.pop("TF_CLI_ARGS", None)

    def tf(*argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(  # nosec B603 - fixed argv, no shell
            [str(exe), *argv, "-input=false", "-no-color"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    assert tf("init").returncode == 0
    assert tf("apply", "-auto-approve").returncode == 0
    (tmp_path / "child" / "main.tf").write_text(
        'resource "terraform_data" "p_alpha" {\n  input = "a"\n}\n'
    )
    (tmp_path / "root.tf").write_text(
        'resource "terraform_data" "q" {\n  input = "b"\n}\n'
    )
    placed = moved.place_moves(
        [
            (
                "module.child.terraform_data.p_0",
                "module.child.terraform_data.p_alpha",
            ),
            ("module.child.terraform_data.q", "terraform_data.q"),
        ],
        {("child",)},
    )
    assert set(placed) == {(), ("child",)}
    (tmp_path / "moved.tf").write_text(moved.moved_tf(placed[()]))
    (tmp_path / "child" / "moved.tf").write_text(moved.moved_tf(placed[("child",)]))
    plan = tf("plan")
    assert plan.returncode == 0, plan.stderr
    assert "Plan: 0 to add, 0 to change, 0 to destroy." in plan.stdout, plan.stdout
    assert (
        "module.child[0].terraform_data.p_0 has moved to "
        "module.child[0].terraform_data.p_alpha" in plan.stdout
    )
    assert "module.child[0].terraform_data.q has moved to terraform_data.q" in (
        plan.stdout
    )


def test_a_policy_named_like_the_directory_read_grant_names_it(schema):
    """A policy whose label is the translator's own resource-directory read
    grant is refused with a message saying so (there is no second template
    policy to name)."""
    t = _role_template([_policy("SmRoleTfDirectory", "a:A")])
    with pytest.raises(translate.TranslationError) as raised:
        translated(t, schema)
    message = str(raised.value)
    assert "'SmRoleTfDirectory'" in message
    assert "resource-directory read policy" in message
    assert "None" not in message


# --------------------------- the previous module's count calls key the source
def _write_tree(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)


#: A previous release calling a stack ``old`` with ``count`` and nesting ``inner``
#: (no count) in it.
PREVIOUS_CALLS_TREE = {
    "main.tf": 'module "old" {\n  count  = local.c ? 1 : 0\n  source = "./x"\n}\n',
    "modules/old/main.tf": (
        'module "inner" {\n  source = "./y"\n  limits = {\n    count = 3\n  }\n}\n'
    ),
}


def test_module_calls_read_count_from_a_directory_and_a_zip(tmp_path):
    root = tmp_path / "prev"
    _write_tree(root, PREVIOUS_CALLS_TREE)
    calls = moved.module_calls(root)
    assert calls == {("old",): True, ("old", "inner"): False}
    zipped = tmp_path / "prev.zip"
    with zipfile.ZipFile(zipped, "w") as zf:
        for rel in PREVIOUS_CALLS_TREE:
            zf.write(root / rel, rel)
    assert moved.module_calls(zipped) == calls


def test_a_move_out_of_a_stack_the_previous_release_counted_is_keyed_by_it():
    """The current tree no longer calls ``old`` with ``count`` (here: has no
    ``old`` at all). Its resources are still at ``module.old[0]`` in the state,
    so the root block must say so; keyed by the current calls it names nothing
    and Terraform ignores it."""
    move = ("module.old.aws_x.q", "aws_x.q")
    previous_calls = {("old",): True}
    placed = moved.place_moves([move], set(), previous_calls)
    assert placed == {(): [("module.old[0].aws_x.q", "aws_x.q")]}
    # Without the previous module both ends follow the current calls.
    assert moved.place_moves([move], set()) == {(): [move]}
    # The destination is in the current tree, so the current calls key it even
    # where the previous module had the same call without count.
    placed = moved.place_moves(
        [("aws_x.q", "module.new.aws_x.q")], {("new",)}, {("new",): False}
    )
    assert placed == {(): [("aws_x.q", "module.new[0].aws_x.q")]}


def test_a_renamed_stack_moves_as_a_call_whatever_either_release_counted():
    """A renamed stack is one move of the whole call, ``module.old`` to
    ``module.new``, which Terraform applies to every instance (measured on
    Terraform 1.7.5 with both called with ``count``: the plan is empty). Its
    ends are in the same (root) module, so the previous calls do not key it."""
    move = ("module.old", "module.new")
    for previous_calls in (None, {("old",): True}, {("old",): False}):
        placed = moved.place_moves([move], {("new",)}, previous_calls)
        assert placed == {(): [move]}


def test_a_chain_through_an_earlier_address_is_keyed_one_way_at_both_ends():
    """A destination that is the source of a later move is not in the current
    tree; both blocks must spell it alike, as the previous release keyed it."""
    moves = [("aws_x.a", "module.old.aws_x.b"), ("module.old.aws_x.b", "aws_x.c")]
    placed = moved.place_moves(moves, set(), {("old",): True})
    assert placed == {
        (): [
            ("aws_x.a", "module.old[0].aws_x.b"),
            ("module.old[0].aws_x.b", "aws_x.c"),
        ]
    }


def test_a_move_out_of_a_previously_counted_stack_is_applied(tmp_path):
    """Planned by Terraform: the previous release called ``old`` with ``count``
    and the current one moves its resource to the root and no longer calls
    ``old``. Keyed from the previous module's calls the move applies and the
    plan is empty; keyed from the current calls, as before, Terraform ignored
    the block and planned a destroy and a create."""
    cached = _cached_terraform()
    if cached is None:
        _no_terraform(
            "no cached terraform binary and providers; run `make terraform-check`"
        )
    exe = cached[0]
    prev = tmp_path / "prev"
    _write_tree(
        prev,
        {
            "main.tf": 'module "old" {\n  source = "./modules/old"\n  count  = 1\n}\n',
            "modules/old/main.tf": 'resource "terraform_data" "q" {\n  input = "b"\n}\n',
        },
    )
    env = {**os.environ, "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1"}
    env.pop("TF_CLI_ARGS", None)

    def tf(*argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(  # nosec B603 - fixed argv, no shell
            [str(exe), *argv, "-input=false", "-no-color"],
            cwd=prev,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    assert tf("init").returncode == 0
    assert tf("apply", "-auto-approve").returncode == 0
    previous_calls = moved.module_calls(prev)
    assert previous_calls == {("old",): True}
    shutil.rmtree(prev / "modules")
    (prev / "main.tf").write_text('resource "terraform_data" "q" {\n  input = "b"\n}\n')
    placed = moved.place_moves(
        [("module.old.terraform_data.q", "terraform_data.q")], set(), previous_calls
    )
    (prev / "moved.tf").write_text(moved.moved_tf(placed[()]))
    plan = tf("plan")
    assert plan.returncode == 0, plan.stderr
    assert "Plan: 0 to add, 0 to change, 0 to destroy." in plan.stdout, plan.stdout
    assert "module.old[0].terraform_data.q has moved to terraform_data.q" in (
        plan.stdout
    )


# --------------------------- an unreadable previous release is an input error
@pytest.fixture
def role_template_file(tmp_path) -> Path:
    path = tmp_path / "template.json"
    path.write_text(json.dumps(_role_template([_policy("SmRolePolicy0", "a:A")])))
    return path


def _not_a_zip(tmp_path: Path) -> Path:
    path = tmp_path / "module.zip"
    path.write_bytes(b"this is not a zip")
    return path


def _not_utf8_member(tmp_path: Path) -> Path:
    path = tmp_path / "module.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("main.tf", b"\xff\xfe not utf-8")
    return path


@pytest.mark.parametrize(
    ("flag", "make", "says"),
    [
        ("--previous-module", lambda t: t / "absent.zip", "cannot be read"),
        ("--previous-module", _not_a_zip, "cannot be read"),
        ("--previous-module", _not_utf8_member, "cannot be read"),
        ("--previous-manifest", lambda t: t / "absent.json", "cannot be read"),
        (
            "--previous-manifest",
            lambda t: (t / "m.json").write_text("{not json") and t / "m.json",
            "cannot be read",
        ),
        (
            "--previous-manifest",
            lambda t: (t / "m.json").write_text("[]") and t / "m.json",
            "a JSON list",
        ),
    ],
    ids=[
        "module-missing",
        "module-not-a-zip",
        "module-not-utf8",
        "manifest-missing",
        "manifest-not-json",
        "manifest-not-an-object",
    ],
)
def test_an_unreadable_previous_release_is_a_translation_failure(
    flag, make, says, role_template_file, tmp_path, capsys
):
    """It ends in the translator's ``translation failed:`` line naming the
    option, not a traceback."""
    source = make(tmp_path)
    rc = main(
        [str(role_template_file), "--out", str(tmp_path / "out"), flag, str(source)]
    )
    err = capsys.readouterr().err
    assert rc == 1
    assert err.startswith(f"translation failed: {flag} {source}: "), err
    assert says in err


def test_the_cli_keys_a_move_by_the_previous_modules_calls(
    role_template_file, tmp_path
):
    """End to end: the previous release had the role in a stack it called with
    ``count``; the current template has it at the root. The root ``moved.tf``
    names the state's ``[0]`` instance, read from ``--previous-module``."""
    previous = tmp_path / "previous.json"
    previous.write_text(
        json.dumps(
            {
                "resources": [
                    entry(
                        "OLDSTACK",
                        "SmRole",
                        "AWS::IAM::Role",
                        ["module.oldstack.aws_iam_role.sm_role"],
                    )
                ]
            }
        )
    )
    prev_module = tmp_path / "prev"
    _write_tree(
        prev_module,
        {"main.tf": 'module "oldstack" {\n  count  = 1\n  source = "./x"\n}\n'},
    )
    out = tmp_path / "out"
    argv = [str(role_template_file), "--out", str(out)]
    argv += [
        "--previous-manifest",
        str(previous),
        "--previous-module",
        str(prev_module),
    ]
    assert main(argv) == 0
    assert _MOVED.findall((out / "moved.tf").read_text()) == [
        ("module.oldstack[0].aws_iam_role.sm_role", "aws_iam_role.sm_role")
    ]
