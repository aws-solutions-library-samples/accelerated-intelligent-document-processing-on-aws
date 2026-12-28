"""The translator plug-in interface (``idp_tf.plugin``, issue #2624).

A plug-in claims CloudFormation types; each claimed resource becomes the
``module`` block it describes, and every reference to the resource resolves
through the module outputs it names. These tests pin:

- fragments: the block the translator writes around the plug-in's arguments
  (``count`` for a condition, ``depends_on``), references in IAM policy
  documents, ``Fn::Sub`` and ``DependsOn``, nested modules, and each refusal;
- loading a plug-in from a file and from a module name, and what is refused;
- the CLI on the standard template: without a claim the tree is byte for byte
  the tree without a plug-in, and with the example plug-in
  (``examples/s3_bucket_plugin``) every template bucket is a module call;
- with a cached Terraform (``make terraform-check`` fills it), the example
  plug-in's tree validates, and plans offline through ``terraform test`` with
  mock providers, which answer every data source and computed attribute
  without reaching AWS.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path
from typing import Any, NoReturn

import pytest
from idp_tf import completeness, safety
from idp_tf.aws_mappers_storage import S3_SUBRESOURCES
from idp_tf.awscc_schema import AwsccSchema
from idp_tf.cli import VENDORED_SCHEMA, called_modules, counted_modules, main
from idp_tf.plugin import (
    ClaimedResource,
    ModuleCall,
    Plugin,
    PluginError,
    load,
)
from idp_tf.translate import TranslationError, Translator

REPO = Path(__file__).resolve().parents[3]
TRANSLATOR = REPO / "terraform" / "translator"
EXAMPLE = TRANSLATOR / "examples" / "s3_bucket_plugin" / "plugin.py"
PLAN_TEST = Path(__file__).resolve().parent / "fixtures" / "plugin_plan.tftest.hcl"

REQUIRE_TERRAFORM_CACHE = os.environ.get("IDP_REQUIRE_TERRAFORM_CACHE") == "1"


def _no_terraform(reason: str) -> NoReturn:
    """Skip for want of the binary cache, or fail where it is required."""
    if REQUIRE_TERRAFORM_CACHE:
        pytest.fail(f"IDP_REQUIRE_TERRAFORM_CACHE=1, but {reason}")
    pytest.skip(reason)


@pytest.fixture(scope="module")
def schema() -> AwsccSchema:
    return AwsccSchema(VENDORED_SCHEMA)


def bucket_call(resource: ClaimedResource, **overrides: Any) -> ModuleCall:
    props = dict(resource.properties)
    inputs = {"name": resource.expr(props.pop("BucketName", resource.logical_id))}
    for k, v in props.items():
        inputs[re.sub(r"(?<!^)(?=[A-Z])", "_", k).lower()] = resource.expr(v)
    fields: dict[str, Any] = {
        "source": f"{resource.root}/approved/s3",
        "inputs": inputs,
        "ref": "name",
        "attributes": {"Arn": "bucket_arn", "DomainName": "domain"},
        "stateful": ("aws_s3_bucket.this",),
    }
    fields.update(overrides)
    return ModuleCall(**fields)


def make_plugin(emit=bucket_call, claims=("AWS::S3::Bucket",), **extra) -> Plugin:
    module = types.ModuleType("test_plugin")
    module.CLAIMS = set(claims)  # type: ignore[attr-defined]
    module.emit = emit  # type: ignore[attr-defined]
    for k, v in extra.items():
        setattr(module, k, v)
    return Plugin(module, "test_plugin")


def render(template: dict, schema: AwsccSchema, plugin: Plugin | None, **kw) -> str:
    return Translator(template, schema, plugin=plugin, **kw).render()["main.tf"]


def _block(text: str, header: str) -> str:
    start = text.index(header + " {\n")
    return text[start : text.index("\n}\n", start) + 3]


TEMPLATE: dict[str, Any] = {
    "Conditions": {"MakeExtra": {"Fn::Equals": [{"Ref": "Mode"}, "extra"]}},
    "Parameters": {"Mode": {"Type": "String", "Default": "plain"}},
    "Resources": {
        "Data": {
            "Type": "AWS::S3::Bucket",
            "Properties": {
                "BucketName": "data-bucket",
                "VersioningConfiguration": {"Status": "Enabled"},
            },
        },
        "Extra": {"Type": "AWS::S3::Bucket", "Condition": "MakeExtra"},
        "Reader": {
            "Type": "AWS::IAM::ManagedPolicy",
            "DependsOn": "Data",
            "Properties": {
                "PolicyDocument": {
                    "Version": "2012-10-17",
                    "Statement": [
                        {
                            "Effect": "Allow",
                            "Action": "s3:GetObject",
                            "Resource": [
                                {"Fn::Sub": "${Data.Arn}/*"},
                                {
                                    "Fn::If": [
                                        "MakeExtra",
                                        {"Fn::Sub": "arn:aws:s3:::${Extra}/*"},
                                        {"Ref": "AWS::NoValue"},
                                    ]
                                },
                            ],
                        }
                    ],
                }
            },
        },
        "Queue": {
            "Type": "AWS::SQS::Queue",
            "Properties": {
                "QueueName": {"Fn::GetAtt": ["Data", "DomainName"]},
            },
        },
    },
}


# ------------------------------------------------------------------- fragments
def test_without_a_claim_the_output_is_the_output_without_a_plugin(schema):
    """A plug-in that claims none of the template's types changes nothing."""
    plain = Translator(TEMPLATE, schema).render()
    claimed = Translator(
        TEMPLATE, schema, plugin=make_plugin(claims=("AWS::DynamoDB::Table",))
    ).render()
    assert claimed == plain
    assert 'resource "aws_s3_bucket" "data"' in plain["main.tf"]


def test_a_claimed_resource_is_the_module_block_the_plugin_describes(schema):
    out = render(TEMPLATE, schema, make_plugin())
    assert 'resource "aws_s3_bucket"' not in out
    assert "aws_s3_bucket_versioning" not in out
    data = _block(out, 'module "data"')
    assert 'source = "./approved/s3"' in data
    assert 'name = "data-bucket"' in data
    assert '"Status" = "Enabled"' in data
    # An unclaimed type is still the hand mapping.
    assert 'resource "aws_sqs_queue" "queue"' in out


def test_references_resolve_through_the_module_outputs(schema):
    """GetAtt, a Ref, and both inside an IAM policy document and an Fn::Sub."""
    out = render(TEMPLATE, schema, make_plugin())
    reader = _block(out, 'resource "aws_iam_policy" "reader"')
    assert '"${module.data.bucket_arn}/*"' in reader
    # Extra has a Condition, so its module has count and is read with one().
    assert "one(module.extra[*].name)" in reader
    queue = _block(out, 'resource "aws_sqs_queue" "queue"')
    assert re.search(r"^  name += module\.data\.domain$", queue, re.M), queue


def test_condition_and_dependencies_are_the_translators(schema):
    out = render(TEMPLATE, schema, make_plugin())
    extra = _block(out, 'module "extra"')
    assert "count = local.c_make_extra ? 1 : 0" in extra
    # DependsOn names the module; so does any reference, because a reference to
    # one output would not wait for the rest of the module.
    reader = _block(out, 'resource "aws_iam_policy" "reader"')
    assert re.search(r"depends_on = \[module\.data, module\.extra\]", reader)
    queue = _block(out, 'resource "aws_sqs_queue" "queue"')
    assert "depends_on = [module.data]" in queue


def test_the_plugins_inputs_make_the_module_wait_for_what_they_reference(schema):
    template = {
        "Resources": {
            "Logs": {"Type": "AWS::S3::Bucket"},
            "Data": {
                "Type": "AWS::S3::Bucket",
                "Properties": {
                    "LoggingConfiguration": {"DestinationBucketName": {"Ref": "Logs"}}
                },
            },
        }
    }
    out = render(template, schema, make_plugin())
    data = _block(out, 'module "data"')
    assert '"DestinationBucketName" = module.logs.name' in data
    assert "depends_on = [module.logs]" in data


def test_a_reference_before_the_resource_renders_asks_the_plugin_once(schema):
    """The queue renders after the bucket here, the policy before it in the
    other order; either way the plug-in is called once per resource."""
    calls: list[str] = []

    def counting(resource: ClaimedResource) -> ModuleCall:
        calls.append(resource.logical_id)
        return bucket_call(resource)

    first = {"Resources": {"Queue": TEMPLATE["Resources"]["Queue"]}}
    first["Resources"]["Data"] = TEMPLATE["Resources"]["Data"]
    out = render(first, schema, make_plugin(emit=counting))
    assert calls == ["Data"]
    assert re.search(r"^  name += module\.data\.domain$", out, re.M), out
    # And the queue's dependency is still recorded against the queue.
    assert "depends_on = [module.data]" in _block(
        out, 'resource "aws_sqs_queue" "queue"'
    )
    assert "depends_on" not in _block(out, 'module "data"')


def test_a_lazy_plugin_call_does_not_lend_its_references_to_the_caller(schema):
    """The queue renders first and asks for Data's call; Data's inputs reference
    Logs. The queue must wait for Data only, and Data for Logs."""
    template = {
        "Resources": {
            "Queue": {
                "Type": "AWS::SQS::Queue",
                "Properties": {"QueueName": {"Fn::GetAtt": ["Data", "DomainName"]}},
            },
            "Logs": {"Type": "AWS::S3::Bucket"},
            "Data": {
                "Type": "AWS::S3::Bucket",
                "Properties": {
                    "LoggingConfiguration": {"DestinationBucketName": {"Ref": "Logs"}}
                },
            },
        }
    }
    out = render(template, schema, make_plugin())
    queue = _block(out, 'resource "aws_sqs_queue" "queue"')
    assert re.search(r"^  depends_on += \[module\.data\]$", queue, re.M), queue
    data = _block(out, 'module "data"')
    assert re.search(r"^  depends_on += \[module\.logs\]$", data, re.M), data


def test_an_attribute_the_plugin_maps_no_output_for_fails(schema):
    template = {
        "Resources": {
            "Data": {"Type": "AWS::S3::Bucket"},
            "Q": {
                "Type": "AWS::SQS::Queue",
                "Properties": {"QueueName": {"Fn::GetAtt": ["Data", "WebsiteURL"]}},
            },
        }
    }
    with pytest.raises(TranslationError, match=r"GetAtt Data\.WebsiteURL.*no output"):
        render(template, schema, make_plugin())
    template["Resources"]["Q"]["Properties"]["QueueName"] = {"Ref": "Data"}

    def no_ref(resource):
        return bucket_call(resource, ref=None)

    with pytest.raises(TranslationError, match=r"Ref Data.*names no output"):
        render(template, schema, make_plugin(emit=no_ref))


def test_a_stateful_type_must_name_what_holds_its_data(schema):
    """idp-cli's plan guard matches resource addresses exactly, so a module
    address alone would protect nothing."""

    def no_state(resource):
        return bucket_call(resource, stateful=())

    tr = Translator(
        {"Resources": {"Data": {"Type": "AWS::S3::Bucket"}}},
        schema,
        plugin=make_plugin(emit=no_state),
    )
    tr.render()
    with pytest.raises(TranslationError, match="ModuleCall.stateful"):
        safety.stateful_addresses(tr)


def test_a_retained_resource_must_name_what_a_delete_keeps(schema):
    """A type that is not stateful may still be retained by DeletionPolicy."""

    def no_state(resource):
        return ModuleCall(source="./q", inputs={}, ref="url")

    template = {
        "Resources": {"Q": {"Type": "AWS::SQS::Queue", "DeletionPolicy": "Retain"}}
    }
    with pytest.raises(TranslationError, match="ModuleCall.retained"):
        render(
            template, schema, make_plugin(emit=no_state, claims=("AWS::SQS::Queue",))
        )
    template["Resources"]["Q"]["DeletionPolicy"] = "Delete"
    assert 'module "q"' in render(
        template, schema, make_plugin(emit=no_state, claims=("AWS::SQS::Queue",))
    )


@pytest.mark.parametrize(
    "deletion_policy, refused",
    [("Retain", True), ("RetainExceptOnUpdate", True), ("Delete", False)],
)
def test_an_empty_retained_tuple_is_refused_for_a_retained_resource(
    schema, deletion_policy, refused
):
    """``retained=()`` is not the default: with a non-empty ``stateful`` it used to
    pass the check and record no retained address, so ``idp-cli delete
    --terraform`` emptied and destroyed a bucket CloudFormation keeps."""

    def keep_nothing(resource):
        return bucket_call(resource, retained=())

    template = {
        "Resources": {
            "Data": {"Type": "AWS::S3::Bucket", "DeletionPolicy": deletion_policy}
        }
    }
    tr = Translator(template, schema, plugin=make_plugin(emit=keep_nothing))
    if refused:
        with pytest.raises(TranslationError, match=r"retained to an empty tuple"):
            tr.render()
    else:
        tr.render()
        assert tr.retained_addresses() == []


def test_stateful_and_retained_addresses_are_inside_the_module(schema):
    template = {
        "Resources": {
            "Data": {"Type": "AWS::S3::Bucket", "DeletionPolicy": "Retain"},
            "Plain": {"Type": "AWS::S3::Bucket"},
        }
    }

    def retained(resource):
        return bucket_call(
            resource, retained=("aws_s3_bucket.this", "aws_s3_bucket_policy.this")
        )

    tr = Translator(template, schema, plugin=make_plugin(emit=retained))
    tr.render()
    assert safety.stateful_addresses(tr) == [
        "module.data.aws_s3_bucket.this",
        "module.plain.aws_s3_bucket.this",
    ]
    assert tr.retained_addresses() == [
        "module.data.aws_s3_bucket.this",
        "module.data.aws_s3_bucket_policy.this",
    ]


def test_plugin_module_calls_are_module_calls_to_the_moved_blocks(schema):
    """A resource that gains or loses a Condition moves between ``module.x`` and
    ``module.x[0]``, which Terraform does not infer for a module call; the
    moved-block planner finds those calls through these two sets."""
    tr = Translator(TEMPLATE, schema, plugin=make_plugin())
    tr.render()
    assert {("data",), ("extra",)} <= called_modules(tr)
    assert ("extra",) in counted_modules(tr)
    assert ("data",) not in counted_modules(tr)


def test_a_dropped_property_still_fails_the_completeness_check(schema):
    def drops(resource):
        call = bucket_call(resource)
        return ModuleCall(**{**call.__dict__, "inputs": {"name": '"x"'}})

    tr = Translator(TEMPLATE, schema, plugin=make_plugin(emit=drops))
    tr.render()
    missing, _ = completeness.check(tr)
    assert any(
        m.logical_id == "Data" and m.path == "VersioningConfiguration/Status"
        for m in missing
    ), missing


def test_a_nested_module_gets_the_plugin_and_the_path_back_to_the_root(schema):
    child = {
        "Parameters": {"Prefix": {"Type": "String"}},
        "Resources": {
            "Inner": {
                "Type": "AWS::S3::Bucket",
                "Properties": {"BucketName": {"Ref": "Prefix"}},
            }
        },
        "Outputs": {"Arn": {"Value": {"Fn::GetAtt": ["Inner", "Arn"]}}},
    }
    seen: list[tuple[str, str]] = []

    def record(resource):
        seen.append((resource.stack, resource.root))
        return bucket_call(resource)

    parent = {
        "Resources": {
            "Child": {
                "Type": "AWS::CloudFormation::Stack",
                "Properties": {
                    "TemplateURL": "child.yaml",
                    "Parameters": {"Prefix": "p"},
                },
            }
        }
    }
    tr = Translator(
        parent, schema, plugin=make_plugin(emit=record), nested_loader=lambda _: child
    )
    tr.render()
    files = tr.children["child"].render()
    assert seen == [("Child", "../..")]
    assert 'source = "../../approved/s3"' in files["main.tf"]
    assert "value = module.inner.bucket_arn" in files["outputs.tf"]


@pytest.mark.parametrize(
    ("lid", "cfn_type", "why"),
    [
        ("SettingsParameter", "AWS::SSM::Parameter", "LIFECYCLE_OVERRIDES"),
        ("S3DataSource", "AWS::Bedrock::DataSource", "STABLE_CUSTOM_OUTPUTS"),
        ("Invoke", "AWS::Lambda::EventInvokeConfig", "UPDATED_BY_REPLACEMENT"),
        ("DataMartRollupFunction", "AWS::Lambda::Function", "DIRECTORY_READERS"),
    ],
)
def test_a_claim_a_module_block_cannot_carry_is_refused(schema, lid, cfn_type, why):
    """These declarations are lifecycle blocks on the resource, which a module
    block has no place for; dropping them silently is what this refuses."""
    template = {"Resources": {lid: {"Type": cfn_type, "Properties": {}}}}
    with pytest.raises(TranslationError, match=why):
        Translator(template, schema, plugin=make_plugin(claims=(cfn_type,)))


def test_a_plugin_that_raises_fails_naming_the_resource(schema):
    def refuses(resource):
        raise PluginError("WebsiteConfiguration is not allowed")

    with pytest.raises(
        TranslationError, match=r"Data \(AWS::S3::Bucket\).*not allowed"
    ):
        render(TEMPLATE, schema, make_plugin(emit=refuses))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"inputs": {"count": "1"}}, "may not set 'count'"),
        ({"inputs": {"depends_on": "[]"}}, "may not set 'depends_on'"),
        ({"inputs": {"bad name": '"x"'}}, "not a module argument name"),
        ({"inputs": {"x": ""}}, "must be an HCL expression"),
        ({"source": ""}, "source must be a non-empty string"),
        ({"attributes": {"Arn": "not an output"}}, "not an output name"),
        ({"stateful": ("module.x.aws_s3_bucket.this",)}, "not a resource address"),
        ({"stateful": ("aws_s3_bucket.this[0]",)}, "not a resource address"),
    ],
)
def test_an_unusable_call_is_refused(schema, change, message):
    def broken(resource):
        return bucket_call(resource, **change)

    with pytest.raises(TranslationError, match=re.escape(message)):
        render(TEMPLATE, schema, make_plugin(emit=broken))


def test_emit_must_return_a_module_call(schema):
    with pytest.raises(TranslationError, match="not a ModuleCall"):
        render(TEMPLATE, schema, make_plugin(emit=lambda r: "module {}"))


# --------------------------------------------------------------------- loading
@pytest.mark.parametrize(
    ("claims", "message"),
    [
        ({"Custom::Thing"}, "cannot be claimed"),
        ({"AWS::CloudFormation::CustomResource"}, "cannot be claimed"),
        ({"AWS::CloudFormation::Stack"}, "cannot be claimed"),
        ({"bucket"}, "not a CloudFormation type"),
        ("AWS::S3::Bucket", "must be a set"),
    ],
)
def test_claims_are_checked_when_loading(claims, message):
    module = types.ModuleType("p")
    module.CLAIMS = claims  # type: ignore[attr-defined]
    module.emit = bucket_call  # type: ignore[attr-defined]
    with pytest.raises(PluginError, match=message):
        Plugin(module, "p")


def test_a_plugin_without_emit_is_refused():
    module = types.ModuleType("p")
    module.CLAIMS = {"AWS::S3::Bucket"}  # type: ignore[attr-defined]
    with pytest.raises(PluginError, match="no emit"):
        Plugin(module, "p")


def test_a_plugin_loads_from_a_file_and_from_a_module_name(tmp_path, monkeypatch):
    source = (
        "from idp_tf.plugin import ModuleCall\n"
        "CLAIMS = {'AWS::S3::Bucket'}\n"
        "def emit(resource):\n"
        "    return ModuleCall(source='x', inputs={})\n"
    )
    (tmp_path / "my_plugin.py").write_text(source)
    assert load(str(tmp_path / "my_plugin.py")).claims == {"AWS::S3::Bucket"}
    monkeypatch.syspath_prepend(str(tmp_path))
    sys.modules.pop("my_plugin", None)
    assert load("my_plugin").claims == {"AWS::S3::Bucket"}
    with pytest.raises(PluginError, match="no such file"):
        load(str(tmp_path / "absent.py"))
    with pytest.raises(PluginError, match="failed to load"):
        load("no_such_plugin_module_anywhere")


@pytest.mark.parametrize(
    "path",
    ["main.tf", "/abs/x.tf", "a/../../x.tf", "modules/x/main.tf", "zips/x.zip"],
)
def test_module_files_stay_out_of_the_translators_directories(path):
    plugin = make_plugin(module_files=lambda: {path: b""})
    with pytest.raises(PluginError, match="module_files"):
        plugin.files()


# ------------------------------------------------------------- the CLI and tree
def _translate(out: Path, *extra: str) -> Path:
    args = [str(REPO / "template.yaml"), "--offline", "--out", str(out)]
    args += ["--label-template", str(REPO / "template.yaml"), "--version", "0.0.0"]
    assert main(args + list(extra)) == 0
    return out


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


@pytest.fixture(scope="module")
def plugin_tree(tmp_path_factory) -> Path:
    return _translate(tmp_path_factory.mktemp("plugin") / "m", "--plugin", str(EXAMPLE))


def test_the_standard_tree_is_byte_identical_without_a_claim(tmp_path):
    """The whole tree, manifest and zips included: a plug-in claiming no type the
    template has writes exactly what no plug-in writes."""
    unclaimed = tmp_path / "unclaimed.py"
    unclaimed.write_text(
        "CLAIMS = {'AWS::Example::Unused'}\n"
        "def emit(resource):\n"
        "    raise AssertionError('never called')\n"
    )
    plain = _tree_bytes(_translate(tmp_path / "plain"))
    with_plugin = _tree_bytes(
        _translate(tmp_path / "unclaimed", "--plugin", str(unclaimed))
    )
    assert plain.keys() == with_plugin.keys()
    differ = [k for k in plain if plain[k] != with_plugin[k]]
    assert not differ, differ


def _tf_text(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): p.read_text()
        for p in sorted(root.rglob("*.tf"))
        if not p.relative_to(root).as_posix().startswith("plugin-modules/")
    }


def test_every_template_bucket_is_a_module_call(plugin_tree):
    """The only aws_s3_bucket resources left are the custom-resource bridge's,
    which the translator writes itself rather than translating from the
    template (bridge.tf), and nothing references a template bucket's resource."""
    manifest = json.loads((plugin_tree / "idp-terraform.json").read_text())
    buckets = [e for e in manifest["resources"] if e["cfnType"] == "AWS::S3::Bucket"]
    assert buckets, "the standard template has no buckets?"
    for e in buckets:
        assert e["addresses"] == [e["address"]], e
        assert e["address"].rsplit(".", 2)[-2] == "module", e
    # The bucket and every resource the bucket mapping writes beside it; a
    # bucket policy is AWS::S3::BucketPolicy, a type the example leaves alone.
    bucket_types = {"aws_s3_bucket"} | {t for t, _, _ in S3_SUBRESOURCES.values()}
    raw = []
    for rel, text in _tf_text(plugin_tree).items():
        for tf_type, name in re.findall(
            r'^resource "(aws_s3_bucket[a-z_]*)" "([a-z0-9_]+)"', text, re.M
        ):
            if tf_type not in bucket_types:
                continue
            if not (rel.endswith("bridge.tf") and name == "cfn_bridge"):
                raw.append(f"{rel}: {tf_type}.{name}")
        for label in {e["address"].rsplit(".", 1)[-1] for e in buckets}:
            assert f"aws_s3_bucket.{label}" not in text, (rel, label)
    assert not raw, raw
    assert (plugin_tree / "plugin-modules" / "s3-bucket" / "main.tf").is_file()


def test_the_example_tree_protects_each_bucket_inside_its_module(plugin_tree):
    manifest = json.loads((plugin_tree / "idp-terraform.json").read_text())
    stateful = set(manifest["statefulAddresses"])
    for e in manifest["resources"]:
        if e["cfnType"] == "AWS::S3::Bucket":
            assert f"{e['address']}.aws_s3_bucket.this" in stateful, e


def _cached_terraform() -> tuple[Path, Path] | None:
    """The oldest cached terraform binary and the provider cache, left by
    ``make terraform-check``."""
    cache = Path(
        os.environ.get("TERRAFORM_CHECK_CACHE", "~/.cache/idp-terraform-check")
    ).expanduser()
    found = sorted(
        cache.glob("bin/terraform/*/*/terraform"),
        key=lambda p: tuple(int(n) for n in p.parents[1].name.split(".")),
    )
    plugins = cache / "plugins"
    if not found or not (plugins / "registry.terraform.io").is_dir():
        return None
    return found[0], plugins


def _load_gate():
    import importlib.util

    script = REPO / "scripts" / "terraform_check.py"
    spec = importlib.util.spec_from_file_location("_terraform_check_gate", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _terraform(exe: Path, root: Path, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1"}
    # Nothing here may reach AWS: no credentials for the mock plan to find.
    for k in [k for k in env if k.startswith("AWS_") or k == "TF_CLI_ARGS"]:
        env.pop(k)
    return subprocess.run(  # nosec B603 - fixed argv, no shell
        [str(exe), *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_example_tree_validates_and_plans_offline(plugin_tree, tmp_path):
    """``terraform validate``, then ``terraform test`` running ``command = plan``
    with mock providers (Terraform 1.7+), over the whole standard tree with the
    example plug-in. The mocks answer every data source and computed attribute,
    so no AWS endpoint is reached; what this cannot see is what the real
    provider decides during its own plan step, which a mock skips."""
    cached = _cached_terraform()
    if cached is None:
        _no_terraform(
            "no cached terraform binary and providers; run `make terraform-check`"
        )
    exe, plugins = cached
    root = tmp_path / "m"
    shutil.copytree(plugin_tree, root)
    gate = _load_gate()
    (root / gate.OVERRIDE_FILE).write_text(gate.override_tf(gate.gate_providers([])))
    init = _terraform(
        exe,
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
    validate = _terraform(exe, root, "validate", "-json", "-no-color")
    report = json.loads(validate.stdout)
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert report["valid"] and not errors, errors[:5]
    (root / "tests").mkdir()
    shutil.copy(PLAN_TEST, root / "tests" / "plan.tftest.hcl")
    plan = _terraform(exe, root, "test", "-no-color")
    assert plan.returncode == 0, (plan.stdout[-3000:], plan.stderr[-3000:])
    assert "2 passed, 0 failed" in plan.stdout
