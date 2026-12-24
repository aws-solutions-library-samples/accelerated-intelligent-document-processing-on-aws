"""``forget_old`` renames: a renamed custom resource is forgotten, never moved or
destroyed, and the old handler is never invoked.

A custom resource renamed with ``forget_old: true`` in ``renames.yaml`` gets one
``removed { lifecycle { destroy = false } }`` block per old
``aws_lambda_invocation`` address and no ``moved`` block (``idp_tf/moved.py``).
The unit tests below cover the translator's side: the blocks, where they are
written, the manifest's ``forgottenAddresses`` and their carrying into later
releases, and the check that no bare ``removed`` block leaves the translator.

The binary tests translate a toy template tree with the real translator, build an
appliable configuration from its custom-resource blocks, and apply it with every
pinned Terraform and OpenTofu release against a loopback stand-in for the Lambda
``Invoke`` API, offline. Under Terraform a handler is reached only through the
bridge, which sends a handler a Delete only for an invocation carrying that
handler's logical id (``terraform/bridge/index.py``), so "the old handler is never
invoked" is observed as "no Invoke carried an old logical id". The controls show
the observation is not vacuous: without the blocks, every binary sends the old
Delete and the stand-in sees it. Run by ``make terraform-binary-tests`` (inside
``make terraform-check``) over the cache that target fills; skipped elsewhere,
and a failure there when ``IDP_REQUIRE_TERRAFORM_CACHE=1``.

The last binary tests cover the other source of ``removed`` blocks, the old
awscc address of every adopted resource: with every pinned binary, such a block
requires no ``hashicorp/awscc`` provider, on a minimal fixture and on the whole
main module.

What it does not show: the real bridge and handlers are not run (the step from
the Invoke boundary to "no handler Delete" is read from the bridge's code), and
the full generated module is not applied.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NoReturn
from urllib.parse import unquote

import pytest
import yaml
from idp_tf import cli, moved

REPO = Path(__file__).resolve().parents[3]
REQUIRE_TERRAFORM_CACHE = os.environ.get("IDP_REQUIRE_TERRAFORM_CACHE") == "1"
CACHE = Path(
    os.environ.get("TERRAFORM_CHECK_CACHE", "~/.cache/idp-terraform-check")
).expanduser()
LOCK = json.loads((REPO / "scripts" / "terraform_binaries.lock.json").read_text())


def _no_terraform(reason: str) -> NoReturn:
    if REQUIRE_TERRAFORM_CACHE:
        pytest.fail(f"IDP_REQUIRE_TERRAFORM_CACHE=1, but {reason}")
    pytest.skip(reason)


# -- the toy template tree ---------------------------------------------------------

HANDLER = (
    "import cfnresponse\n"
    "def handler(event, context):\n"
    '    cfnresponse.send(event, context, cfnresponse.SUCCESS, {"Value": "x"}, "id")\n'
)


def _role() -> dict:
    return {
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
    }


def _function() -> dict:
    return {
        "Type": "AWS::Lambda::Function",
        "Properties": {
            "Runtime": "python3.12",
            "Handler": "index.handler",
            "Role": {"Fn::GetAtt": ["ToyRole", "Arn"]},
            "Code": {"ZipFile": HANDLER},
        },
    }


def _custom(value: str, condition: str | None = None) -> dict:
    res: dict = {
        "Type": "Custom::Toy",
        "Properties": {
            "ServiceToken": {"Fn::GetAtt": ["ToyHandler", "Arn"]},
            "Value": value,
        },
    }
    if condition:
        res["Condition"] = condition
    return res


def write_toy(root: Path, suffix: str, stack: str = "CHILDSTACK") -> Path:
    """A root template with an unconditional and a conditional custom resource
    and a conditional nested stack (``stack``) holding a third, each named with
    ``suffix``. A counted resource and a resource inside a counted module are
    the two places Terraform's instance keys differ."""
    (root / "child").mkdir(parents=True)
    template = {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": "forget_old toy",
        "Parameters": {"Flag": {"Type": "String", "Default": "true"}},
        "Conditions": {"WithFlag": {"Fn::Equals": [{"Ref": "Flag"}, "true"]}},
        "Resources": {
            "ToyRole": _role(),
            "ToyHandler": _function(),
            f"ToyResource{suffix}": _custom("root"),
            f"ToyConditional{suffix}": _custom("cond", "WithFlag"),
            stack: {
                "Type": "AWS::CloudFormation::Stack",
                "Condition": "WithFlag",
                "Properties": {
                    "TemplateURL": "./child/.aws-sam/packaged.yaml",
                    "Parameters": {"Flag": {"Ref": "Flag"}},
                },
            },
        },
    }
    child = {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Parameters": {"Flag": {"Type": "String"}},
        "Resources": {
            "ToyRole": _role(),
            "ToyHandler": _function(),
            f"ChildResource{suffix}": _custom("child"),
        },
    }
    (root / "template.yaml").write_text(yaml.safe_dump(template, sort_keys=False))
    (root / "child" / "template.yaml").write_text(
        yaml.safe_dump(child, sort_keys=False)
    )
    return root / "template.yaml"


#: The three renames, as WP6 writes the G2 ones.
FORGET = [
    {"from": "ToyResource", "to": "ToyResourceG2"},
    {"from": "ToyConditional", "to": "ToyConditionalG2"},
    {"from": "CHILDSTACK/ChildResource", "to": "CHILDSTACK/ChildResourceG2"},
]
OLD_IDS = {"ToyResource", "ToyConditional", "ChildResource"}
NEW_IDS = {f"{i}G2" for i in OLD_IDS}
FORGOTTEN = [
    "aws_lambda_invocation.toy_conditional",
    "aws_lambda_invocation.toy_resource",
    "module.childstack.aws_lambda_invocation.child_resource",
]


def _renames(path: Path, forget: bool | None) -> Path:
    entries = []
    if forget is not None:
        for e in FORGET:
            entry = {**e, "since": "0.7.0", "reason": "synthetic"}
            if forget:
                entry["forget_old"] = True
            entries.append(entry)
    path.write_text(yaml.safe_dump({"renames": entries}))
    return path


def _translate(template: Path, out: Path, renames: Path, previous: Path | None):
    argv = [str(template), "--offline", "--out", str(out), "--renames", str(renames)]
    if previous is not None:
        argv += ["--previous-manifest", str(previous / "idp-terraform.json")]
    assert cli.main(argv) == 0, f"translation of {template} failed"
    return out


@pytest.fixture(scope="module")
def toy(tmp_path_factory) -> dict[str, Path]:
    """The toy tree translated as five releases: ``v1``; ``v2``, renamed with
    ``forget_old`` and v1's manifest; ``v3``, the same templates a release later
    with an empty rename table and v2's manifest; ``moved``, v2 with the same
    renames but no ``forget_old``; ``fresh``, v2 with no previous manifest."""
    base = tmp_path_factory.mktemp("forget-toy")
    v1 = write_toy(base / "src-v1", "")
    v2 = write_toy(base / "src-v2", "G2")
    out = base / "out"
    empty = _renames(base / "empty.yaml", None)
    trees = {"v1": _translate(v1, out / "v1", empty, None)}
    trees["v2"] = _translate(
        v2, out / "v2", _renames(base / "forget.yaml", True), trees["v1"]
    )
    trees["v3"] = _translate(v2, out / "v3", empty, trees["v2"])
    trees["moved"] = _translate(
        v2, out / "moved", _renames(base / "moved.yaml", False), trees["v1"]
    )
    trees["fresh"] = _translate(v2, out / "fresh", base / "forget.yaml", None)
    # The nested stack renamed (CHILDSTACK -> CHILDSTACKB, a whole-module move)
    # in the release that forgets, and in the release after it.
    v2r = write_toy(base / "src-v2r", "G2", "CHILDSTACKB")
    stack_rename = {"from": "CHILDSTACK", "to": "CHILDSTACKB", "since": "0.7.0"}
    both = [{**stack_rename, "reason": "synthetic"}]
    for e in FORGET:
        to = e["to"].replace("CHILDSTACK/", "CHILDSTACKB/")
        both.append(
            {**e, "to": to, "since": "0.7.0", "reason": "s", "forget_old": True}
        )
    (base / "both.yaml").write_text(yaml.safe_dump({"renames": both}))
    (base / "stack.yaml").write_text(yaml.safe_dump({"renames": both[:1]}))
    trees["renamed_stack"] = _translate(
        v2r, out / "renamed_stack", base / "both.yaml", trees["v1"]
    )
    # R2 renames every custom resource with an ordinary move (-> ...Mid) and R3
    # forgets the Mid ones (-> ...MidG2): a deployment on v1 that skips R2.
    mid = write_toy(base / "src-mid", "Mid")
    midg2 = write_toy(base / "src-midg2", "MidG2")
    ordinary, forget_mid = [], []
    for e in FORGET:
        old, new = e["from"], e["to"].replace("G2", "Mid")
        ordinary.append({"from": old, "to": new, "since": "0.7.0", "reason": "s"})
        forget_mid.append(
            {
                "from": new,
                "to": new + "G2",
                "since": "0.8.0",
                "reason": "s",
                "forget_old": True,
            }
        )
    (base / "mid.yaml").write_text(yaml.safe_dump({"renames": ordinary}))
    (base / "midg2.yaml").write_text(yaml.safe_dump({"renames": forget_mid}))
    trees["mid"] = _translate(mid, out / "mid", base / "mid.yaml", trees["v1"])
    trees["midg2"] = _translate(midg2, out / "midg2", base / "midg2.yaml", trees["mid"])
    # The ordinary rename inside CHILDSTACK (mid), then, in one release, the stack
    # renamed and the Mid resource forgotten: the recorded move names the old
    # module path at both ends.
    midg2b = write_toy(base / "src-midg2b", "MidG2", "CHILDSTACKB")
    stack_and_forget = [{**stack_rename, "reason": "s"}]
    for e in forget_mid:
        stack_and_forget.append(
            {**e, "to": e["to"].replace("CHILDSTACK/", "CHILDSTACKB/")}
        )
    (base / "midg2b.yaml").write_text(yaml.safe_dump({"renames": stack_and_forget}))
    trees["midg2b"] = _translate(
        midg2b, out / "midg2b", base / "midg2b.yaml", trees["mid"]
    )
    trees["renamed_later"] = _translate(
        v2r, out / "renamed_later", base / "stack.yaml", trees["v2"]
    )
    # The ordinary rename inside CHILDSTACK (mid), then a release that renames
    # only the stack (midb), then the release that forgets the Mid resources
    # (midg2c): the move mid recorded names CHILDSTACK at both ends.
    midb = write_toy(base / "src-midb", "Mid", "CHILDSTACKB")
    trees["midb"] = _translate(midb, out / "midb", base / "stack.yaml", trees["mid"])
    trees["midg2c"] = _translate(
        midg2b, out / "midg2c", base / "midg2b.yaml", trees["midb"]
    )
    return trees


def _manifest(tree: Path) -> dict:
    return json.loads((tree / "idp-terraform.json").read_text())


def _removed(text: str) -> list[str]:
    return re.findall(r"^removed \{\n  from = (\S+)", text, re.M)


# -- the translator ------------------------------------------------------------------


def test_a_forget_old_rename_writes_removed_blocks_where_the_resource_was(toy):
    v2 = toy["v2"]
    assert _removed((v2 / "removed.tf").read_text()) == [
        "aws_lambda_invocation.toy_conditional",
        "aws_lambda_invocation.toy_resource",
    ]
    child = v2 / "modules" / "childstack" / "removed.tf"
    assert _removed(child.read_text()) == ["aws_lambda_invocation.child_resource"]
    assert moved.tree_removed_errors(v2) == []
    assert _manifest(v2)["forgottenAddresses"] == FORGOTTEN


def test_a_forget_old_rename_writes_no_moved_block(toy):
    """Under ``moved`` the ``…G2`` resource inherits the old state and gets an
    Update, so its adopt-or-create Create never runs (measured in spike S5)."""
    for path in toy["v2"].rglob("moved.tf"):
        assert "aws_lambda_invocation" not in path.read_text(), path
    assert not [
        m for m in _manifest(toy["v2"])["moves"] if "lambda_invocation" in m["from"]
    ]
    # The same renames without forget_old move the invocations: the control.
    moved_text = (toy["moved"] / "moved.tf").read_text()
    assert "from = aws_lambda_invocation.toy_resource\n" in moved_text
    assert not list(toy["moved"].rglob("removed.tf"))
    assert _manifest(toy["moved"])["forgottenAddresses"] == []


def test_forgotten_addresses_are_written_again_by_every_later_release(toy):
    """v3 has nothing in its rename table; v2's manifest carries the blocks, so a
    deployment still on v1 that upgrades straight to v3 is covered."""
    v3 = toy["v3"]
    assert _manifest(v3)["forgottenAddresses"] == FORGOTTEN
    assert (v3 / "removed.tf").read_text() == (toy["v2"] / "removed.tf").read_text()
    child = Path("modules", "childstack", "removed.tf")
    assert (v3 / child).read_text() == (toy["v2"] / child).read_text()


def test_the_blocks_need_no_previous_manifest(toy):
    """The blocks are a function of the rename table, so a module published
    without a previous manifest still forgets the old resources."""
    assert _manifest(toy["fresh"])["forgottenAddresses"] == FORGOTTEN


@pytest.mark.parametrize("tree", ["renamed_stack", "renamed_later"])
def test_a_forgotten_resource_under_a_renamed_stack_is_forgotten_where_it_moved(
    toy, tree
):
    """Terraform moves a module before it matches a ``removed`` block, so a
    block at the old module path names nothing and the resource is destroyed.
    The block is written where the module's move puts it, whether the stack is
    renamed in the release that forgets or in a later one."""
    out = toy[tree]
    assert "from = module.childstack\n" in (out / "moved.tf").read_text()
    child = out / "modules" / "childstackb" / "removed.tf"
    assert _removed(child.read_text()) == ["aws_lambda_invocation.child_resource"]
    assert "module.childstack." not in (out / "removed.tf").read_text()
    assert _manifest(out)["forgottenAddresses"] == [
        "aws_lambda_invocation.toy_conditional",
        "aws_lambda_invocation.toy_resource",
        "module.childstackb.aws_lambda_invocation.child_resource",
    ]


def test_an_address_follows_a_chain_of_module_moves():
    moves = [
        ("module.a", "module.b"),
        ("module.b.aws_x.y", "module.b.aws_x.z"),
        ("module.b", "module.c"),
    ]
    assert (
        moved.after_call_moves("module.a.aws_lambda_invocation.old", moves)
        == "module.c.aws_lambda_invocation.old"
    )
    assert moved.after_call_moves("aws_lambda_invocation.old", moves) == (
        "aws_lambda_invocation.old"
    )
    # A cycle ends rather than looping.
    cycle = [("module.a", "module.b"), ("module.b", "module.a")]
    assert moved.after_call_moves("module.a.x.y", cycle) in {
        "module.a.x.y",
        "module.b.x.y",
    }


def test_forget_old_refuses_a_previous_resource_that_was_not_custom():
    previous = {
        "resources": [_entry("", "Old", "AWS::S3::Bucket", "aws_s3_bucket.old")]
    }
    current = [_entry("", "OldG2", "Custom::X", "aws_lambda_invocation.old_g2")]
    result = moved.plan_forgets(previous, current, _forget("Old", "OldG2"))
    assert result.addresses == [] and "AWS::S3::Bucket" in result.errors[0]


def test_every_generated_removed_block_keeps_the_resource():
    text = moved.removed_tf(FORGOTTEN)
    assert len(_removed(text)) == 3
    assert moved.removed_block_errors(text) == []
    assert text.count("destroy = false") == 3


@pytest.mark.parametrize(
    "block",
    [
        "removed {\n  from = aws_lambda_invocation.x\n}\n",
        "removed {\n  from = aws_lambda_invocation.x\n"
        "  lifecycle {\n    destroy = true\n  }\n}\n",
        "removed {\n  from = aws_lambda_invocation.x\n  lifecycle {\n  }\n}\n",
        # A destroy = false elsewhere in the file does not cover this block.
        "removed {\n  from = aws_lambda_invocation.x\n}\n"
        'resource "x" "y" {\n  lifecycle {\n    destroy = false\n  }\n}\n',
    ],
)
def test_a_removed_block_that_would_destroy_is_found(block, tmp_path):
    assert len(moved.removed_block_errors(block, "removed.tf")) == 1
    (tmp_path / "modules" / "m").mkdir(parents=True)
    (tmp_path / "modules" / "m" / "removed.tf").write_text(block)
    errors = moved.tree_removed_errors(tmp_path)
    assert len(errors) == 1 and errors[0].startswith("modules/m/removed.tf:1:")


def test_the_translator_refuses_to_write_a_bare_removed_block(
    tmp_path, monkeypatch, capsys
):
    """The check runs over the written tree inside the translator, so a writer
    that regresses to the bare form fails the translation (and so every gate that
    translates) rather than shipping."""
    template = write_toy(tmp_path / "src", "G2")
    renames = _renames(tmp_path / "forget.yaml", True)
    monkeypatch.setattr(
        moved,
        "removed_tf",
        lambda addresses: "".join(f"removed {{\n  from = {a}\n}}\n" for a in addresses),
    )
    argv = [str(template), "--offline", "--out", str(tmp_path / "out")]
    assert cli.main([*argv, "--renames", str(renames)]) == 1
    assert "a removed block without lifecycle" in capsys.readouterr().err


def _entry(stack, lid, cfn_type, address):
    prefix = f"module.{stack.lower()}." if stack else ""
    return {
        "stack": stack,
        "logicalId": lid,
        "cfnType": cfn_type,
        "address": prefix + address,
        "addresses": [prefix + address],
    }


def _forget(src: str, dst: str) -> dict[str, dict]:
    return {src: {"from": src, "to": dst, "reason": "r", "forget_old": True}}


def test_forget_old_is_for_custom_resources_only():
    current = [_entry("", "BucketG2", "AWS::S3::Bucket", "aws_s3_bucket.bucket_g2")]
    result = moved.plan_forgets({}, current, _forget("Bucket", "BucketG2"))
    assert result.addresses == []
    assert "use an ordinary rename" in result.errors[0]


def test_a_forgotten_address_follows_the_nested_stack_path():
    current = [
        _entry(
            "PATTERNSTACK",
            "TestSetBucketAutoDeleteG2",
            "Custom::X",
            "aws_lambda_invocation.test_set_bucket_auto_delete_g2",
        )
    ]
    renames = _forget(
        "PATTERNSTACK/TestSetBucketAutoDelete", "PATTERNSTACK/TestSetBucketAutoDeleteG2"
    )
    assert moved.plan_forgets({}, current, renames).addresses == [
        "module.patternstack.aws_lambda_invocation.test_set_bucket_auto_delete"
    ]


def test_a_carried_address_the_module_declares_again_is_dropped_with_a_warning():
    current = [_entry("", "Old", "Custom::X", "aws_lambda_invocation.old")]
    previous = {"forgottenAddresses": ["aws_lambda_invocation.old", "a.gone"]}
    result = moved.plan_forgets(previous, current, {})
    assert result.addresses == ["a.gone"]
    assert "declares aws_lambda_invocation.old again" in result.warnings[0]


def test_a_forget_old_entry_is_not_paired_as_a_move():
    previous = {
        "resources": [_entry("", "Old", "Custom::X", "aws_lambda_invocation.old")]
    }
    current = [_entry("", "OldG2", "Custom::X", "aws_lambda_invocation.old_g2")]
    renames = _forget("Old", "OldG2")
    assert moved.plan_moves(previous, current, renames).moves == []
    # Without forget_old it is a move.
    renames["Old"].pop("forget_old")
    assert moved.plan_moves(previous, current, renames).moves == [
        ("aws_lambda_invocation.old", "aws_lambda_invocation.old_g2")
    ]


def test_a_forgotten_address_a_moved_block_names_is_refused():
    errors = moved.forget_conflicts(["a.x"], [("a.x", "a.y"), ("b.p", "b.q")])
    assert len(errors) == 1 and "a.x -> a.y" in errors[0]


def test_blocks_go_in_the_module_that_held_the_resource_while_it_is_called():
    addresses = [
        "aws_lambda_invocation.a",
        "module.k.aws_lambda_invocation.b",
        "module.gone.aws_lambda_invocation.c",
    ]
    assert moved.place_forgets(addresses, {("k",)}) == {
        (): ["aws_lambda_invocation.a", "module.gone.aws_lambda_invocation.c"],
        ("k",): ["aws_lambda_invocation.b"],
    }


def test_the_manifests_forgotten_addresses_are_checked():
    assert moved.manifest_errors({"forgottenAddresses": "a.b"}) == [
        "forgottenAddresses is a str, not a list"
    ]
    errors = moved.manifest_errors({"forgottenAddresses": ["a.b", "a.b[0]", 3]})
    assert len(errors) == 2 and "forgottenAddresses[1]" in errors[0]


def test_forget_old_must_be_true_or_false(tmp_path):
    path = tmp_path / "r.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "renames": [
                    {
                        "from": "A",
                        "to": "B",
                        "reason": "r",
                        "since": "0.7.0",
                        "forget_old": "yes",
                    }
                ]
            }
        )
    )
    with pytest.raises(ValueError, match="not true or false"):
        moved.load_renames(path)


@pytest.mark.parametrize(
    ("since", "match"), [(None, "lacks"), (0.1, "quote it")], ids=["absent", "float"]
)
def test_since_is_required_and_quoted(tmp_path, since, match):
    """The release replay checks an entry only from its ``since`` on, so an entry
    without one would never be checked against a past release; and YAML reads
    ``since: 0.10`` as the number 0.1."""
    entry = {"from": "A", "to": "B", "reason": "r"}
    if since is not None:
        entry["since"] = since
    path = tmp_path / "r.yaml"
    path.write_text(yaml.safe_dump({"renames": [entry]}))
    with pytest.raises(ValueError, match=match):
        moved.load_renames(path)


def test_every_earlier_address_a_recorded_move_chains_to_is_forgotten():
    """R1 has x, R2 renames x to mid (an ordinary move), R3 forgets mid. A
    deployment still on R1 holds x, and the move x -> mid is dropped once mid is
    gone, so x is forgotten as well."""
    previous = {
        "resources": [_entry("", "Mid", "Custom::X", "aws_lambda_invocation.mid")],
        "moves": [
            {"from": "aws_lambda_invocation.x", "to": "aws_lambda_invocation.mid"},
            {"from": "aws_lambda_invocation.w", "to": "aws_lambda_invocation.x"},
            {"from": "module.a", "to": "module.b"},
        ],
    }
    current = [_entry("", "MidG2", "Custom::X", "aws_lambda_invocation.mid_g2")]
    result = moved.plan_forgets(previous, current, _forget("Mid", "MidG2"))
    assert result.addresses == [
        "aws_lambda_invocation.mid",
        "aws_lambda_invocation.w",
        "aws_lambda_invocation.x",
    ]
    # And a later release carries the chain from the forgotten address too.
    later = moved.plan_forgets(
        {
            "forgottenAddresses": ["aws_lambda_invocation.mid"],
            "moves": previous["moves"],
        },
        current,
        {},
    )
    assert later.addresses == result.addresses


# -- on every pinned binary ------------------------------------------------------------


def pinned_binaries() -> list[str]:
    """``TERRAFORM_CHECK_BINARIES`` as ``make terraform-check`` passes it, or
    the four ``Makefile`` pins it is composed from."""
    if os.environ.get("TERRAFORM_CHECK_BINARIES"):
        return os.environ["TERRAFORM_CHECK_BINARIES"].split()
    text = (REPO / "Makefile").read_text()

    def pin(name: str) -> str:
        m = re.search(rf"^{name} := (\S+)$", text, re.M)
        assert m, f"{name} is not declared in the Makefile"
        return m.group(1)

    return [
        f"terraform@{pin('TERRAFORM_FLOOR_VERSION')}",
        f"terraform@{pin('TERRAFORM_LATEST_VERSION')}",
        f"tofu@{pin('OPENTOFU_FLOOR_VERSION')}",
        f"tofu@{pin('OPENTOFU_LATEST_VERSION')}",
    ]


def _gate():
    spec = importlib.util.spec_from_file_location(
        "_tf_gate_for_forget", REPO / "scripts" / "terraform_check.py"
    )
    assert spec and spec.loader
    gate = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = gate
    spec.loader.exec_module(gate)
    return gate


#: Where each tool resolves ``hashicorp/aws`` in the plugin cache.
REGISTRY = {"terraform": "registry.terraform.io", "tofu": "registry.opentofu.org"}


def _binary(spec: str) -> Path:
    """The cached binary, once the cache is known to hold it and the provider.

    Everything a skip could be about is checked here, so a failing ``init``
    later is a finding (an older OpenTofu refuses the ``lifecycle`` sub-block
    there) and never read as an incomplete cache."""
    tool, version = spec.split("@", 1)
    exe = CACHE / "bin" / tool / version / _gate().current_platform() / tool
    if not exe.is_file():
        _no_terraform(f"{spec} is not in {CACHE}; run `make terraform-check`")
    aws = LOCK["providers"]["hashicorp/aws"]
    provider = CACHE / "plugins" / REGISTRY[tool] / "hashicorp" / "aws" / aws
    if not provider.is_dir():
        _no_terraform(f"{provider} is not cached; run `make terraform-check`")
    return exe


class FakeLambda:
    """A loopback stand-in for Lambda's Invoke, AddPermission, GetPolicy and
    RemovePermission and STS GetCallerIdentity. Every Invoke is recorded with
    the payload's ``tf.action`` and ``LogicalResourceId``, which are what the
    bridge reads to decide whether to send a handler a Delete. Anything else is
    recorded as unhandled and answered 404, so an unexpected call is seen."""

    INVOKE = re.compile(r"^/2015-03-31/functions/([^/]+)/invocations$")
    POLICY = re.compile(r"^/2015-03-31/functions/([^/]+)/policy$")
    POLICY_SID = re.compile(r"^/2015-03-31/functions/([^/]+)/policy/([^/?]+)")

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.policies: dict[str, dict[str, dict]] = {}
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code, body=b"", ctype="application/json", extra=None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("x-amzn-RequestId", "0")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def _body(self) -> bytes:
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n) if n else b""

            def do_POST(self):
                fake.post(self, self.path.split("?")[0], self._body())

            def do_GET(self):
                fake.get(self, self.path.split("?")[0])

            def do_DELETE(self):
                fake.delete(self, self.path)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def record(self, entry: dict) -> None:
        with self.lock:
            self.calls.append(entry)

    @staticmethod
    def arn(name: str) -> str:
        name = unquote(name)
        return name if name.startswith("arn:") else f"{ACCOUNT_ARN}:function:{name}"

    def post(self, h, path: str, body: bytes) -> None:
        if m := self.INVOKE.match(path):
            payload = json.loads(body or b"{}")
            tf = payload.get("tf") or {}
            self.record(
                {
                    "api": "Invoke",
                    "action": tf.get("action"),
                    "logicalId": payload.get("LogicalResourceId"),
                }
            )
            result = {"PhysicalResourceId": "p", "Data": {"Value": "x"}}
            h._send(200, json.dumps(result).encode())
            return
        if m := self.POLICY.match(path):
            req = json.loads(body or b"{}")
            stmt = {
                "Sid": req["StatementId"],
                "Effect": "Allow",
                "Principal": {"AWS": req["Principal"]},
                "Action": req["Action"],
                "Resource": self.arn(m.group(1)),
            }
            with self.lock:
                self.policies.setdefault(self.arn(m.group(1)), {})[
                    req["StatementId"]
                ] = stmt
            self.record({"api": "AddPermission"})
            h._send(201, json.dumps({"Statement": json.dumps(stmt)}).encode())
            return
        if b"Action=GetCallerIdentity" in body:
            h._send(200, STS_IDENTITY.encode(), ctype="text/xml")
            return
        self.record({"api": "unhandled", "path": path})
        h._send(404, b'{"message":"unhandled"}')

    def get(self, h, path: str) -> None:
        if m := self.POLICY.match(path):
            with self.lock:
                stmts = list(self.policies.get(self.arn(m.group(1)), {}).values())
            if not stmts:
                h._send(
                    404,
                    b'{"message":"No policy is associated with the given resource."}',
                    extra={"x-amzn-ErrorType": "ResourceNotFoundException"},
                )
                return
            policy = {"Version": "2012-10-17", "Statement": stmts}
            body = {"Policy": json.dumps(policy), "RevisionId": "1"}
            h._send(200, json.dumps(body).encode())
            return
        self.record({"api": "unhandled", "path": path})
        h._send(404, b'{"message":"unhandled"}')

    def delete(self, h, path: str) -> None:
        if m := self.POLICY_SID.match(path):
            with self.lock:
                self.policies.get(self.arn(m.group(1)), {}).pop(
                    unquote(m.group(2)), None
                )
            self.record({"api": "RemovePermission"})
            h._send(204)
            return
        self.record({"api": "unhandled", "path": path})
        h._send(404, b'{"message":"unhandled"}')

    def invocations(self, since: int = 0) -> list[str]:
        with self.lock:
            calls = self.calls[since:]
        return sorted(
            f"{c['action']}:{c['logicalId']}" for c in calls if c["api"] == "Invoke"
        )

    def unhandled(self) -> list[dict]:
        with self.lock:
            return [c for c in self.calls if c["api"] == "unhandled"]

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


ACCOUNT = "123456789012"
ACCOUNT_ARN = f"arn:aws:lambda:us-east-1:{ACCOUNT}"
STS_IDENTITY = (
    '<GetCallerIdentityResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">'
    f"<GetCallerIdentityResult><Arn>arn:aws:iam::{ACCOUNT}:user/t</Arn>"
    f"<UserId>AIDAEXAMPLE</UserId><Account>{ACCOUNT}</Account>"
    "</GetCallerIdentityResult></GetCallerIdentityResponse>"
)

_BLOCK = re.compile(
    r'^resource "(aws_lambda_permission|aws_lambda_invocation)" "[a-z0-9_]+" \{\n'
    r".*?^\}\n",
    re.M | re.S,
)
ROOT_HEAD = """variable "stack_name" {
  type    = string
  default = "toy"
}
variable "flag" {
  type    = string
  default = "true"
}
locals {
  c_with_flag = var.flag == "true"
}
resource "terraform_data" "cfn_bridge_iam" {}

module "childstack" {
  count      = local.c_with_flag ? 1 : 0
  source     = "./modules/childstack"
  stack_name = "${var.stack_name}-CHILDSTACK"
  flag       = var.flag
}
"""
CHILD_HEAD = """variable "stack_name" {
  type = string
}
variable "flag" {
  type = string
}
resource "terraform_data" "cfn_bridge_iam" {}
"""


def _rewrite(text: str, prefix: str) -> str:
    """The translator's blocks with references to what the fixture does not
    create (the bridge and handler functions, the bridge role, the IAM sleep)
    replaced by literals; every other line is the translator's own."""
    text = re.sub(
        r"aws_lambda_function\.([a-z0-9_]+)\.function_name",
        lambda m: f'"{prefix}{m.group(1)}"',
        text,
    )
    text = re.sub(
        r"aws_lambda_function\.([a-z0-9_]+)\.arn",
        lambda m: f'"{ACCOUNT_ARN}:function:{prefix}{m.group(1)}"',
        text,
    )
    text = re.sub(
        r"aws_iam_role\.([a-z0-9_]+)\.arn",
        lambda m: f'"arn:aws:iam::{ACCOUNT}:role/{prefix}{m.group(1)}"',
        text,
    )
    text = re.sub(r"time_sleep\.([a-z0-9_]+)", r"terraform_data.\1", text)
    for leftover in ("aws_lambda_function.", "aws_iam_role.", "time_sleep."):
        assert leftover not in text, f"unrewritten reference {leftover}"
    return text


def _blocks(main_tf: Path, prefix: str) -> str:
    found = [m.group(0) for m in _BLOCK.finditer(main_tf.read_text())]
    assert found, f"no custom-resource blocks in {main_tf}"
    return _rewrite("\n".join(found), prefix)


_CALL_MOVE = re.compile(r"^moved \{\n  from = module\.\S+\n  to +=.*?\n\}\n", re.M)


def fixture(tree: Path, out: Path, with_removed: bool = True) -> Path:
    """An appliable configuration from a translated toy tree: its permission
    and invocation blocks, the ``moved`` blocks of its module calls, and its
    ``removed.tf`` files verbatim."""
    (name,) = [d.name for d in (tree / "modules").iterdir()]
    child = Path("modules", name)
    (out / child).mkdir(parents=True)
    head = ROOT_HEAD.replace('"childstack"', f'"{name}"').replace(
        "./modules/childstack", f"./modules/{name}"
    )
    (out / "main.tf").write_text(head + "\n" + _blocks(tree / "main.tf", ""))
    (out / child / "main.tf").write_text(
        CHILD_HEAD + "\n" + _blocks(tree / child / "main.tf", "child-")
    )
    if (tree / "moved.tf").is_file():
        calls = _CALL_MOVE.findall((tree / "moved.tf").read_text())
        (out / "moved.tf").write_text("\n".join(calls))
    if with_removed:
        for rel in (Path("removed.tf"), child / "removed.tf"):
            if (tree / rel).is_file():
                shutil.copy(tree / rel, out / rel)
    return out


def _provider_tf(port: int) -> str:
    # AWS's documented placeholder credentials; the endpoint is the loopback
    # stand-in, so nothing reaches AWS.
    aws = LOCK["providers"]["hashicorp/aws"]
    return f"""terraform {{
  required_providers {{
    aws = {{
      source  = "hashicorp/aws"
      version = "= {aws}"
    }}
  }}
}}

provider "aws" {{
  region                      = "us-east-1"
  access_key                  = "AKIAIOSFODNN7EXAMPLE"
  secret_key                  = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
  skip_credentials_validation = true
  skip_requesting_account_id  = true
  skip_metadata_api_check     = true
  skip_region_validation      = true
  endpoints {{
    lambda = "http://127.0.0.1:{port}"
    sts    = "http://127.0.0.1:{port}"
  }}
}}
"""


class Workdir:
    """One deployment's root directory and local state, across releases."""

    def __init__(self, exe: Path, root: Path, fake: FakeLambda):
        self.exe, self.root, self.fake = exe, root, fake
        root.mkdir(parents=True)

    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
        env.pop("TF_CLI_ARGS", None)
        env.update(
            TF_IN_AUTOMATION="1",
            CHECKPOINT_DISABLE="1",
            TF_INPUT="0",
            AWS_CONFIG_FILE="/dev/null",
            AWS_SHARED_CREDENTIALS_FILE="/dev/null",
            AWS_EC2_METADATA_DISABLED="true",
        )
        return env

    def run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(  # nosec B603 - fixed argv, no shell
            [str(self.exe), *args],
            cwd=self.root,
            env=self._env(),
            capture_output=True,
            text=True,
            check=False,
        )

    def install(self, config: Path, tfvars: str = "") -> None:
        """Replace the configuration with ``config``, keeping the state."""
        for p in self.root.rglob("*.tf"):
            p.unlink()
        shutil.copytree(config, self.root, dirs_exist_ok=True)
        (self.root / "zz_provider.tf").write_text(_provider_tf(self.fake.port))
        (self.root / "terraform.tfvars").write_text(tfvars)
        init = self.run(
            "init",
            "-backend=false",
            "-input=false",
            "-no-color",
            f"-plugin-dir={CACHE / 'plugins'}",
        )
        assert init.returncode == 0, init.stdout + init.stderr

    def plan(self) -> dict:
        plan = self.run("plan", "-input=false", "-no-color", "-out=t.tfplan")
        assert plan.returncode == 0, plan.stdout + plan.stderr
        show = self.run("show", "-json", "t.tfplan")
        assert show.returncode == 0, show.stderr
        return json.loads(show.stdout)

    def apply(self) -> list[str]:
        """Apply the saved plan; the bridge invocations it made."""
        mark = len(self.fake.calls)
        done = self.run("apply", "-input=false", "-no-color", "t.tfplan")
        assert done.returncode == 0, done.stdout + done.stderr
        return self.fake.invocations(mark)

    def destroy(self) -> list[str]:
        mark = len(self.fake.calls)
        done = self.run("destroy", "-auto-approve", "-input=false", "-no-color")
        assert done.returncode == 0, done.stdout + done.stderr
        return self.fake.invocations(mark)

    def state(self) -> list[str]:
        out = self.run("state", "list").stdout.splitlines()
        return sorted(a for a in out if "aws_lambda_invocation" in a)


def _invocation_actions(plan: dict) -> dict[str, list[str]]:
    return {
        c["address"]: c["change"]["actions"]
        for c in plan.get("resource_changes") or []
        if c["type"] == "aws_lambda_invocation" and c["change"]["actions"] != ["no-op"]
    }


def _old(addresses) -> list[str]:
    """The addresses of an old (not ``…G2``) custom resource."""
    return sorted(a for a in addresses if not re.search(r"_g2(\[\d+\])?$", a))


def _with_old_id(calls: list[str]) -> list[str]:
    return [c for c in calls if c.split(":", 1)[1] in OLD_IDS]


def _guard(plan: dict, *manifests: dict) -> list[str]:
    """What ``idp-cli deploy --terraform`` refuses in ``plan``: its plan guard
    over the installed and the new module's manifests."""
    from idp_sdk._core import terraform_deploy as tfd  # noqa: TID251

    wrapped = {
        "resource_changes": [
            {**c, "address": tfd.MODULE_PREFIX + c["address"]}
            for c in plan.get("resource_changes") or []
        ]
    }
    return tfd.protected_deletions(wrapped, tfd.protected_addresses(*manifests))


OLD_INVOCATIONS = [
    "aws_lambda_invocation.toy_conditional[0]",
    "aws_lambda_invocation.toy_resource",
    "module.childstack[0].aws_lambda_invocation.child_resource",
]
NEW_CREATES = sorted(f"create:{i}" for i in NEW_IDS)


@pytest.fixture
def fake():
    server = FakeLambda()
    yield server
    server.stop()


@pytest.mark.parametrize("binary", pinned_binaries())
def test_an_upgrade_forgets_the_old_custom_resources_without_invoking_them(
    binary, toy, fake, tmp_path
):
    exe = _binary(binary)
    wd = Workdir(exe, tmp_path / "deployment", fake)
    wd.install(fixture(toy["v1"], tmp_path / "fx-v1"))
    wd.plan()
    assert wd.apply() == sorted(f"create:{i}" for i in OLD_IDS)

    wd.install(fixture(toy["v2"], tmp_path / "fx-v2"))
    plan = wd.plan()
    actions = _invocation_actions(plan)
    assert {a: actions[a] for a in OLD_INVOCATIONS} == {
        a: ["forget"] for a in OLD_INVOCATIONS
    }
    assert _guard(plan, _manifest(toy["v1"]), _manifest(toy["v2"])) == []
    calls = wd.apply()
    assert _with_old_id(calls) == []
    assert calls == NEW_CREATES
    assert _old(wd.state()) == []

    wd.plan()
    assert wd.apply() == [], "a second apply of the same release invoked the bridge"
    gone = wd.destroy()
    assert gone == sorted(f"delete:{i}" for i in NEW_IDS)
    assert fake.unhandled() == []


@pytest.mark.parametrize("binary", pinned_binaries())
def test_without_the_blocks_the_old_delete_is_sent_and_the_guard_refuses_it(
    binary, toy, fake, tmp_path
):
    """The control: the same upgrade with the ``removed.tf`` files left out. The
    stand-in sees the old Delete, so the zero above is an observation; and the
    plan guard refuses that plan, whatever the type of the forgotten resources,
    which no stateful list covers."""
    wd = Workdir(_binary(binary), tmp_path / "deployment", fake)
    wd.install(fixture(toy["v1"], tmp_path / "fx-v1"))
    wd.plan()
    wd.apply()
    wd.install(fixture(toy["v2"], tmp_path / "fx-v2", with_removed=False))
    plan = wd.plan()
    refused = _guard(plan, _manifest(toy["v1"]), _manifest(toy["v2"]))
    assert refused == sorted(f"module.idp.{a}" for a in OLD_INVOCATIONS)
    # And without forgottenAddresses (the guard before this change) nothing is.
    v2_without = {**_manifest(toy["v2"]), "forgottenAddresses": []}
    assert _guard(plan, _manifest(toy["v1"]), v2_without) == []
    calls = wd.apply()
    assert sorted(_with_old_id(calls)) == sorted(f"delete:{i}" for i in OLD_IDS)


@pytest.mark.parametrize("binary", pinned_binaries())
def test_a_release_that_skips_the_renaming_one_still_forgets(
    binary, toy, fake, tmp_path
):
    """A deployment on v1 upgraded straight to v3, whose rename table is empty:
    the blocks come from the carried ``forgottenAddresses``."""
    wd = Workdir(_binary(binary), tmp_path / "deployment", fake)
    wd.install(fixture(toy["v1"], tmp_path / "fx-v1"))
    wd.plan()
    wd.apply()
    wd.install(fixture(toy["v3"], tmp_path / "fx-v3"))
    plan = wd.plan()
    assert all(_invocation_actions(plan)[a] == ["forget"] for a in OLD_INVOCATIONS)
    calls = wd.apply()
    assert _with_old_id(calls) == [] and calls == NEW_CREATES


@pytest.mark.parametrize("binary", pinned_binaries())
def test_blocks_naming_nothing_in_state_are_a_no_op(binary, toy, fake, tmp_path):
    """A fresh install of the renaming release, and an upgrade from a v1 whose
    condition was false (no conditional instance, no child module): the blocks
    name addresses absent from state, and nothing fails or is invoked twice."""
    fresh = Workdir(_binary(binary), tmp_path / "fresh", fake)
    fresh.install(fixture(toy["v2"], tmp_path / "fx-v2"))
    fresh.plan()
    assert fresh.apply() == NEW_CREATES

    off = Workdir(_binary(binary), tmp_path / "flag-off", fake)
    off.install(fixture(toy["v1"], tmp_path / "fx-v1"), 'flag = "false"\n')
    off.plan()
    assert off.apply() == ["create:ToyResource"]
    off.install(fixture(toy["v2"], tmp_path / "fx-v2b"), 'flag = "true"\n')
    off.plan()
    calls = off.apply()
    assert _with_old_id(calls) == [] and calls == NEW_CREATES


@pytest.mark.parametrize("binary", pinned_binaries())
@pytest.mark.parametrize("tree", ["renamed_stack", "renamed_later"])
def test_a_resource_under_a_renamed_stack_is_forgotten_not_destroyed(
    binary, tree, toy, fake, tmp_path
):
    """v1 upgraded to a release that renames the nested stack (a whole-module
    ``moved`` block) and forgets the custom resource inside it, in the same
    release or after the renaming one was skipped."""
    wd = Workdir(_binary(binary), tmp_path / "deployment", fake)
    wd.install(fixture(toy["v1"], tmp_path / "fx-v1"))
    wd.plan()
    wd.apply()
    wd.install(fixture(toy[tree], tmp_path / "fx-v2"))
    plan = wd.plan()
    moved_old = "module.childstackb[0].aws_lambda_invocation.child_resource"
    assert _invocation_actions(plan)[moved_old] == ["forget"]
    assert _guard(plan, _manifest(toy["v1"]), _manifest(toy[tree])) == []
    calls = wd.apply()
    assert _with_old_id(calls) == [] and calls == NEW_CREATES


def test_a_move_chain_inside_a_renamed_stack_is_followed_back():
    previous = {
        "moves": [
            {
                "from": "module.a.aws_lambda_invocation.x",
                "to": "module.a.aws_lambda_invocation.mid",
            },
        ]
    }
    current = [
        _entry("B", "MidG2", "Custom::X", "aws_lambda_invocation.mid_g2"),
    ]
    renames = _forget("A/Mid", "B/MidG2")
    moves = [("module.a", "module.b")]
    result = moved.plan_forgets(previous, current, renames, moves)
    assert result.addresses == [
        "module.b.aws_lambda_invocation.mid",
        "module.b.aws_lambda_invocation.x",
    ]


def test_a_skipped_ordinary_rename_is_followed_back_to_the_first_address(toy):
    assert _manifest(toy["midg2"])["forgottenAddresses"] == sorted(
        FORGOTTEN
        + [
            "aws_lambda_invocation.toy_conditional_mid",
            "aws_lambda_invocation.toy_resource_mid",
            "module.childstack.aws_lambda_invocation.child_resource_mid",
        ]
    )


@pytest.mark.parametrize("binary", pinned_binaries())
def test_a_deployment_that_skipped_an_ordinary_rename_still_forgets(
    binary, toy, fake, tmp_path
):
    """v1 upgraded straight to the release that forgets the ``…Mid`` resources,
    skipping the one that moved v1's resources to ``…Mid``: the state holds the
    v1 addresses, which the move chain leads from."""
    wd = Workdir(_binary(binary), tmp_path / "deployment", fake)
    wd.install(fixture(toy["v1"], tmp_path / "fx-v1"))
    wd.plan()
    wd.apply()
    wd.install(fixture(toy["midg2"], tmp_path / "fx-midg2"))
    plan = wd.plan()
    actions = _invocation_actions(plan)
    assert {a: actions[a] for a in OLD_INVOCATIONS} == {
        a: ["forget"] for a in OLD_INVOCATIONS
    }
    assert _guard(plan, _manifest(toy["v1"]), _manifest(toy["midg2"])) == []
    calls = wd.apply()
    assert _with_old_id(calls) == []
    assert calls == sorted(f"create:{i.replace('G2', 'MidG2')}" for i in NEW_IDS)


@pytest.mark.parametrize("binary", pinned_binaries())
def test_a_skipped_rename_inside_a_stack_renamed_with_the_forget_still_forgets(
    binary, toy, fake, tmp_path
):
    """v1 upgraded straight to a release that renames CHILDSTACK and forgets the
    ``…Mid`` resources, skipping the release that renamed v1's resources to
    ``…Mid`` (inside CHILDSTACK for the child one)."""
    wd = Workdir(_binary(binary), tmp_path / "deployment", fake)
    wd.install(fixture(toy["v1"], tmp_path / "fx-v1"))
    wd.plan()
    wd.apply()
    wd.install(fixture(toy["midg2b"], tmp_path / "fx-midg2b"))
    plan = wd.plan()
    moved_old = "module.childstackb[0].aws_lambda_invocation.child_resource"
    assert _invocation_actions(plan)[moved_old] == ["forget"]
    assert _guard(plan, _manifest(toy["v1"]), _manifest(toy["midg2b"])) == []
    calls = wd.apply()
    assert _with_old_id(calls) == []
    assert calls == sorted(f"create:{i.replace('G2', 'MidG2')}" for i in NEW_IDS)


def test_a_rename_inside_a_stack_renamed_by_a_later_release_is_carried(toy):
    """mid renames ChildResource inside CHILDSTACK; midb renames only the stack.
    midb's manifest keeps mid's move, where the stack's move puts it, and the
    release that forgets the Mid resource then forgets v1's address too."""
    moves = {(m["from"], m["to"]) for m in _manifest(toy["midb"])["moves"]}
    assert (
        "module.childstackb.aws_lambda_invocation.child_resource",
        "module.childstackb.aws_lambda_invocation.child_resource_mid",
    ) in moves
    assert ("module.childstack", "module.childstackb") in moves
    forgotten = _manifest(toy["midg2c"])["forgottenAddresses"]
    assert "module.childstackb.aws_lambda_invocation.child_resource" in forgotten
    assert "module.childstackb.aws_lambda_invocation.child_resource_mid" in forgotten


@pytest.mark.parametrize("binary", pinned_binaries())
def test_a_deployment_that_skipped_a_rename_and_a_stack_rename_still_forgets(
    binary, toy, fake, tmp_path
):
    """v1 upgraded straight to the release that forgets the ``…Mid`` resources,
    skipping the release that renamed v1's resources to ``…Mid`` (inside
    CHILDSTACK for the child one) and the release after it that renamed only
    CHILDSTACK. The state holds v1's child address, which only the move the
    first skipped release recorded leads from."""
    wd = Workdir(_binary(binary), tmp_path / "deployment", fake)
    wd.install(fixture(toy["v1"], tmp_path / "fx-v1"))
    wd.plan()
    wd.apply()
    wd.install(fixture(toy["midg2c"], tmp_path / "fx-midg2c"))
    plan = wd.plan()
    moved_old = "module.childstackb[0].aws_lambda_invocation.child_resource"
    assert _invocation_actions(plan)[moved_old] == ["forget"]
    assert _guard(plan, _manifest(toy["v1"]), _manifest(toy["midg2c"])) == []
    calls = wd.apply()
    assert _with_old_id(calls) == []
    assert calls == sorted(f"create:{i.replace('G2', 'MidG2')}" for i in NEW_IDS)


# -- a removed block for an awscc type requires no awscc provider ----------------------

#: A child module holding only what the main module's ``removed.tf`` holds for an
#: adopted awscc resource (``cli.tree_adopted_awscc``), beside a resource that needs
#: no provider download. ``CONTROL`` declares the awscc resource instead.
REMOVED_AWSCC = """\
resource "terraform_data" "kept" {
  input = "x"
}

removed {
  from = awscc_kms_key.key

  lifecycle {
    destroy = false
  }
}
"""
CONTROL = """\
resource "terraform_data" "kept" {
  input = "x"
}

resource "awscc_kms_key" "key" {
}
"""


def _offline(exe: Path, root: Path, *args: str) -> subprocess.CompletedProcess:
    """``exe`` in ``root`` with a CLI configuration whose only provider source is
    an empty filesystem mirror, so any provider requirement fails ``init``
    rather than being downloaded."""
    mirror = root.parent / "empty-mirror"
    mirror.mkdir(exist_ok=True)
    rc = root.parent / "offline.tfrc"
    rc.write_text(
        "provider_installation {\n"
        f'  filesystem_mirror {{\n    path    = "{mirror}"\n'
        '    include = ["*/*/*"]\n  }\n}\n'
    )
    env = {
        **os.environ,
        "TF_CLI_CONFIG_FILE": str(rc),
        "TF_IN_AUTOMATION": "1",
        "CHECKPOINT_DISABLE": "1",
    }
    env.pop("TF_CLI_ARGS", None)
    env.pop("TF_PLUGIN_CACHE_DIR", None)
    return subprocess.run(  # nosec B603 - a pinned, checksum-verified binary
        [str(exe), *args, "-no-color"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def _child_root(root: Path, child: str) -> Path:
    (root / "modules" / "child").mkdir(parents=True)
    (root / "main.tf").write_text('module "child" {\n  source = "./modules/child"\n}\n')
    (root / "modules" / "child" / "main.tf").write_text(child)
    return root


@pytest.mark.parametrize("binary", pinned_binaries())
def test_a_removed_block_for_an_awscc_type_requires_no_awscc_provider(binary, tmp_path):
    """The main module forgets the awscc address of every resource it adopts, and
    a fresh deployment must still need no ``hashicorp/awscc``: a ``removed`` block
    names a resource type, not a provider requirement. Measured on every pinned
    binary with no provider source but an empty mirror: ``init`` succeeds,
    ``providers`` lists only the built-in one, and an empty state plans. The
    control declares the awscc resource and fails ``init`` on the same setup,
    so the mirror really does refuse a provider."""
    exe = _binary(binary)
    root = _child_root(tmp_path / "removed" / "root", REMOVED_AWSCC)
    init = _offline(exe, root, "init", "-input=false", "-backend=false")
    assert init.returncode == 0, init.stdout + init.stderr
    providers = _offline(exe, root, "providers")
    assert providers.returncode == 0, providers.stdout + providers.stderr
    assert "awscc" not in providers.stdout, providers.stdout
    assert "provider[terraform.io/builtin/terraform]" in providers.stdout
    plan = _offline(exe, root, "plan", "-input=false")
    assert plan.returncode == 0, plan.stdout + plan.stderr

    control = _child_root(tmp_path / "control" / "root", CONTROL)
    refused = _offline(exe, control, "init", "-input=false", "-backend=false")
    assert refused.returncode != 0
    assert "awscc" in refused.stdout + refused.stderr


@pytest.fixture(scope="module")
def main_module(tmp_path_factory) -> Path:
    """The main template translated as ``publish`` does, offline."""
    out = tmp_path_factory.mktemp("main-module") / "m"
    assert cli.main([str(REPO / "template.yaml"), "--offline", "--out", str(out)]) == 0
    return out


@pytest.mark.parametrize("binary", pinned_binaries())
def test_the_main_module_requires_no_awscc_provider(binary, main_module, tmp_path):
    """The whole main module, with every ``removed`` block it writes for an
    adopted awscc resource, requires no ``hashicorp/awscc``: ``get`` installs its
    nested modules (no provider download), and ``providers`` reads every
    requirement of the tree from the configuration alone."""
    removed = [
        a
        for p in main_module.rglob("removed.tf")
        for a in _removed(p.read_text())
        if a.startswith("awscc_")
    ]
    assert removed, "the module forgets no awscc address, so this shows nothing"
    exe = _binary(binary)
    root = tmp_path / "m"
    shutil.copytree(main_module, root)
    got = _offline(exe, root, "get")
    assert got.returncode == 0, got.stdout + got.stderr
    providers = _offline(exe, root, "providers")
    assert providers.returncode == 0, providers.stdout + providers.stderr
    assert "hashicorp/aws]" in providers.stdout, providers.stdout
    assert "awscc" not in providers.stdout, providers.stdout
