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
from idp_tf import completeness, moved, safety, translate
from idp_tf.awscc_schema import AwsccSchema
from idp_tf.cli import VENDORED_SCHEMA, main, render_tree, tree_checks, tree_resources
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


def translated(template: dict, schema: AwsccSchema, mode: str = "aws") -> Translator:
    tr = Translator(template, schema, mode=mode)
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
    assert safety.stateful_addresses(tr) == ["aws_ssm_parameter.settings_parameter"]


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
    key = main_tf[: main_tf.index('resource "aws_bedrockagent_data_source"')]
    # The key reads the custom resource's name, not its unknown output, and
    # goes through the SSM parameter to the value it carries.
    assert 'input = "custom-resource:KbCustom.KnowledgeBaseId"' in key
    assert "aws_lambda_invocation" not in key and "aws_ssm_parameter" not in key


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
# These cover the comparison mode (``hybrid``), where the type is still awscc: the
# aws path has no such limit, and test_an_aws_event_invoke_config_updates_in_place
# pins that.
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
    tr = translated(eic_fragment(), schema, mode="hybrid")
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
    main_tf = translated(t, schema, mode="hybrid").emitted["Eic"]
    head, resource = main_tf.split('resource "awscc_lambda_event_invoke_config"')
    assert "count = " in head and "count = " in resource
    assert (
        "replace_triggered_by = [terraform_data.eic_settings_key[count.index]]"
        in _lifecycle(resource)
    )


def test_an_aws_event_invoke_config_updates_in_place(schema):
    """hashicorp/aws updates the settings in place and reads Lambda's unset
    destination back as none, so nothing is ignored or keyed for replacement."""
    main_tf = translated(eic_fragment(), schema).emitted["Eic"]
    assert main_tf.startswith(
        'resource "aws_lambda_function_event_invoke_config" "eic"'
    )
    assert "lifecycle" not in main_tf and "terraform_data" not in main_tf
    assert "maximum_retry_attempts = 2" in main_tf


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
    ds = "module.documentkb.aws_bedrockagent_data_source.s3_data_source"
    assert ds in stateful and ds not in meta["retainedAddresses"]


def test_every_stateful_edge_in_the_standard_template_is_handled(standard):
    meta = json.loads((standard / "idp-terraform.json").read_text())
    edges = meta["customOutputEdges"]
    assert edges, "no custom-output edge left; drop the STABLE_CUSTOM_OUTPUTS rows"
    assert all(e["handled"] for e in edges if e["stateful"]), edges
    # Propagation crosses module boundaries: a root resource reads a nested
    # stack's output that is a custom resource's.
    assert any("PATTERNSTACK:BDAOCRProjectG2" in e["sources"] for e in edges)
    text = (standard / "modules" / "documentkb" / "main.tf").read_text()
    # The written module is laid out by `terraform fmt`'s rules: `=` may be padded.
    assert re.search(r"^\s*ignore_changes\s+= \[knowledge_base_id\]$", text, re.M)
    # A replacement key names a custom resource by its logical id before the G2
    # renames, so the rename leaves every key, and the collection and the data
    # sources the keys guard, as an earlier release's module had them.
    keys = re.findall(r'"custom-resource:([A-Za-z0-9]+)', text)
    assert "AdjustedStackName" in keys and "KnowledgeBaseS3VectorsCustom" in keys
    assert not [k for k in keys if k.endswith("G2")], keys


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
    old = BUCKET_NEW["logicalId"]
    renames = {old: {"from": old, "to": "Nowhere", "reason": "r"}}
    result = moved.plan_moves({}, [BUCKET_NEW], renames)
    assert any("has no Nowhere" in e for e in result.errors)


def test_a_rename_with_neither_end_in_the_template_does_not_apply_to_it():
    """A variant of the main template without the resource (the headless one has
    no knowledge base) has nothing to move or forget; the main templates are held
    to every ``to`` by scripts/tests/test_custom_resource_renames.py."""
    renames = {"A": {"from": "A", "to": "Nowhere", "reason": "r"}}
    result = moved.plan_moves({}, [BUCKET_NEW], renames)
    assert result.errors == []
    assert "does not apply" in result.warnings[0]


def test_a_rename_naming_nothing_fails_when_the_previous_release_had_the_old_one():
    """A misspelt ``to`` for a resource the deployment holds would leave it with no
    move or ``removed`` block, and Terraform would destroy it."""
    old = dict(BUCKET_NEW, logicalId="A", address="aws_s3_bucket.a")
    old["addresses"] = ["aws_s3_bucket.a"]
    renames = {"A": {"from": "A", "to": "Nowhere", "reason": "r"}}
    result = moved.plan_moves({"resources": [old]}, [BUCKET_NEW], renames)
    assert any("has no Nowhere" in e for e in result.errors)


def test_two_renames_to_one_identity_are_refused(tmp_path):
    path = tmp_path / "renames.yaml"
    path.write_text(
        "renames:\n"
        '  - {from: A, to: C, since: "0.7.0", reason: r}\n'
        '  - {from: B, to: C, since: "0.7.0", reason: r}\n'
    )
    with pytest.raises(ValueError, match="two entries rename to C"):
        moved.load_renames(path)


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


def test_a_move_inside_a_stack_renamed_later_is_carried_where_the_stack_moved():
    """A release renames a resource inside ``s1``; a later one renames only the
    stack. The recorded move names ``s1`` at both ends, so its destination is
    never live; it is carried where the stack's move puts it rather than dropped,
    which left a deployment that skipped both releases holding ``a`` at an
    address nothing names."""
    previous = {
        "moves": [{"from": "module.s1.aws_x.a", "to": "module.s1.aws_x.b"}],
    }
    live = {"module.s2.aws_x.b"}
    kept, warnings = moved.carry_history(previous, [("module.s1", "module.s2")], live)
    assert kept == [
        ("module.s2.aws_x.a", "module.s2.aws_x.b"),
        ("module.s1", "module.s2"),
    ]
    assert warnings == []
    # Carried again by the release after, whose manifest holds both moves.
    again = {"moves": [{"from": a, "to": b} for a, b in kept]}
    assert moved.carry_history(again, [], live) == (kept, [])


def test_a_move_inside_a_stack_whose_name_is_live_again_is_not_rewritten():
    """A call move whose source exists again is dropped, so a move recorded
    under that path is not sent through it."""
    previous = {
        "moves": [
            {"from": "module.s1.aws_x.a", "to": "module.s1.aws_x.b"},
            {"from": "module.s1", "to": "module.s2"},
        ],
    }
    live = {"module.s1.aws_x.b", "module.s2.aws_x.c"}
    kept, warnings = moved.carry_history(previous, [], live)
    assert kept == [("module.s1.aws_x.a", "module.s1.aws_x.b")]
    assert "module.s1 exists again" in warnings[0]


def test_the_original_identity_follows_renames_and_stack_paths_back():
    renames = {
        "A": {"to": "AG2"},
        "S1": {"to": "S2"},
        "S2/Mid": {"to": "S2/MidG2"},
        "S1/Orig": {"to": "S1/Mid"},
    }
    assert moved.original_identity("AG2", renames) == "A"
    assert moved.original_identity("S2/MidG2", renames) == "S1/Orig"
    assert moved.original_identity("S2/Other", renames) == "S1/Other"
    assert moved.original_identity("Untouched", renames) == "Untouched"


def test_the_committed_rename_table_loads():
    assert isinstance(moved.load_renames(), dict)


def _cached_terraform(newest: bool = False):
    cache = Path(
        os.environ.get("TERRAFORM_CHECK_CACHE", "~/.cache/idp-terraform-check")
    ).expanduser()
    # The oldest cached release, by version number (a string sort puts 1.7.5
    # after 1.17.1): the floor `required_version` admits, which is the release
    # the deployments still to be upgraded are most likely to be running.
    # ``newest`` for a check only later releases make (see the caller).
    found = sorted(
        cache.glob("bin/terraform/*/*/terraform"),
        key=lambda p: tuple(int(n) for n in p.parents[1].name.split(".")),
    )
    plugins = cache / "plugins"
    if not found or not (plugins / "registry.terraform.io").is_dir():
        return None
    return found[-1 if newest else 0], plugins


def _validate(root: Path, newest: bool = False) -> dict:
    cached = _cached_terraform(newest)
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
        'renames:\n  - from: Tracking\n    to: TrackingTable\n    since: "0.7.0"\n    reason: test\n'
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


def test_a_move_to_a_resource_that_gained_count_is_followed_to_its_instance():
    kinds = {
        "aws_iam_role_policy.r_policy3": "count",
        "aws_iam_role_policy.r_policy4": "single",
        "aws_iam_role_policy_attachment.r": "for_each",
        "aws_x.c": "count",
    }
    moves = [
        ("aws_iam_role_policy.r_3", "aws_iam_role_policy.r_policy3"),
        ("aws_iam_role_policy.r_4", "aws_iam_role_policy.r_policy4"),
        ("aws_iam_role_policy_attachment.q", "aws_iam_role_policy_attachment.r"),
        # Only a chain's last end is keyed.
        ("aws_x.a", "aws_x.b"),
        ("aws_x.b", "aws_x.c"),
        ("module.old", "module.new"),
    ]
    assert moved.instance_key_moves(moves, kinds) == [
        ("aws_iam_role_policy.r_policy3", "aws_iam_role_policy.r_policy3[0]"),
        ("aws_iam_role_policy.r_policy4[0]", "aws_iam_role_policy.r_policy4"),
        ("aws_x.c", "aws_x.c[0]"),
    ]


def test_instance_kinds_reads_top_level_meta_arguments_only():
    text = (
        'resource "aws_x" "a" {\n  #checkov:skip=X\n  count = 1\n}\n'
        'resource "aws_x" "b" {\n  for_each = {}\n}\n'
        'resource "aws_x" "c" {\n  dynamic "d" {\n    for_each = []\n'
        "    content {\n      count = 1\n    }\n  }\n}\n"
    )
    assert moved.instance_kinds(text, "module.m.") == {
        "module.m.aws_x.a": "count",
        "module.m.aws_x.b": "for_each",
        "module.m.aws_x.c": "single",
    }


def test_a_role_sleep_from_an_earlier_release_is_not_moved_or_reported():
    old = entry(
        "",
        "R",
        "AWS::IAM::Role",
        ["aws_iam_role.r", "time_sleep.r_iam"],
    )
    new = entry(
        "",
        "R",
        "AWS::IAM::Role",
        ["aws_iam_role.r", "time_sleep.r_iam_wait"],
    )
    result = moved.plan_moves({"resources": [old]}, [new], {})
    assert result.moves == [] and result.warnings == []


def _cached_terraform_binaries() -> tuple[list[Path], Path] | None:
    """Every cached Terraform release, oldest first, and the provider cache."""
    cached = _cached_terraform()
    if cached is None:
        return None
    _, plugins = cached
    cache = plugins.parent
    found = sorted(
        cache.glob("bin/terraform/*/*/terraform"),
        key=lambda p: tuple(int(n) for n in p.parents[1].name.split(".")),
    )
    return found, plugins


def _role_fixture(
    sleep: str,
    lifecycle: str,
    policies: list[str],
    version: str,
    forced: bool,
    duration: str = "0s",
) -> dict[str, str]:
    """A root module and a role module with the shape the role mapper emits: a
    ``create_before_destroy`` role, inline policies, the IAM-propagation sleep
    (``triggers`` over the policies, ``depends_on`` every one of them) and a
    function waiting on it, the module called with a ``depends_on`` as the
    nested stacks are. ``terraform_data`` stands in for each AWS resource,
    which is what lets Terraform plan and apply it offline. ``forced`` adds a
    ``create_before_destroy`` resource depending on the function, which forces
    ``create_before_destroy`` onto the sleep: a release whose graph does that
    for a sleep the previous one did not is what turned an upgrade into a cycle.
    """
    pol = "\n".join(
        f'resource "terraform_data" "{p}" {{\n'
        f'  input = {{ role = terraform_data.role.output, doc = "{p}-{version}" }}\n}}'
        for p in policies
    )
    refs = ", ".join(f"terraform_data.{p}" for p in policies)
    outs = ", ".join(f"terraform_data.{p}.output" for p in policies)
    life = f"\n  {lifecycle}" if lifecycle else ""
    module = f"""terraform {{
  required_providers {{
    time = {{ source = "hashicorp/time" }}
  }}
}}
variable "v" {{}}
resource "terraform_data" "role" {{
  input = "role"
  lifecycle {{ create_before_destroy = true }}
}}
{pol}
resource "time_sleep" "{sleep}" {{
  create_duration = "{duration}"
  triggers        = {{ policies = sha1(jsonencode([{outs}])) }}
  depends_on      = [terraform_data.role, {refs}]{life}
}}
resource "terraform_data" "fn" {{
  input      = {{ role = terraform_data.role.output, v = var.v }}
  depends_on = [time_sleep.{sleep}]
}}
output "fn" {{ value = terraform_data.fn.output }}
"""
    consumer = (
        'resource "terraform_data" "consumer" {\n  input = module.m.fn\n'
        "  lifecycle { create_before_destroy = true }\n}\n"
        if forced
        else ""
    )
    root = f"""terraform {{
  required_providers {{
    time = {{ source = "hashicorp/time" }}
  }}
}}
resource "terraform_data" "root_dep" {{ input = "{version}" }}
module "m" {{
  source     = "./m"
  v          = "{version}"
  depends_on = [terraform_data.root_dep]
}}
{consumer}"""
    return {"main.tf": root, "m/main.tf": module}


def _run_terraform(exe: Path, plugins: Path, root: Path, *args: str):
    env = {**os.environ, "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1"}
    env.pop("TF_CLI_ARGS", None)
    return subprocess.run(  # nosec B603 - fixed argv, no shell
        [str(exe), *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _plan_release(
    exe: Path, plugins: Path, root: Path, files: dict[str, str], apply: bool
) -> subprocess.CompletedProcess:
    """Write ``files`` over ``root`` and plan them against its local state;
    apply the plan if asked and the plan succeeded."""
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    init = _run_terraform(
        exe,
        plugins,
        root,
        "init",
        "-backend=false",
        "-input=false",
        "-no-color",
        f"-plugin-dir={plugins}",
    )
    if init.returncode != 0:
        _no_terraform(
            f"offline init failed (provider cache incomplete?): {init.stderr}"
        )
    plan = _run_terraform(
        exe, plugins, root, "plan", "-input=false", "-no-color", "-out=release.tfplan"
    )
    if plan.returncode == 0 and apply:
        done = _run_terraform(
            exe, plugins, root, "apply", "-input=false", "-no-color", "release.tfplan"
        )
        assert done.returncode == 0, done.stderr
    return plan


def _upgrade_plans_without_a_cycle(
    exe: Path, plugins: Path, root: Path, before: dict, after: dict
) -> subprocess.CompletedProcess:
    root.mkdir()
    first = _plan_release(exe, plugins, root, before, apply=True)
    assert first.returncode == 0, first.stdout + first.stderr
    return _plan_release(exe, plugins, root, after, apply=False)


def test_an_upgrade_removing_a_policy_whose_sleep_is_now_forced_has_no_cycle(
    tmp_path,
):
    """The tier-K failure of the 0.6.17 release validation, on the role
    mapper's own sleep label and lifecycle. A deployment of 0.6.17 or earlier
    holds a role sleep labelled ``<role>_iam`` and policies recorded without
    ``create_before_destroy``; the upgrade drops one policy, changes another,
    and its graph forces ``create_before_destroy`` onto the sleep. Replacing the
    sleep at the same label is ``Error: Cycle`` (the first assertion below is
    that premise, so a Terraform that stops building it is noticed); at the
    mapper's label the old sleep is an orphan and the plan converges."""
    cached = _cached_terraform_binaries()
    if cached is None:
        _no_terraform(
            "no cached terraform binary and providers; run `make terraform-check`"
        )
    binaries, plugins = cached
    from idp_tf.aws_mappers import ROLE_SLEEP_LIFECYCLE, role_sleep_label

    before = _role_fixture("role_iam", "", ["pol_a", "pol_b"], "1", forced=False)
    for exe in binaries:
        version = exe.parents[1].name
        same_label = _role_fixture("role_iam", "", ["pol_a"], "2", forced=True)
        premise = _upgrade_plans_without_a_cycle(
            exe, plugins, tmp_path / f"premise-{version}", before, same_label
        )
        assert premise.returncode != 0 and "Error: Cycle" in premise.stderr, (
            f"terraform {version} no longer builds the cycle this test is about:\n"
            + premise.stdout[-2000:]
        )
        mapper = _role_fixture(
            role_sleep_label("role"), ROLE_SLEEP_LIFECYCLE, ["pol_a"], "2", forced=True
        )
        plan = _upgrade_plans_without_a_cycle(
            exe, plugins, tmp_path / f"upgrade-{version}", before, mapper
        )
        assert plan.returncode == 0, f"terraform {version}:\n{plan.stderr[-3000:]}"
        assert "module.m.terraform_data.pol_b will be destroyed" in plan.stdout


def test_a_later_release_removing_a_policy_has_no_cycle(tmp_path):
    """From the mapper's sleep on: a later release that drops a policy, in a
    graph that now forces ``create_before_destroy`` onto the sleep when the
    release before did not. The sleep's own ``create_before_destroy`` is what
    Terraform records on every policy it waits on, so the dropped policy is
    destroyed in the sleep's order; without it the plan is a cycle again."""
    cached = _cached_terraform_binaries()
    if cached is None:
        _no_terraform(
            "no cached terraform binary and providers; run `make terraform-check`"
        )
    binaries, plugins = cached
    from idp_tf.aws_mappers import ROLE_SLEEP_LIFECYCLE, role_sleep_label

    sleep = role_sleep_label("role")
    for exe in binaries:
        version = exe.parents[1].name
        before = _role_fixture(
            sleep, ROLE_SLEEP_LIFECYCLE, ["pol_a", "pol_b"], "1", forced=False
        )
        after = _role_fixture(sleep, ROLE_SLEEP_LIFECYCLE, ["pol_a"], "2", forced=True)
        plan = _upgrade_plans_without_a_cycle(
            exe, plugins, tmp_path / f"later-{version}", before, after
        )
        assert plan.returncode == 0, f"terraform {version}:\n{plan.stderr[-3000:]}"
        assert "module.m.terraform_data.pol_b will be destroyed" in plan.stdout


def test_a_longer_role_wait_is_an_in_place_update_on_upgrade(tmp_path):
    """An upgrade that only lengthens the role wait (0.7.0's 10 s to
    ``ROLE_SLEEP_DURATION``) updates each sleep in place: nothing is replaced, so
    no dependant is ordered behind a new sleep and the apply takes no time. The
    fixture's earlier duration is 1 s so the first apply stays quick; the
    property is about the attribute changing, not its value."""
    cached = _cached_terraform_binaries()
    if cached is None:
        _no_terraform(
            "no cached terraform binary and providers; run `make terraform-check`"
        )
    binaries, plugins = cached
    from idp_tf.aws_mappers import (
        ROLE_SLEEP_DURATION,
        ROLE_SLEEP_LIFECYCLE,
        role_sleep_label,
    )

    sleep = role_sleep_label("role")
    for exe in binaries:
        version = exe.parents[1].name
        before = _role_fixture(
            sleep, ROLE_SLEEP_LIFECYCLE, ["pol_a"], "1", forced=False, duration="1s"
        )
        after = _role_fixture(
            sleep,
            ROLE_SLEEP_LIFECYCLE,
            ["pol_a"],
            "1",
            forced=False,
            duration=ROLE_SLEEP_DURATION,
        )
        plan = _upgrade_plans_without_a_cycle(
            exe, plugins, tmp_path / f"wait-{version}", before, after
        )
        assert plan.returncode == 0, f"terraform {version}:\n{plan.stderr[-3000:]}"
        assert f"module.m.time_sleep.{sleep} will be updated in-place" in plan.stdout
        assert "must be replaced" not in plan.stdout
        assert "0 to add, 1 to change, 0 to destroy" in plan.stdout


def test_moves_onto_a_counted_resource_land_on_its_instance(tmp_path):
    """A move whose destination gained ``count`` plans an update of ``[0]``,
    not a destroy of the unkeyed instance and a create of ``[0]``."""
    cached = _cached_terraform_binaries()
    if cached is None:
        _no_terraform(
            "no cached terraform binary and providers; run `make terraform-check`"
        )
    binaries, plugins = cached
    before = {"main.tf": 'resource "terraform_data" "r_3" { input = "kms" }\n'}
    moves = [("terraform_data.r_3", "terraform_data.r_policy3")]
    rekeyed = moved.instance_key_moves(moves, {"terraform_data.r_policy3": "count"})
    after = {
        "main.tf": 'resource "terraform_data" "r_policy3" {\n  count = 1\n'
        '  input = "hitl"\n}\n' + moved.moved_tf(moves + rekeyed)
    }
    for exe in binaries:
        version = exe.parents[1].name
        plan = _upgrade_plans_without_a_cycle(
            exe, plugins, tmp_path / f"count-{version}", before, after
        )
        assert plan.returncode == 0, plan.stderr
        assert "terraform_data.r_policy3[0] will be updated in-place" in plan.stdout
        assert "Plan: 0 to add, 1 to change, 0 to destroy." in plan.stdout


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
    from idp_tf.mapper_registry import all_mappers

    return all_mappers()


#: Every mapper that ignores a difference in an argument the template sets, or in
#: one the template leaves unset that is written at run time. Each
#: member is registered, with its own reason, in scripts/tests/gate_exemptions.json
#: under ``terraform/translator/idp_tf/aws_mappers.py::ignore_changes``.
PINNED_IGNORE_CHANGES = {
    "AWS::Bedrock::KnowledgeBase": (
        "knowledge_base_configuration[0].vector_knowledge_base_configuration[0]"
        ".embedding_model_configuration",
        "knowledge_base_configuration[0].vector_knowledge_base_configuration[0]"
        ".supplemental_data_storage_configuration",
    ),
    "AWS::Cognito::UserPool": ("username_configuration",),
    "AWS::Cognito::UserPoolClient": ("generate_secret",),
    "AWS::Cognito::UserPoolDomain": ("domain",),
    "AWS::Cognito::UserPoolIdentityProvider": (
        'provider_details["authorize_url"]',
        'provider_details["token_url"]',
        'provider_details["attributes_url"]',
        'provider_details["jwks_uri"]',
        'provider_details["attributes_url_add_attributes"]',
        'provider_details["ActiveEncryptionCertificate"]',
        'provider_details["SLORedirectBindingURI"]',
        'provider_details["SSORedirectBindingURI"]',
        'attribute_mapping["username"]',
    ),
    "AWS::Cognito::UserPoolUser": (
        "attributes",
        "desired_delivery_mediums",
        "message_action",
    ),
    "AWS::Glue::SecurityConfiguration": (
        "encryption_configuration[0].cloudwatch_encryption",
        "encryption_configuration[0].job_bookmarks_encryption",
    ),
    "AWS::IAM::ManagedPolicy": ("description",),
    "AWS::OpenSearchServerless::AccessPolicy": ("description",),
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
IGNORE_CHANGES_START = re.compile(r"ignore_changes\s+= \[")


def _ignored_lists(text: str, start: int = 0, end: int | None = None) -> list[str]:
    """The body of every ``ignore_changes = [...]`` in ``text[start:end]``, read to
    its matching bracket, so ``a[0].b`` and ``m["k"]`` stay whole."""
    end = len(text) if end is None else end
    out = []
    for m in IGNORE_CHANGES_START.finditer(text, start, end):
        depth, i = 1, m.end()
        while depth:
            depth += {"[": 1, "]": -1}.get(text[i], 0)
            i += 1
        out.append(text[m.end() : i - 1])
    return out


def _split_attrs(body: str) -> set[str]:
    out, depth, cur = set(), 0, ""
    for ch in body:
        depth += {"[": 1, "]": -1}.get(ch, 0)
        if ch == "," and depth == 0:
            out.add(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.add(cur.strip())
    return out


def _emitted_ignore_changes(root: Path) -> dict[str, set[str]]:
    """Every argument named in an ``ignore_changes`` under ``root``, by the
    resource type of the block it sits in."""
    found: dict[str, set[str]] = {}
    for path in sorted(root.rglob("*.tf")):
        text = path.read_text()
        heads = list(RESOURCE_HEADER.finditer(text))
        assert not _ignored_lists(text, 0, heads[0].start() if heads else None), path
        for i, head in enumerate(heads):
            end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
            for body in _ignored_lists(text, head.end(), end):
                found.setdefault(head.group(1), set()).update(_split_attrs(body))
    return found


def _translate_owned_ignores() -> dict[str, set[str]]:
    """The arguments translate.py's own tables ignore, by the hashicorp/aws type
    each table's CloudFormation type maps to (``aws_mappers.translator_lifecycle``
    applies them). They are accounted for there (each entry carries its reason,
    and a stale one fails the translation), so they are excluded from the mapper
    pin, not counted twice."""
    mappers = _all_mappers()
    owned: dict[str, set[str]] = {}
    for (cfn_type, _), (attrs, _) in translate.LIFECYCLE_OVERRIDES.items():
        owned.setdefault(mappers[cfn_type].tf_type, set()).update(attrs)
    for cfn_type, _, prop in translate.STABLE_CUSTOM_OUTPUTS:
        mapper = mappers[cfn_type]
        owned.setdefault(mapper.tf_type, set()).add(mapper.spec[prop][1])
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
    # aws_mappers.generated_name_lifecycle: a type earlier releases created
    # through awscc, whose name Cloud Control generated, keeps it on adoption.
    "aws_iam_policy": {"name"},
    "aws_cloudwatch_metric_alarm": {"alarm_name"},
    "aws_scheduler_schedule": {"name"},
    "aws_security_group": {"name"},
    "aws_sns_topic": {"name"},
    "aws_sqs_queue": {"name"},
}

#: ``ignore_changes`` a mapper writes inline rather than through its
#: ``ignore_changes`` field, each for one reason a service or an upgrade forces.
#: Registered with the mapper pin in scripts/tests/gate_exemptions.json.
INLINE_IGNORE_CHANGES = {
    # An unset MaximumMessageSize: the provider would send its own default,
    # where CloudFormation leaves the queue at the service default it was
    # created with (aws_mappers_messaging).
    "aws_sqs_queue": {"max_message_size"},
    # A generated or administrator-owned secret value is set once and kept
    # (aws_mappers_messaging, SECRET_VALUES_OWNED_AFTER_CREATION).
    "aws_secretsmanager_secret_version": {"secret_string", "version_stages"},
    # A name built from Custom::GetLowercase of the stack name, whose output is
    # unknown at plan and would otherwise replace the database (and through it
    # every table and the crawler) or the policy (aws_mappers_data stable_name).
    "aws_glue_catalog_database": {"name"},
    "aws_opensearchserverless_security_policy": {"name"},
    "aws_opensearchserverless_access_policy": {"name"},
}


def test_every_ignore_changes_the_translator_emits_is_declared(standard_tree):
    """Scan the generated HCL of the standard template, so an ``ignore_changes``
    a mapper writes inline, without declaring it, fails here rather than
    escaping the pin above. Four sources account for every one: a mapper's
    ``ignore_changes`` field (pinned above and registered), a name the translator
    generated (``GENERATED_NAME_KEPT``), an inline one pinned with its reason
    (``INLINE_IGNORE_CHANGES``), and translate.py's ``LIFECYCLE_OVERRIDES`` and
    ``STABLE_CUSTOM_OUTPUTS``, which carry their own reasons and staleness check
    and so are kept out of the mapper pin rather than counted twice."""
    mappers = _all_mappers()
    expected: dict[str, set[str]] = {k: set(v) for k, v in GENERATED_NAME_KEPT.items()}
    for tf_type, attrs in INLINE_IGNORE_CHANGES.items():
        expected.setdefault(tf_type, set()).update(attrs)
    for cfn_type, attrs in PINNED_IGNORE_CHANGES.items():
        expected.setdefault(mappers[cfn_type].tf_type, set()).update(attrs)
    for tf_type, attrs in _translate_owned_ignores().items():
        assert not attrs & expected.get(tf_type, set()), "counted twice"
        expected.setdefault(tf_type, set()).update(attrs)
    emitted = _emitted_ignore_changes(standard_tree)
    assert not [t for t in emitted if t.startswith("awscc_")]
    assert emitted == expected


def test_the_key_check_feeds_no_create_only_property(standard):
    """#2016: every supplied-key reference reads CustomerManagedKmsKeyCheckG2.KeyArn,
    which the handler echoes from its KeyArn property, so Terraform renders the
    variable and no create-only property waits on the invocation's result. Were
    the echo not followed here, every queue, function and repository that takes
    the key would be reported as replaced on any change to the check."""
    meta = json.loads((standard / "idp-terraform.json").read_text())
    edges = meta["customOutputEdges"]
    assert edges, "no custom-output edges at all; the check reads nothing"
    assert not [
        e
        for e in edges
        if any(s.startswith("CustomerManagedKmsKeyCheck") for s in e["sources"])
    ]


def test_the_customer_managed_key_is_kept_like_the_buckets_it_encrypts(standard):
    """#2011: `idp-cli delete --terraform` leaves `retainedAddresses` in place, so
    the key that encrypts the retained buckets must be listed with them; the
    alias is destroyed, so a new deployment of the same name can create its own."""
    meta = json.loads((standard / "idp-terraform.json").read_text())
    retained = set(meta["retainedAddresses"])
    key = "aws_kms_key.customer_managed_encryption_key"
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
    sleep = out[out.index('resource "time_sleep" "sm_role_iam_wait"') :]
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
        for src, dst in _moves(f.read_text()):
            moves[prefix + src] = prefix + dst
    assert moves == {new: old for old, new in relabel.items()}
    report = _validate(out)
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert report["valid"] and not errors, errors[:5]


# ------------------------------------- managed-policy attachments, keyed by policy
def _managed(name: str, path: str = "service-role/") -> dict:
    return {"Fn::Sub": f"arn:${{AWS::Partition}}:iam::aws:policy/{path}{name}"}


BASIC = _managed("AWSLambdaBasicExecutionRole")
SQS = _managed("AWSLambdaSQSQueueExecutionRole")
VPC = _managed("AWSLambdaVPCAccessExecutionRole")
XRAY = _managed("AWSXrayWriteOnlyAccess", "")


def _managed_role_template(arns: list) -> dict:
    return {
        "Parameters": {"InVpc": {"Type": "String", "Default": "false"}},
        "Conditions": {"DeployInVPC": {"Fn::Equals": [{"Ref": "InVpc"}, "true"]}},
        "Resources": {
            "SmRole": {
                "Type": "AWS::IAM::Role",
                "Properties": {
                    "AssumeRolePolicyDocument": {"Version": "2012-10-17"},
                    "ManagedPolicyArns": arns,
                },
            }
        },
    }


def _attachments(tr: Translator) -> dict[str, str]:
    """``{instance key: ARN expression}`` of the role's attachments, every
    condition taken as true. Reads both the positional form releases up to
    0.6.18 wrote and the keyed form, so the comparison below is the same
    whichever the translator emits."""
    (body,) = moved.attachment_blocks(tr.emitted["SmRole"]).values()
    items = moved.positional_attachments(body)
    if items is not None:
        return {str(i): expr for expr, i in items}
    return dict(re.findall(r'^\s*"([\w-]+)"\s*=\s*(.+?)\s*$', body, re.M))


def _detached_after_attach(before: dict[str, str], after: dict[str, str]) -> set:
    """The ARNs an upgrade from ``before`` to ``after`` both detaches (an
    instance destroyed or replaced) and attaches (an instance created or
    replaced). IAM holds one attachment per role and ARN, and Terraform does not
    order one instance's destroy against another's create, so the detach can
    run last and leave the role without the policy (the non-converging re-plan
    after upgrading a 0.6.18 deployment to a develop build)."""
    gone = {v for k, v in before.items() if after.get(k) != v}
    made = {v for k, v in after.items() if before.get(k) != v}
    return gone & made


def test_an_inserted_managed_policy_keeps_every_other_attachment(schema):
    """The shape that failed the weekly Terraform upgrade: SAM inserted the VPC
    execution policy ahead of the SQS one, so keyed by position the SQS
    attachment moved from ["1"] to ["2"] and the upgrade detached it."""
    before = _attachments(translated(_managed_role_template([BASIC, SQS]), schema))
    after = _attachments(
        translated(_managed_role_template([BASIC, VPC, SQS]), schema),
    )
    assert _detached_after_attach(before, after) == set()
    assert set(after) == {
        "AWSLambdaBasicExecutionRole",
        "AWSLambdaVPCAccessExecutionRole",
        "AWSLambdaSQSQueueExecutionRole",
    }
    # Reordering and removing change nothing else either.
    again = _attachments(translated(_managed_role_template([SQS, XRAY]), schema))
    assert _detached_after_attach(after, again) == set()


def test_a_conditional_managed_policy_is_keyed_under_its_condition(schema):
    t = _managed_role_template(
        [BASIC, {"Fn::If": ["DeployInVPC", VPC, {"Ref": "AWS::NoValue"}]}, SQS]
    )
    tr = translated(t, schema)
    (body,) = moved.attachment_blocks(tr.emitted["SmRole"]).values()
    assert "tostring(i)" not in body
    assert (
        '(local.c_deploy_in_vpc ? tomap({\n    "AWSLambdaVPCAccessExecutionRole"'
        in (body)
    )
    assert set(_attachments(tr)) == {
        "AWSLambdaBasicExecutionRole",
        "AWSLambdaVPCAccessExecutionRole",
        "AWSLambdaSQSQueueExecutionRole",
    }


def test_two_managed_policies_with_one_key_are_refused(schema):
    t = _managed_role_template([BASIC, _managed("AWSLambdaBasicExecutionRole", "x/")])
    with pytest.raises(translate.TranslationError, match="share an attachment key"):
        translated(t, schema)


#: The attachment blocks as release 0.6.18 wrote them (copied from its published
#: module): a plain list, and a list whose only element is conditional.
POSITIONAL_0618 = """\
resource "aws_iam_role_policy_attachment" "sm_role" {
  for_each = { for i, a in [
    "arn:${local.pseudo.partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
    "arn:${local.pseudo.partition}:iam::aws:policy/service-role/AWSLambdaSQSQueueExecutionRole",
  ] : tostring(i) => a }
  role       = aws_iam_role.sm_role.name
  policy_arn = each.value
}

resource "aws_iam_role_policy_attachment" "build_role" {
  for_each = { for i, a in concat((local.c_deploy_in_vpc ? [
    "arn:${local.pseudo.partition}:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
  ] : [])) : tostring(i) => a }
  role       = aws_iam_role.build_role.name
  policy_arn = each.value
}
"""


def test_positional_attachments_move_to_their_policy_keys(schema, tmp_path):
    """Upgrading a deployment of the positional module: each ARN moves from the
    index it holds to its policy's key, so the plan replaces nothing and the
    SQS attachment is neither detached nor created."""
    (tmp_path / "main.tf").write_text(POSITIONAL_0618)
    previous = moved.module_attachment_blocks(tmp_path)
    t = _managed_role_template([BASIC, VPC, SQS])
    t["Resources"]["BuildRole"] = _managed_role_template(
        [{"Fn::If": ["DeployInVPC", VPC, {"Ref": "AWS::NoValue"}]}]
    )["Resources"]["SmRole"]
    tr = translated(t, schema)
    current: dict[str, str] = {}
    for text in tr.emitted.values():
        current.update(moved.attachment_blocks(text))
    result = moved.attachment_key_moves(previous, current, [])
    a = "aws_iam_role_policy_attachment"
    assert result.warnings == []
    assert result.moves == [
        (f'{a}.build_role["0"]', f'{a}.build_role["AWSLambdaVPCAccessExecutionRole"]'),
        (f'{a}.sm_role["0"]', f'{a}.sm_role["AWSLambdaBasicExecutionRole"]'),
        (f'{a}.sm_role["1"]', f'{a}.sm_role["AWSLambdaSQSQueueExecutionRole"]'),
    ]
    items = moved.positional_attachments(previous[f"{a}.sm_role"])
    assert items is not None
    old = {str(i): e for e, i in items}
    renamed = {
        dst.split('"')[1]: old[src.split('"')[1]]
        for src, dst in result.moves
        if ".sm_role[" in src
    }
    after = _attachments(translated(_managed_role_template([BASIC, VPC, SQS]), schema))
    assert _detached_after_attach(renamed, after) == set()
    assert set(after) - set(renamed) == {"AWSLambdaVPCAccessExecutionRole"}
    # The moves are kept in the manifest and carried by the next release, whose
    # previous module is already keyed by policy.
    manifest = {"moves": [{"from": s, "to": d} for s, d in result.moves]}
    assert moved.manifest_errors(manifest) == []
    live = {f"{a}.sm_role", f"{a}.build_role"}
    kept, dropped = moved.carry_history(manifest, [], live)
    assert kept == result.moves and dropped == []
    kept, dropped = moved.carry_history(manifest, [], {f"{a}.sm_role"})
    assert all(".build_role[" not in s for s, _ in kept) and len(dropped) == 1


def test_an_index_after_a_conditional_part_is_reported_not_moved():
    body = (
        "  for_each = { for i, a in concat((local.c ? [\n"
        '    "arn:x:policy/V",\n'
        '  ] : []), ["arn:x:policy/S"]) : tostring(i) => a }\n'
    )
    assert moved.positional_attachments(body) == [
        ('"arn:x:policy/V"', 0),
        ('"arn:x:policy/S"', None),
    ]
    previous = {"aws_iam_role_policy_attachment.r": body}
    current = {
        "aws_iam_role_policy_attachment.r": '  for_each = tomap({\n    "S" = "arn:x:policy/S"\n    "V" = x\n  })\n'
    }
    result = moved.attachment_key_moves(previous, current, [])
    assert result.moves == [
        (
            'aws_iam_role_policy_attachment.r["0"]',
            'aws_iam_role_policy_attachment.r["V"]',
        )
    ]
    assert len(result.warnings) == 1 and '["S"]' in result.warnings[0]


_KEYED = '  for_each = tomap({\n    "S" = "arn:x:policy/S"\n  })\n'


@pytest.mark.parametrize(
    ("old_body", "match"),
    [
        # A for_each of neither the positional nor the keyed form.
        ('  for_each = toset(["arn:x:policy/S"])\n', "cannot read"),
        # Positional, but over an expression that is not a list.
        ("  for_each = { for i, a in var.arns : tostring(i) => a }\n", "cannot read"),
        # Positional, with an ARN expression that yields no policy key.
        (
            "  for_each = { for i, a in [\n    local.arns[0],\n"
            "  ] : tostring(i) => a }\n",
            "no policy key",
        ),
        # Positional, with a part of no shape positional_attachments reads.
        (
            '  for_each = { for i, a in concat(["arn:x:policy/S"], local.more)'
            " : tostring(i) => a }\n",
            "cannot read the part",
        ),
    ],
)
def test_a_previous_attachment_block_that_cannot_be_read_fails(old_body, match):
    """A block whose instances get no move is detached by the upgrade, so not
    reading one is an error naming it rather than a silent omission."""
    address = "aws_iam_role_policy_attachment.r"
    result = moved.attachment_key_moves({address: old_body}, {address: _KEYED}, [])
    assert len(result.errors) == 1, result.errors
    assert address in result.errors[0] and match in result.errors[0]


def test_a_keyed_previous_attachment_block_moves_nothing_and_is_no_error():
    address = "aws_iam_role_policy_attachment.r"
    result = moved.attachment_key_moves({address: _KEYED}, {address: _KEYED}, [])
    assert result.errors == [] and result.moves == [] and result.warnings == []


def test_an_attachment_block_in_an_unread_layout_fails_the_translation(tmp_path):
    """A declared block the block pattern does not match is refused when the
    previous module is read, naming it, instead of being left out."""
    prev = tmp_path / "prev"
    prev.mkdir()
    (prev / "main.tf").write_text(
        POSITIONAL_0618
        + 'resource "aws_iam_role_policy_attachment" "one_line" { role = "x" }\n'
    )
    with pytest.raises(ValueError, match="one_line"):
        moved.module_attachment_blocks(prev)
    out = tmp_path / "m"
    template = tmp_path / "t.json"
    template.write_text(json.dumps(_managed_role_template([BASIC, SQS])))
    args = [str(template), "--offline", "--out", str(out)]
    assert main(args + ["--previous-module", str(prev)]) == 1
    # A block that is read but whose for_each is not: the translation fails too,
    # and a readable positional one translates.
    (prev / "main.tf").write_text(
        'resource "aws_iam_role_policy_attachment" "sm_role" {\n'
        "  for_each   = { for i, a in local.arns : tostring(i) => a }\n"
        "  role       = aws_iam_role.sm_role.name\n"
        "  policy_arn = each.value\n"
        "}\n"
    )
    assert main(args + ["--previous-module", str(prev)]) == 1
    (prev / "main.tf").write_text(POSITIONAL_0618)
    assert main(args + ["--previous-module", str(prev)]) == 0


def test_the_published_0618_attachments_move_to_policy_keys_and_validate(
    standard, tmp_path
):
    """The standard template's attachments rewritten into the positional form
    with each list rotated by one, so no ARN keeps the index the current order
    would give it; every instance moves to its policy's key, and ``terraform
    validate`` accepts the string-keyed blocks."""
    prev_module = tmp_path / "prev"
    shutil.copytree(standard, prev_module, ignore=shutil.ignore_patterns("zips"))
    expected: dict[str, str] = {}
    entry_re = re.compile(r'^\s*"([\w-]+)"\s*=\s*(.+?)\s*$', re.M)
    for f in prev_module.rglob("*.tf"):
        rel = _module_path(f.relative_to(prev_module).as_posix())
        if rel is None:
            continue
        prefix = "".join(f"module.{n}." for n in rel)
        text = f.read_text()
        for label, body in re.findall(
            r'^resource "aws_iam_role_policy_attachment" "(\w+)" \{\n(.*?)^\}',
            text,
            re.M | re.S,
        ):
            each = body.split("\n  role ")[0]
            if "?" in each:
                continue  # conditional lists are covered above
            entries = entry_re.findall(each)
            entries = entries[1:] + entries[:1]
            listed = "".join(f"    {v},\n" for _, v in entries)
            positional = (
                f"  for_each = {{ for i, a in [\n{listed}  ] : tostring(i) => a }}\n"
            )
            text = text.replace(
                body, positional + "  role " + body.split("\n  role ", 1)[1]
            )
            for i, (k, _) in enumerate(entries):
                address = f"{prefix}aws_iam_role_policy_attachment.{label}"
                expected[f'{address}["{i}"]'] = f'{address}["{k}"]'
        f.write_text(text)
    assert expected, "the standard template has managed-policy attachments"
    prev_path = tmp_path / "previous.json"
    meta = json.loads((standard / "idp-terraform.json").read_text())
    prev_path.write_text(json.dumps({"resources": meta["resources"], "moves": []}))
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
        str(prev_module),
    ]
    assert main(args) == 0
    moves = {}
    for f in out.rglob("moved.tf"):
        prefix = "".join(
            f"module.{n}." for n in _module_path(f.relative_to(out).as_posix()) or ()
        )
        for src, dst in _MOVED.findall(f.read_text()):
            if "aws_iam_role_policy_attachment." in src:
                moves[prefix + src] = prefix + dst
    assert moves == expected
    carried = json.loads((out / "idp-terraform.json").read_text())["moves"]
    assert {m["from"]: m["to"] for m in carried if m["from"] in expected} == expected
    report = _validate(out)
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert report["valid"] and not errors, errors[:5]


# --------------------------- C3: moves Terraform applies, in every module
FIXTURE_0616 = Path(__file__).parent / "fixtures" / "0.6.16-inline-policies.json"
_MODULE_CALL = re.compile(r'^module "(\w+)" \{\n(.*?)^\}', re.M | re.S)
_MOVED = re.compile(r"from = (\S+)\n\s*to\s*= (\S+)")


def _moves(text: str) -> list[tuple[str, str]]:
    """The ``moved`` blocks in ``text`` that change an address, without the
    ones that only change a resource's or module call's instance key
    (:func:`moved.instance_key_moves`, a call gaining ``count``), which these
    checks do not model."""
    return [
        (src, dst)
        for src, dst in _MOVED.findall(text)
        if src != f"{dst}[0]" and dst != f"{src}[0]"
    ]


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
        blocks = dict(_moves(own.read_text()))
        seen = set()
        while local in blocks and local not in seen:
            seen.add(local)
            local = blocks[local]
        if seen:
            return "".join(f"module.{p}." for p in path) + local
    root_moved = root / "moved.tf"
    if root_moved.is_file():
        blocks = dict(_moves(root_moved.read_text()))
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
        for src, dst in _moves(root_moved.read_text()):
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


def test_a_renamed_stack_moves_as_a_call_when_both_releases_count_it_alike():
    """A renamed stack is one move of the whole call, ``module.old`` to
    ``module.new``, which Terraform applies to every instance (measured on
    Terraform 1.7.5 with both called with ``count``: the plan is empty), so
    long as the two releases call it alike, or the previous calls are unknown."""
    move = ("module.old", "module.new")
    for previous_calls in (None, {("old",): True}):
        placed = moved.place_moves([move], {("new",)}, previous_calls, {("new",)})
        assert placed == {(): [move]}
    placed = moved.place_moves([move], set(), {("old",): False}, {("new",)})
    assert placed == {(): [move]}


def test_a_renamed_stack_whose_count_changes_is_keyed_at_both_ends():
    """The whole-call move keeps the instance key, so a rename that also adds
    or removes ``count`` lands on an instance the new call does not have, and
    the stack is replaced (measured outside the suite on Terraform 1.7.5 and
    1.17.1 and OpenTofu 1.7.10 and 1.13.9); keyed ends are
    applied and the plan is empty (test_count_changes_are_applied below)."""
    move = ("module.old", "module.new")
    placed = moved.place_moves([move], {("new",)}, {("old",): False}, {("new",)})
    assert placed == {(): [("module.old", "module.new[0]")]}
    placed = moved.place_moves([move], set(), {("old",): True}, {("new",)})
    assert placed == {(): [("module.old[0]", "module.new")]}
    # Inside a parent stack, written in the parent's moved.tf.
    move = ("module.p.module.old", "module.p.module.new")
    placed = moved.place_moves(
        [move], set(), {("p",): False, ("p", "old"): True}, {("p",), ("p", "new")}
    )
    assert placed == {("p",): [("module.old[0]", "module.new")]}


def test_a_stack_that_gains_or_loses_its_condition_moves_its_call():
    """Same identity and address on both sides, so no move is planned, but the
    call moves between ``module.x`` and ``module.x[0]``; Terraform infers that
    for a resource and not for a module call."""
    called = {("x",), ("y",), ("p",), ("p", "c")}
    previous = {("x",): False, ("y",): True, ("p",): True, ("p", "c"): False}
    placed = moved.place_moves([], {("x",), ("p",), ("p", "c")}, previous, called)
    assert placed == {
        (): [("module.x", "module.x[0]"), ("module.y[0]", "module.y")],
        ("p",): [("module.c", "module.c[0]")],
    }
    # Unchanged calls, a call the previous release did not have, or no
    # previous module: nothing.
    assert moved.place_moves([], {("y",)}, previous, {("y",), ("new",)}) == {}
    assert moved.place_moves([], {("x",)}, None, called) == {}


def test_a_count_change_under_a_renamed_stack_is_found_through_the_rename():
    """The parent was renamed and its child gained ``count``: the child's
    previous call is found through the parent's move, and its block goes in
    the renamed parent's moved.tf, where Terraform applies it after the
    parent's (test_count_changes_are_applied below)."""
    moves = [("module.old", "module.new")]
    previous = {("old",): False, ("old", "c"): False}
    placed = moved.place_moves(
        moves, {("new", "c")}, previous, {("new",), ("new", "c")}
    )
    assert placed == {
        (): [("module.old", "module.new")],
        ("new",): [("module.c", "module.c[0]")],
    }
    # A call a move of this release lands on is keyed by that move alone.
    placed = moved.place_moves(moves, {("new",)}, {("old",): False}, {("new",)})
    assert placed == {(): [("module.old", "module.new[0]")]}


def test_an_earlier_releases_rename_does_not_hide_a_count_change():
    """``old`` -> ``new`` was an earlier release's move, kept for deployments
    that skip releases; the previous release already called ``new`` and the
    current one adds ``count``. The earlier move cannot key the call (its
    source is not in the previous release), so the count change gets its own
    block, which Terraform chains after it."""
    moves = [("module.old", "module.new")]
    placed = moved.place_moves(moves, {("new",)}, {("new",): False}, {("new",)})
    assert placed == {
        (): [("module.old", "module.new"), ("module.new", "module.new[0]")]
    }


def test_a_stack_inside_a_renamed_stack_moves_with_it():
    """Renaming a stack moves every stack inside it. A second block naming the
    inner stack by its previous address overlaps the first, and Terraform
    refuses the pair as a cycle; so the inner stack gets a block only if it was
    renamed too, from where the outer move puts it."""
    old = [
        entry("", "OLD", "AWS::CloudFormation::Stack", ["module.old"]),
        entry("OLD", "C", "AWS::CloudFormation::Stack", ["module.old.module.c"]),
        entry("OLD/C", "T", "AWS::DynamoDB::Table", ["module.old.module.c.aws_x.t"]),
    ]
    new = [
        entry("", "NEW", "AWS::CloudFormation::Stack", ["module.new"]),
        entry("NEW", "C", "AWS::CloudFormation::Stack", ["module.new.module.c"]),
        entry("NEW/C", "T", "AWS::DynamoDB::Table", ["module.new.module.c.aws_x.t"]),
    ]
    renames = {"OLD": {"from": "OLD", "to": "NEW", "reason": "r"}}
    result = moved.plan_moves({"resources": old}, new, renames)
    assert result.moves == [("module.old", "module.new")]
    new[1] = entry("NEW", "D", "AWS::CloudFormation::Stack", ["module.new.module.d"])
    new[2] = entry(
        "NEW/D", "T", "AWS::DynamoDB::Table", ["module.new.module.d.aws_x.t"]
    )
    renames["OLD/C"] = {"from": "OLD/C", "to": "NEW/D", "reason": "r"}
    result = moved.plan_moves({"resources": old}, new, renames)
    assert result.moves == [
        ("module.old", "module.new"),
        ("module.new.module.c", "module.new.module.d"),
    ]
    placed = moved.place_moves(result.moves, set(), {("old",): False}, None)
    assert placed == {
        (): [("module.old", "module.new")],
        ("new",): [("module.c", "module.d")],
    }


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
    assert _moves((out / "moved.tf").read_text()) == [
        ("module.oldstack[0].aws_iam_role.sm_role", "aws_iam_role.sm_role")
    ]


def _calls_tree(calls: dict[tuple[str, ...], bool], extra: dict[str, str]) -> dict:
    """A module tree calling ``calls`` (``{path: with count}``), each module
    holding one ``terraform_data``, laid out as the translator lays one out."""
    files: dict[str, str] = dict(extra)
    for path, counted in calls.items():
        parent = "".join(f"modules/{n}/" for n in path[:-1])
        count = "  count  = 1\n" if counted else ""
        files[f"{parent}calls.tf"] = files.get(f"{parent}calls.tf", "") + (
            f'module "{path[-1]}" {{\n  source = "./modules/{path[-1]}"\n{count}}}\n'
        )
        files[f"{parent}modules/{path[-1]}/data.tf"] = (
            'resource "terraform_data" "q" {\n  input = "b"\n}\n'
        )
    return files


#: Previous release's calls -> current release's, for every count change and
#: rename shape place_moves handles. ``x`` and ``y`` change count; ``old`` and
#: ``o2`` are renamed with a count change; ``q`` is renamed and its child ``d``
#: loses count; ``p`` keeps its call and its child ``c`` gains count; ``same``
#: is renamed to ``kept`` with count on both sides.
COUNT_CHANGE_PREVIOUS = {
    ("x",): False,
    ("y",): True,
    ("old",): True,
    ("o2",): False,
    ("q",): False,
    ("q", "d"): True,
    ("p",): True,
    ("p", "c"): False,
    ("same",): True,
}
COUNT_CHANGE_CURRENT = {
    ("x",): True,
    ("y",): False,
    ("new",): False,
    ("n2",): True,
    ("r",): False,
    ("r", "d"): False,
    ("p",): True,
    ("p", "c"): True,
    ("kept",): True,
}
COUNT_CHANGE_MOVES = [
    ("module.old", "module.new"),
    ("module.o2", "module.n2"),
    ("module.q", "module.r"),
    ("module.same", "module.kept"),
    # A resource leaving a stack that gains count, keyed by the previous calls.
    ("module.x.terraform_data.out", "terraform_data.out"),
]


def test_count_changes_are_applied(tmp_path):
    """Planned by Terraform: every count-change and rename shape above, with
    the blocks place_moves writes, gives an empty plan. Without them (the
    whole-call rename and no call move, as before) the plan replaced the
    stacks; this test then fails on the plan line."""
    cached = _cached_terraform()
    if cached is None:
        _no_terraform(
            "no cached terraform binary and providers; run `make terraform-check`"
        )
    exe = cached[0]
    root = tmp_path / "m"
    out_r = 'resource "terraform_data" "out" {\n  input = "o"\n}\n'
    _write_tree(root, _calls_tree(COUNT_CHANGE_PREVIOUS, {"modules/x/out.tf": out_r}))
    env = {**os.environ, "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1"}
    env.pop("TF_CLI_ARGS", None)

    def tf(*argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(  # nosec B603 - fixed argv, no shell
            [str(exe), *argv, "-input=false", "-no-color"],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    assert tf("init").returncode == 0
    applied = tf("apply", "-auto-approve")
    assert applied.returncode == 0, applied.stderr
    previous_calls = moved.module_calls(root)
    assert previous_calls == COUNT_CHANGE_PREVIOUS
    shutil.rmtree(root / "modules")
    for f in root.glob("*.tf"):
        f.unlink()
    _write_tree(root, _calls_tree(COUNT_CHANGE_CURRENT, {"out.tf": out_r}))
    current = moved.module_calls(root)
    assert current == COUNT_CHANGE_CURRENT
    placed = moved.place_moves(
        COUNT_CHANGE_MOVES,
        {p for p, c in current.items() if c},
        previous_calls,
        set(current),
    )
    for path, block in placed.items():
        where = root.joinpath(*[x for n in path for x in ("modules", n)])
        (where / "moved.tf").write_text(moved.moved_tf(block))
    assert tf("init").returncode == 0
    plan = tf("plan")
    assert plan.returncode == 0, plan.stderr
    assert "Plan: 0 to add, 0 to change, 0 to destroy." in plan.stdout, plan.stdout
    for line in (
        "module.x.terraform_data.q has moved to module.x[0].terraform_data.q",
        "module.y[0].terraform_data.q has moved to module.y.terraform_data.q",
        "module.old[0].terraform_data.q has moved to module.new.terraform_data.q",
        "module.o2.terraform_data.q has moved to module.n2[0].terraform_data.q",
        "module.q.module.d[0].terraform_data.q has moved to "
        "module.r.module.d.terraform_data.q",
        "module.p[0].module.c.terraform_data.q has moved to "
        "module.p[0].module.c[0].terraform_data.q",
        "module.same[0].terraform_data.q has moved to module.kept[0].terraform_data.q",
        "module.x.terraform_data.out has moved to terraform_data.out",
    ):
        assert line in plan.stdout, (line, plan.stdout)


def test_the_cli_moves_a_stack_that_gains_its_condition(standard, tmp_path):
    """End to end over the standard template: a previous module that called the
    knowledge-base stack without ``count`` gets a root block moving the call to
    its ``[0]`` instance, and the module still validates."""
    previous_calls = moved.module_calls(standard)
    assert previous_calls[("documentkb",)] is True
    prev = tmp_path / "prev"
    _write_tree(
        prev,
        {
            "main.tf": "".join(
                f'module "{p[0]}" {{\n  source = "./x"\n'
                + ("  count  = 1\n" if c and p != ("documentkb",) else "")
                + "}\n"
                for p, c in previous_calls.items()
                if len(p) == 1
            )
        },
    )
    out = tmp_path / "m"
    args = [str(REPO / "template.yaml"), "--offline", "--out", str(out)]
    assert main([*args, "--previous-module", str(prev)]) == 0
    assert _MOVED.findall((out / "moved.tf").read_text()) == [
        ("module.documentkb", "module.documentkb[0]")
    ]
    report = _validate(out)
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert report["valid"] and not errors, errors[:5]


def test_no_stack_changes_count_on_the_upgrade_from_0616(standard):
    """The published 0.6.16 module's calls (every module path its manifest's
    addresses are under, and the ones it called with ``count``) against the
    current template's: no call changes count, so that upgrade needs no call
    move."""
    fx = json.loads(FIXTURE_0616.read_text())
    counted_0616 = {tuple(p) for p in fx["countedModules"]}
    paths = {moved._container(a)[0] for e in fx["resources"] for a in e["addresses"]}
    previous_calls = {
        p[:n]: p[:n] in counted_0616 for p in paths for n in range(1, len(p) + 1)
    }
    assert counted_0616 and set(previous_calls) > counted_0616
    current = moved.module_calls(standard)
    assert set(current) & set(previous_calls), "the two releases share no stack"
    counted = {p for p, c in current.items() if c}
    assert moved.place_moves([], counted, previous_calls, set(current)) == {}


# ------------------------- a previous manifest of the wrong shape is refused
def test_the_manifests_the_translator_reads_have_the_shape_it_checks(standard):
    """The published 0.6.16 manifest's resources and the one this translator
    writes, moves included, pass the shape check."""
    fx = json.loads(FIXTURE_0616.read_text())
    assert fx["resources"]
    assert moved.manifest_errors({"resources": fx["resources"]}) == []
    own = json.loads((standard / "idp-terraform.json").read_text())
    own["moves"] = [{"from": "aws_x.a", "to": "module.b.aws_x.a"}]
    assert own["resources"] and moved.manifest_errors(own) == []
    assert moved.manifest_errors({}) == []
    assert moved.manifest_errors({"resources": None, "moves": None}) == []


_GOOD_RESOURCE = entry("", "SmRole", "AWS::IAM::Role", ["aws_iam_role.sm_role"])


@pytest.mark.parametrize(
    ("manifest", "says"),
    [
        ({"resources": {}}, "resources is a dict, not a list"),
        ({"resources": ["x"]}, "resources[0] is a str, not an object"),
        ({"resources": [{**_GOOD_RESOURCE, "stack": None}]}, "resources[0].stack"),
        (
            {
                "resources": [
                    {k: v for k, v in _GOOD_RESOURCE.items() if k != "cfnType"}
                ]
            },
            "resources[0].cfnType is None, not a string",
        ),
        (
            {"resources": [{**_GOOD_RESOURCE, "address": "sm_role"}]},
            "resources[0].address is 'sm_role', not a Terraform address",
        ),
        (
            {"resources": [{**_GOOD_RESOURCE, "addresses": "aws_iam_role.sm_role"}]},
            "resources[0].addresses is 'aws_iam_role.sm_role', not a list",
        ),
        (
            {"resources": [{**_GOOD_RESOURCE, "addresses": [3]}]},
            "resources[0].addresses[0] is 3, not a Terraform address",
        ),
        (
            {"resources": [{**_GOOD_RESOURCE, "inlinePolicies": []}]},
            "resources[0].inlinePolicies is [], not an object",
        ),
        (
            {"resources": [{**_GOOD_RESOURCE, "inlinePolicies": {"x": "n"}}]},
            "resources[0].inlinePolicies key is 'x', not a Terraform address",
        ),
        (
            {
                "resources": [
                    {**_GOOD_RESOURCE, "inlinePolicies": {"aws_iam_role_policy.p": 1}}
                ]
            },
            "inlinePolicies['aws_iam_role_policy.p'] is 1, not a string",
        ),
        ({"moves": {"from": "a.b"}}, "moves is a dict, not a list"),
        ({"moves": [{"from": "aws_x.a"}]}, "moves[0].to is None"),
        (
            {"moves": [{"from": "aws_x.a", "to": "aws_x.b\n}\nresource"}]},
            "moves[0].to is 'aws_x.b\\n}\\nresource', not a Terraform address",
        ),
    ],
    ids=[
        "resources-not-a-list",
        "resource-not-an-object",
        "stack-null",
        "cfn-type-missing",
        "address-not-an-address",
        "addresses-not-a-list",
        "addresses-member-not-a-string",
        "policies-not-an-object",
        "policy-key-not-an-address",
        "policy-name-not-a-string",
        "moves-not-a-list",
        "move-end-missing",
        "move-end-not-an-address",
    ],
)
def test_a_previous_manifest_of_the_wrong_shape_is_refused(
    manifest, says, role_template_file, tmp_path, capsys
):
    """Valid JSON whose contents the move generation cannot read ends in the
    translator's ``translation failed:`` line naming the value, not a
    traceback, and writes no module."""
    path = tmp_path / "previous.json"
    path.write_text(json.dumps(manifest))
    out = tmp_path / "out"
    rc = main(
        [str(role_template_file), "--out", str(out), "--previous-manifest", str(path)]
    )
    err = capsys.readouterr().err
    assert rc == 1
    assert err.startswith(
        f"translation failed: --previous-manifest {path}: not an idp-terraform.json: "
    ), err
    assert says in err, err
    assert not out.exists()


def test_a_call_moved_between_modules_is_keyed_by_that_move_alone():
    """The cross-module move of a call keys both its ends itself, so the call
    it lands on gets no second block."""
    placed = moved.place_moves(
        [("module.a.module.x", "module.x")],
        set(),
        {("a",): False, ("a", "x"): True},
        {("a",), ("x",)},
    )
    assert placed == {(): [("module.a.module.x[0]", "module.x")]}


def test_called_modules_lists_every_nested_call():
    """Every module path at every depth, counted or not, which is what
    place_moves needs to find a nested call whose count changed."""
    from types import SimpleNamespace

    from idp_tf.cli import called_modules, counted_modules

    def tree(calls: dict):
        plans, children = {}, {}
        for name, (condition, sub) in calls.items():
            plans[name] = SimpleNamespace(kind="module", name=name, condition=condition)
            children[name] = tree(sub)
        plans["r"] = SimpleNamespace(kind="resource", name="r", condition=None)
        return SimpleNamespace(plans=plans, children=children)

    tr = tree({"a": (None, {"b": ("C", {"c": (None, {})})}), "d": ("C", {})})
    assert called_modules(tr) == {("a",), ("a", "b"), ("a", "b", "c"), ("d",)}
    assert counted_modules(tr) == {("a", "b"), ("d",)}


def _stack_entries(calls: dict[tuple[str, ...], bool]) -> list[dict]:
    """Manifest entries for the trees ``_calls_tree`` writes: one stack entry
    per call and its ``terraform_data`` (logical id ``Q``)."""
    out = []
    for path in calls:
        address = moved._call_address(path)
        stacks = [n.upper() for n in path]
        out.append(
            entry(
                "/".join(stacks[:-1]),
                stacks[-1],
                "AWS::CloudFormation::Stack",
                [address],
            )
        )
        out.append(
            entry(
                "/".join(stacks),
                "Q",
                "AWS::SSM::Parameter",
                [f"{address}.terraform_data.q"],
            )
        )
    return out


@pytest.mark.parametrize(
    ("previous", "current", "renames"),
    [
        # A stack inside a renamed stack, moving with it, its child gaining count.
        (
            {("old",): False, ("old", "c"): False, ("old", "c", "e"): False},
            {("new",): False, ("new", "c"): False, ("new", "c", "e"): True},
            {"OLD": "NEW"},
        ),
        # Renamed inside a renamed stack, its child gaining or losing count.
        (
            {("old",): False, ("old", "c"): False, ("old", "c", "e"): False},
            {("new",): False, ("new", "d"): False, ("new", "d", "e"): True},
            {"OLD": "NEW", "OLD/C": "NEW/D"},
        ),
        (
            {("old",): True, ("old", "c"): False, ("old", "c", "e"): True},
            {("new",): True, ("new", "d"): True, ("new", "d", "e"): False},
            {"OLD": "NEW", "OLD/C": "NEW/D"},
        ),
    ],
    ids=["moves-with-parent", "renamed-in-renamed-gains", "renamed-in-renamed-loses"],
)
def test_nested_renames_with_count_changes_are_applied(
    previous, current, renames, tmp_path
):
    """Planned by Terraform from the manifests through the written blocks, as
    the CLI does it (plan_moves, carry_history, place_moves): stacks renamed
    inside renamed stacks, and count changes below them, give an empty plan."""
    cached = _cached_terraform()
    if cached is None:
        _no_terraform(
            "no cached terraform binary and providers; run `make terraform-check`"
        )
    exe = cached[0]
    root = tmp_path / "m"
    _write_tree(root, _calls_tree(previous, {}))
    env = {**os.environ, "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1"}
    env.pop("TF_CLI_ARGS", None)

    def tf(*argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(  # nosec B603 - fixed argv, no shell
            [str(exe), *argv, "-input=false", "-no-color"],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    assert tf("init").returncode == 0
    applied = tf("apply", "-auto-approve")
    assert applied.returncode == 0, applied.stderr
    previous_calls = moved.module_calls(root)
    assert previous_calls == previous
    shutil.rmtree(root / "modules")
    for f in root.glob("*.tf"):
        f.unlink()
    _write_tree(root, _calls_tree(current, {}))
    table = {k: {"from": k, "to": v, "reason": "r"} for k, v in renames.items()}
    resources = _stack_entries(current)
    plan = moved.plan_moves({"resources": _stack_entries(previous)}, resources, table)
    assert not plan.errors and not plan.warnings, (plan.errors, plan.warnings)
    live = {a for e in resources for a in e["addresses"]}
    moves, dropped = moved.carry_history({}, plan.moves, live)
    assert not dropped
    placed = moved.place_moves(
        moves, {p for p, c in current.items() if c}, previous_calls, set(current)
    )
    for path, block in placed.items():
        where = root.joinpath(*[x for n in path for x in ("modules", n)])
        (where / "moved.tf").write_text(moved.moved_tf(block))
    assert tf("init").returncode == 0
    result = tf("plan")
    assert result.returncode == 0, result.stderr
    assert "Plan: 0 to add, 0 to change, 0 to destroy." in result.stdout, (
        placed,
        result.stdout,
    )


# --------------------------------------- awscc adoption onto the current module
#: How each published module with awscc resources keyed them
#: (``scripts/awscc_kinds_fixture.py``). An upgrade from any of them adopts those
#: resources at this module's addresses (``idp_sdk._core.terraform_adopt``).
AWSCC_KIND_FIXTURES = sorted(
    (Path(__file__).parent / "fixtures").glob("*-awscc-instance-kinds.json")
)
_IMPORT_PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)*)\}")
_MODULE_CALL = re.compile(r'^module "(\w+)" \{\n(.*?)^\}', re.M | re.S)
_IMPORT_TO = re.compile(
    r"^((?:module\.\w+(?:\[[^\]]*\])?\.)*)([a-z0-9_]+\.[a-z0-9_]+)(\[[^\]]*\])?$"
)
#: The stack KMS key and its alias: awscc without ``count`` in 0.6.15, and
#: ``count = local.c_create_stack_kms_key ? 1 : 0`` in this module.
STACK_KEY_IMPORTS = (
    "aws_kms_key.customer_managed_encryption_key[0]",
    "aws_kms_alias.customer_managed_encryption_key_alias[0]",
)


def _module_tree_kinds(root: Path) -> tuple[dict[str, str], set[str]]:
    """``(instance kind by address, counted module paths)`` of a generated module
    tree, every address from its root and without instance keys."""
    kinds: dict[str, str] = {}
    counted: set[str] = set()
    for tf in sorted(root.rglob("*.tf")):
        parts = tf.relative_to(root).parts[:-1]
        if len(parts) % 2 or any(p != "modules" for p in parts[::2]):
            continue
        prefix = "".join(f"module.{n}." for n in parts[1::2])
        text = tf.read_text()
        kinds.update(moved.instance_kinds(text, prefix))
        for name, body in _MODULE_CALL.findall(text):
            if re.search(r"^  count\s*=", body, re.M):
                counted.add(f"{prefix}module.{name}")
    return kinds, counted


def _placeholder_attributes(manifest: dict) -> dict:
    """State attributes giving every import id placeholder of the manifest a value."""
    attributes: dict = {}
    for entry in manifest["adoptions"]:
        for target in entry["to"]:
            for path in _IMPORT_PLACEHOLDER.findall(target["importId"]):
                node = attributes
                *parents, leaf = path.split(".")
                for part in parents:
                    node = node.setdefault(part, {})
                node.setdefault(leaf, "v1")
    return attributes


def _published_state(fixture: dict, manifest: dict) -> dict:
    """A raw state holding every awscc resource the published module declares,
    keyed as it keyed them, under ``module.idp`` as idp-cli calls the module."""
    counted = {
        ".".join(f"module.{n}" for n in path) for path in fixture["countedModules"]
    }
    attributes = _placeholder_attributes(manifest)
    resources = []
    for address, kind in fixture["awscc"].items():
        *module_parts, rtype, name = address.split(".")
        module, rel = "module.idp", ""
        for i in range(0, len(module_parts), 2):
            rel = f"{rel}.{module_parts[i]}.{module_parts[i + 1]}".lstrip(".")
            module += f".module.{module_parts[i + 1]}"
            if rel in counted:
                module += "[0]"
        assert kind in ("count", "single"), (address, kind)
        resources.append(
            {
                "mode": "managed",
                "module": module,
                "type": rtype,
                "name": name,
                "instances": [
                    {
                        **({"index_key": 0} if kind == "count" else {}),
                        "attributes": attributes,
                    }
                ],
            }
        )
    return {"version": 4, "resources": resources}


def _published_adoption(standard: Path, fixture_path: Path) -> list:
    """The imports ``idp-cli deploy --terraform`` writes when it upgrades a
    deployment of the published module onto this one."""
    from idp_sdk._core import terraform_adopt as adopt  # noqa: TID251

    manifest = json.loads((standard / "idp-terraform.json").read_text())
    fixture = json.loads(fixture_path.read_text())
    state = _published_state(fixture, manifest)
    return [i for a in adopt.plan_adoptions(state, manifest) for i in a.imports]


def _root_relative(address: str) -> str:
    assert address.startswith("module.idp."), address
    return address[len("module.idp.") :]


@pytest.mark.parametrize(
    "fixture_path", AWSCC_KIND_FIXTURES, ids=lambda p: p.name.split("-")[0]
)
def test_every_awscc_adoption_imports_at_an_instance_this_module_has(
    standard, fixture_path
):
    """Each ``import`` an upgrade from a published module writes names an
    instance this module declares: ``[0]`` exactly where the resource (or the
    module holding it) has ``count``, no key where it has neither ``count`` nor
    ``for_each``. A resource keyed differently in the published module (the
    stack KMS key and its alias had no ``count`` in 0.6.15) is the case the
    old instance key must not be carried over for.

    The expected kinds are read with the same ``moved.instance_kinds`` the
    manifest's ``instanceKind`` comes from, so this checks the SDK's use of the
    field against the published states; whether Terraform accepts the result is
    pinned by the ``terraform validate`` and mock-plan tests below."""
    kinds, counted = _module_tree_kinds(standard)
    imports = _published_adoption(standard, fixture_path)
    assert imports, f"{fixture_path.name}: no adoption at all would pass vacuously"
    wrong = []
    for imp in imports:
        rel = _root_relative(imp.to)
        m = _IMPORT_TO.fullmatch(rel)
        assert m, rel
        modules, resource, key = m.groups()
        module_path = modules.rstrip(".")
        for call in re.finditer(r"(module\.\w+)(\[[^\]]*\])?", module_path):
            at = module_path[: call.end(1)]
            at = re.sub(r"\[[^\]]*\]", "", at)
            if (call.group(2) == "[0]") != (at in counted):
                wrong.append(f"{rel}: module {at} keyed {call.group(2)!r}")
        address = re.sub(r"\[[^\]]*\]", "", modules) + resource
        kind = kinds.get(address)
        if kind is None:
            wrong.append(f"{rel}: this module declares no {address}")
        elif kind == "count" and key != "[0]":
            wrong.append(f"{rel}: {address} has count, so the import needs [0]")
        elif kind == "single" and key is not None:
            wrong.append(f"{rel}: {address} has no count, so no key")
        elif kind == "for_each" and not (key or "").startswith('["'):
            wrong.append(f"{rel}: {address} has for_each, so a string key")
    assert not wrong, "\n".join(wrong)
    if fixture_path.name.startswith("0.6.15-"):
        # The case found live: non-vacuity for the check above.
        assert set(STACK_KEY_IMPORTS) <= {_root_relative(i.to) for i in imports}


def _forgotten(tree: Path) -> set[str]:
    """Every address a ``removed`` block in ``tree`` forgets, from the root
    module and without instance keys, as the manifest's ``adoptions`` name them."""
    out: set[str] = set()
    for path in tree.rglob("removed.tf"):
        parts = path.parent.relative_to(tree).parts
        prefix = "".join(f"module.{parts[i + 1]}." for i in range(0, len(parts), 2))
        text = path.read_text()
        out.update(
            prefix + a for a in re.findall(r"^removed \{\n  from = (\S+)", text, re.M)
        )
    return out


def test_every_awscc_adoption_is_forgotten_by_the_module(standard):
    """A root configuration that upgrades without ``idp-cli terraform
    adopt-awscc`` must not destroy what an earlier release wrote with awscc:
    each adoption's ``from`` has a ``removed`` block with ``destroy = false`` in
    the module that holds it, so such a plan forgets the old resource instead."""
    manifest = json.loads((standard / "idp-terraform.json").read_text())
    adopted = {entry["from"] for entry in manifest["adoptions"] if "from" in entry}
    assert adopted, "no adoption at all would pass vacuously"
    missing = sorted(adopted - _forgotten(standard))
    assert not missing, missing


def _one_queue_template(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "AWSTemplateFormatVersion": "2010-09-09",
                "Resources": {"Queue": {"Type": "AWS::SQS::Queue"}},
            }
        )
    )
    return path


def test_an_adoption_the_previous_manifest_already_forgot_is_forgotten_once(tmp_path):
    """A carried ``forgottenAddresses`` entry naming an adoption's ``from`` gets one
    ``removed`` block, not two (Terraform refuses a duplicate), and stays the only
    entry ``forgottenAddresses`` records: the awscc forgets are not written there."""
    template = _one_queue_template(tmp_path / "template.json")
    out = tmp_path / "m"
    assert main([str(template), "--offline", "--out", str(out)]) == 0
    adopted = [
        e["from"]
        for e in json.loads((out / "idp-terraform.json").read_text())["adoptions"]
        if "from" in e
    ]
    assert adopted == ["awscc_sqs_queue.queue"], adopted
    assert (
        re.findall(
            r"^removed \{\n  from = (\S+)", (out / "removed.tf").read_text(), re.M
        )
        == adopted
    )
    assert (
        json.loads((out / "idp-terraform.json").read_text())["forgottenAddresses"] == []
    )

    previous = tmp_path / "previous.json"
    previous.write_text(
        json.dumps({"resources": [], "forgottenAddresses": adopted, "moves": []})
    )
    again = tmp_path / "again"
    argv = [str(template), "--offline", "--out", str(again)]
    assert main([*argv, "--previous-manifest", str(previous)]) == 0
    assert (
        re.findall(
            r"^removed \{\n  from = (\S+)", (again / "removed.tf").read_text(), re.M
        )
        == adopted
    )
    manifest = json.loads((again / "idp-terraform.json").read_text())
    assert manifest["forgottenAddresses"] == adopted


def _import_blocks(imports: list) -> str:
    return "".join(
        f"import {{\n  to = {_root_relative(i.to)}\n  id = {json.dumps(i.id)}\n}}\n\n"
        for i in imports
    )


def _gate():
    import importlib.util

    name = "_tf_gate_for_adoption"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, REPO / "scripts" / "terraform_check.py"
    )
    assert spec and spec.loader
    gate = importlib.util.module_from_spec(spec)
    sys.modules[name] = gate
    spec.loader.exec_module(gate)
    return gate


def test_the_0615_adoption_validates_against_this_module(standard, tmp_path):
    """Every import block an upgrade from the published 0.6.15 module writes,
    put beside this module as its root (addresses relative to it), passes
    ``terraform validate``, which refuses a ``to`` without ``[0]`` on a counted
    resource ("Invalid import 'to' expression") and one with ``[0]`` on a
    resource that has no ``count``.

    Run with the newest cached Terraform: 1.7.5 does not check an import's key
    at ``validate`` (measured; its plan refuses it as "Configuration for import
    target does not exist" instead, which the mock-plan test below covers). The
    same blocks with the stack key's ``[0]`` dropped, the defect found live, must
    fail, so the check cannot pass on a binary that stops making it."""
    fixture = next(p for p in AWSCC_KIND_FIXTURES if p.name.startswith("0.6.15-"))
    imports = _published_adoption(standard, fixture)
    root = tmp_path / "m"
    shutil.copytree(standard, root)
    adoption_file = root / "zz_adopt_awscc.tf"
    adoption_file.write_text(_import_blocks(imports))
    report = _validate(root, newest=True)
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert report["valid"] and not errors, errors[:5]
    broken = _import_blocks(imports)
    for address in STACK_KEY_IMPORTS:
        broken = broken.replace(f"to = {address}\n", f"to = {address[:-3]}\n")
    assert broken != _import_blocks(imports)
    adoption_file.write_text(broken)
    report = _validate(root, newest=True)
    summaries = {d["summary"] for d in report["diagnostics"]}
    assert not report["valid"] and "Invalid import 'to' expression" in summaries


def test_the_stack_key_adoption_plans_and_is_refused_when_the_settings_leave_it_out(
    standard, tmp_path
):
    """The stack KMS key and its alias, adopted from 0.6.15 at ``[0]``: under the
    defaults the offline mock plan (``make terraform-check``'s, with its mock
    providers; an import from a mock provider needs ``override_resource``)
    imports them, and with ``CustomerManagedKmsKeyArn`` set, which leaves the
    key out of this module, Terraform refuses the plan with the error idp-cli
    explains (``terraform_adopt.ADOPTION_TARGET_ABSENT_MARKER``) instead of the
    adoption dropping the key out of state."""
    from idp_sdk._core import terraform_adopt as adopt  # noqa: TID251

    fixture = next(p for p in AWSCC_KIND_FIXTURES if p.name.startswith("0.6.15-"))
    imports = [
        i
        for i in _published_adoption(standard, fixture)
        if _root_relative(i.to) in STACK_KEY_IMPORTS
    ]
    assert sorted(_root_relative(i.to) for i in imports) == sorted(STACK_KEY_IMPORTS)
    root = tmp_path / "m"
    shutil.copytree(standard, root)
    (root / "zz_adopt_awscc.tf").write_text(_import_blocks(imports))
    report = _validate(root)  # also initialises root from the offline cache
    assert report["valid"], report["diagnostics"][:5]
    cached = _cached_terraform()
    assert cached is not None
    exe, _ = cached
    gate = _gate()
    (defaults,) = [
        c for c in gate.plan_cases(root, probe=False) if c.name == "defaults"
    ]
    supplied = {
        **defaults.variables,
        "customer_managed_kms_key_arn": (
            "arn:aws:kms:us-east-1:123456789012:key/1234abcd-12ab-34cd-56ef-1234567890ab"
        ),
    }

    def run(name: str, variables: dict) -> str:
        lines = [f'run "{name}" {{', "  command = plan", "  variables {"]
        lines += [f"    {k} = {json.dumps(v)}" for k, v in sorted(variables.items())]
        lines += ["  }", "}", ""]
        return "\n".join(lines)

    overrides = "".join(
        f"override_resource {{\n  target = {_root_relative(i.to).split('[')[0]}\n"
        '  values = { arn = "arn:aws:kms:us-east-1:123456789012:key/k", '
        'key_id = "k" }\n}\n'
        for i in imports
    )
    tests = root / "zz_adoption_tests"
    tests.mkdir()
    (tests / "adopt.tftest.hcl").write_text(
        "\n".join(
            [
                gate.mock_providers(*gate.PLAN_PSEUDO_PARAMETERS[None]),
                overrides,
                run("defaults", defaults.variables),
                run("supplied_key", supplied),
            ]
        )
    )
    result = subprocess.run(  # nosec B603 - fixed argv, no shell
        [str(exe), "test", "-test-directory=zz_adoption_tests", "-no-color"],
        cwd=root,
        env=gate.plan_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=gate.PLAN_TIMEOUT_SECONDS,
    )
    text = result.stdout + result.stderr
    assert 'run "defaults"... pass' in text, text[-3000:]
    assert 'run "supplied_key"... fail' in text, text[-3000:]
    assert adopt.ADOPTION_TARGET_ABSENT_MARKER in text, text[-3000:]
    assert "aws_kms_key.customer_managed_encryption_key[0]" in text, text[-3000:]


def _queue_template(condition: bool) -> dict:
    queue: dict = {"Type": "AWS::SQS::Queue", "Properties": {}}
    template: dict = {"Resources": {"Queue": queue}}
    if condition:
        queue["Condition"] = "Make"
        template["Parameters"] = {"Make": {"Type": "String", "Default": "true"}}
        template["Conditions"] = {"Make": {"Fn::Equals": [{"Ref": "Make"}, "true"]}}
    return template


@pytest.mark.parametrize("condition, kind", [(False, "single"), (True, "count")])
def test_an_adoption_target_records_how_this_module_keys_it(schema, condition, kind):
    """``instanceKind`` comes from the rendered block: a conditional resource has
    ``count``, an unconditional one has neither."""
    from idp_tf.cli import tree_adoptions

    tr = translated(_queue_template(condition), schema)
    (entry,) = tree_adoptions(tr)
    assert [t["instanceKind"] for t in entry["to"]] == [kind]


def test_an_adoption_target_the_module_did_not_write_fails_the_translation(schema):
    """A target with no rendered resource block has no known key, so the
    translation fails rather than writing an import an upgrade would get wrong."""
    from idp_tf.cli import tree_adoptions

    tr = translated(_queue_template(False), schema)
    with pytest.raises(translate.TranslationError, match="instance key"):
        tree_adoptions(tr, kinds={})
