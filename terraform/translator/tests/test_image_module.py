# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The generated module deploys the release's functions as images, as the templates do.

From this release every function in the main template tree is a container image
pulled by digest from the stack's image repository, which the image bootstrap fills
before anything uses it, and the deploy-time CodeBuild projects and Lambda layers are
gone. These tests read the module the translator generates offline from the source
templates and check that each of those properties survives the translation, for every
template variant:

* no ``aws_codebuild_*`` and no ``aws_lambda_layer_version`` resource;
* every ``aws_lambda_function`` is an ``arm64`` image whose ``image_uri`` is the image
  repository's URI and a ``<IMAGE_DIGEST:...>`` token, except two zip functions: the
  bridge, which is the translator's own, and the image bootstrap, whose inline code
  is packaged by the translator's ``ZipFile`` handling;
* each module's set of image keys is the set its source template names;
* every image function waits for the bootstrap, directly in the root and through its
  module's ``depends_on`` in a nested stack;
* a function the template attaches to the VPC is attached in the module;
* an image function's generated name differs from the one its zip form had;
* the web UI deployer receives the template's runtime configuration;
* the label stack declares no CloudFormation export, so the bootstrap's refusal while
  a changing export is imported has nothing to look for under Terraform.
"""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path
from typing import Any

import pytest
from idp_tf.cli import TEMPLATE_VARIANTS, local_loader, main
from idp_tf.expand import expand, load_template, offline_placeholders

REPO = Path(__file__).resolve().parents[3]

#: The functions a module may hold that are not images, by resource label.
ZIP_FUNCTIONS = {
    # The custom-resource bridge is the translator's own function (bridge.tf).
    "cfn_bridge",
    # The image bootstrap cannot be an image from the repository it fills.
    "image_bootstrap_function",
}

DIGEST_TOKEN = re.compile(r"<IMAGE_DIGEST:([a-z0-9][a-z0-9-]*)>")
FUNCTION_TYPES = ("AWS::Lambda::Function", "AWS::Serverless::Function")
VARIANTS = sorted({v for _t, v in TEMPLATE_VARIANTS}, key=lambda v: v or "")


def _translate(out: Path, variant: str | None = None) -> Path:
    args = [str(REPO / "template.yaml"), "--offline", "--out", str(out)]
    args += ["--label-template", str(REPO / "template.yaml"), "--version", "0.0.0"]
    if variant:
        args += ["--variant", variant]
    assert main(args) == 0
    return out


@pytest.fixture(scope="module")
def trees(tmp_path_factory):
    cache: dict[str | None, Path] = {}

    def get(variant: str | None) -> Path:
        if variant not in cache:
            out = tmp_path_factory.mktemp(f"img-{variant or 'standard'}") / "m"
            cache[variant] = _translate(out, variant)
        return cache[variant]

    return get


def _modules(root: Path) -> list[Path]:
    return [root, *sorted(p for p in (root / "modules").glob("*") if p.is_dir())]


def _blocks(module: Path, kind: str, rtype: str) -> dict[str, str]:
    """``label -> body`` of every top-level ``<kind> "<rtype>" "<label>"`` block.

    The translator lays its output out with every top-level block closed by a
    ``}`` in column 0 (``hclfmt.py``; ``make terraform-check`` runs ``fmt -check``).
    """
    text = "\n".join(p.read_text() for p in sorted(module.glob("*.tf")))
    if kind == "module":
        opener = re.compile(r'^module "([a-z0-9_]+)" \{$', re.M)
    else:
        opener = re.compile(rf'^{kind} "{re.escape(rtype)}" "([a-z0-9_]+)" \{{$', re.M)
    out = {}
    for match in opener.finditer(text):
        end = text.index("\n}", match.end())
        out[match.group(1)] = text[match.end() : end]
    return out


def _report(module: Path) -> dict[str, Any]:
    return json.loads((module / "translation-report.json").read_text())["resources"]


def _label(address: str) -> str:
    return address.split(".")[-1]


def _sources(tree: Path) -> dict[Path, dict[str, Any]]:
    """Each module directory of the standard tree -> its expanded source template."""
    root = expand(offline_placeholders(load_template(REPO / "template.yaml")))
    load = local_loader(REPO)
    out = {tree: root}
    report = _report(tree)
    for lid, res in root["Resources"].items():
        if res.get("Type") != "AWS::CloudFormation::Stack":
            continue
        address = report[lid]["address"]
        assert address.startswith("module."), (lid, address)
        out[tree / "modules" / _label(address)] = load(res["Properties"]["TemplateURL"])
    return out


# ------------------------------------------------------------------ every variant


@pytest.mark.parametrize("variant", VARIANTS)
def test_no_codebuild_and_no_layer_in_any_module(variant, trees):
    tree = trees(variant)
    found = []
    for module in _modules(tree):
        text = "\n".join(p.read_text() for p in module.glob("*.tf"))
        found += [
            f"{module.name}: {m}"
            for m in re.findall(
                r'^resource "(aws_codebuild_[a-z_]+|aws_lambda_layer_version)"',
                text,
                re.M,
            )
        ]
    assert not found


@pytest.mark.parametrize("variant", VARIANTS)
def test_every_function_is_an_arm64_image_by_digest_or_a_registered_zip(variant, trees):
    tree = trees(variant)
    problems, images, zips = [], 0, set()
    for module in _modules(tree):
        for label, body in _blocks(module, "resource", "aws_lambda_function").items():
            where = f"{module.name}/{label}"
            if label in ZIP_FUNCTIONS:
                zips.add(label)
                if "package_type" in body or "image_uri" in body:
                    problems.append(f"{where} is registered as a zip but is an image")
                continue
            images += 1
            if not re.search(r'^\s*package_type\s*=\s*"Image"$', body, re.M):
                problems.append(f"{where} is not package_type Image")
            if not re.search(r'^\s*architectures\s*=\s*\["arm64"\]$', body, re.M):
                problems.append(f"{where} is not arm64")
            uri = re.search(r"^\s*image_uri\s*=\s*(.+)$", body, re.M)
            if not uri or not re.search(
                r"image_repository_uri|aws_ecr_repository\.image_repository|"
                r"external_image_repository_uri",
                uri.group(1),
            ):
                problems.append(f"{where} does not pull from the image repository")
            elif not re.search(r'@<IMAGE_DIGEST:[a-z0-9-]+>"$', uri.group(1)):
                problems.append(
                    f"{where} is not pinned by a digest token: {uri.group(1)}"
                )
            for attr in ("filename", "s3_bucket", "layers", "runtime", "handler"):
                if re.search(rf"^\s*{attr}\s*=", body, re.M):
                    problems.append(f"{where} still sets {attr}")
    assert not problems
    assert images, images
    assert zips == ZIP_FUNCTIONS


GENERATED = re.compile(r'md5\("\$\{var\.stack_name\}-([A-Za-z0-9]+)(-image)?"\)')


@pytest.mark.parametrize("variant", VARIANTS)
def test_an_image_functions_generated_name_differs_from_its_zip_form(variant, trees):
    """``package_type`` forces a new function, so an upgrade that turns a zip
    function into an image creates one under the generated name. Were it the zip
    function's name, the create would collide with the function it replaces, or,
    destroyed first, take that function's permissions with it unseen. So an image
    function's generated name hashes ``-image`` in, and a zip one's does not."""
    tree = trees(variant)
    images = zips = 0
    for module in _modules(tree):
        for label, body in _blocks(module, "resource", "aws_lambda_function").items():
            name = re.search(r"^\s*function_name\s*=\s*(.+)$", body, re.M)
            assert name, f"{module.name}/{label}"
            generated = GENERATED.search(name.group(1))
            if not generated:
                continue  # the template names it
            if label in ZIP_FUNCTIONS:
                assert not generated.group(2), f"{module.name}/{label}"
                zips += 1
            else:
                assert generated.group(2) == "-image", f"{module.name}/{label}"
                images += 1
    assert images and zips, (images, zips)


# ------------------------------------------------------------------ standard tree


@pytest.fixture(scope="module")
def standard(trees):
    tree = trees(None)
    return tree, _sources(tree)


def test_each_module_names_the_images_its_template_names(standard):
    tree, sources = standard
    for module, template in sources.items():
        wanted = set()
        for res in template["Resources"].values():
            if res.get("Type") in FUNCTION_TYPES:
                wanted |= set(DIGEST_TOKEN.findall(json.dumps(res["Properties"])))
        got = set()
        for body in _blocks(module, "resource", "aws_lambda_function").values():
            got |= set(DIGEST_TOKEN.findall(body))
        assert wanted, module.name
        assert got == wanted, module.name


def test_every_image_function_waits_for_the_bootstrap(standard):
    tree, _sources_ = standard
    late = []
    for label, body in _blocks(tree, "resource", "aws_lambda_function").items():
        if label in ZIP_FUNCTIONS:
            continue
        deps = re.search(r"^\s*depends_on\s*=\s*\[(.*?)\]", body, re.M | re.S)
        if not deps or "aws_lambda_invocation.image_bootstrap," not in deps.group(1):
            late.append(label)
    calls = _blocks(tree, "module", "")
    for module in _modules(tree)[1:]:
        if not _blocks(module, "resource", "aws_lambda_function"):
            continue
        deps = re.search(
            r"^\s*depends_on\s*=\s*\[(.*?)\]", calls[module.name], re.M | re.S
        )
        if not deps or "aws_lambda_invocation.image_bootstrap," not in deps.group(1):
            late.append(f"module.{module.name}")
    assert not late


#: A function's ``vpc_config`` blocks, each whole (guard, subnets and security
#: groups), as the translator lays them out at two spaces in: one ``dynamic`` per
#: ``Fn::If`` branch, or one plain block for an unconditional ``VpcConfig``.
VPC_BLOCK = re.compile(
    r'^  (?:dynamic "vpc_config"|vpc_config) \{\n.*?^  \}$', re.M | re.S
)
VPC_GUARD = re.compile(r"for_each = \((.*)\) \? \[1\] : \[\]")


def test_every_function_the_template_puts_in_the_vpc_is_in_it(standard):
    """Every function of every module, including the ones the translator adds
    (the custom-resource bridge, #2737), which no template resource names: a
    generated function carries exactly the ``vpc_config`` blocks one of the
    module's own functions carries (same guards, subnets and security groups)
    wherever they are in the VPC, and its role's VPC access grant is counted on
    the same guards."""
    tree, sources = standard
    attached = 0
    generated_attached = []
    for module, template in sources.items():
        report = _report(module)
        blocks = _blocks(module, "resource", "aws_lambda_function")
        grants = _blocks(module, "resource", "aws_iam_role_policy_attachment")
        own: set[str] = set()
        shapes: set[tuple[str, ...]] = set()
        for lid, res in template["Resources"].items():
            if res.get("Type") not in FUNCTION_TYPES:
                continue
            label = _label(report[lid]["address"])
            own.add(label)
            body = blocks[label]
            in_vpc = "VpcConfig" in res["Properties"]
            assert ("vpc_config" in body) == in_vpc, f"{module.name}/{lid}"
            attached += in_vpc
            if in_vpc:
                shapes.add(tuple(VPC_BLOCK.findall(body)))
        for label in sorted(set(blocks) - own):
            body = blocks[label]
            where = f"{module.name}/{label} (generated)"
            assert ("vpc_config" in body) == bool(shapes), where
            if not shapes:
                assert f"{label}_vpc" not in grants, where
                continue
            shape = tuple(VPC_BLOCK.findall(body))
            assert shape and shape in shapes, (where, shape)
            grant = grants.get(f"{label}_vpc", "")
            assert "AWSLambdaVPCAccessExecutionRole" in grant, where
            each = re.search(r"^\s*for_each\s+= (.*)$", grant, re.M)
            assert each, (where, grant)
            if shape[0].startswith("  vpc_config {"):
                # Unconditional: always in the VPC, so the grant is too.
                assert len(shape) == 1 and "?" not in each.group(1), (where, grant)
            else:
                guard = [VPC_GUARD.search(b) for b in shape]
                assert all(guard), (where, shape)
                want = " || ".join(f"({g.group(1)})" for g in guard if g)
                if len(guard) == 1:
                    want = want[1:-1]
                assert each.group(1).startswith(f"({want}) ? tomap("), (where, grant)
                assert each.group(1).endswith(" : tomap({})"), (where, grant)
            generated_attached.append(where)
    # Non-vacuity: the image bootstrap, the UI deployer and most pipeline
    # functions are attached when DeployInVPC is true, and so is the bridge of
    # every module that has one (root, pattern, knowledge base).
    assert attached, attached
    assert len(generated_attached) == len(list(tree.rglob("bridge.tf"))) > 1, (
        generated_attached
    )
    bootstrap = _blocks(tree, "resource", "aws_lambda_function")[
        "image_bootstrap_function"
    ]
    assert 'dynamic "vpc_config"' in bootstrap
    assert "local.c_deploy_in_vpc" in bootstrap


def test_the_bootstrap_zip_holds_the_templates_inline_code(standard):
    """The translator packages the bootstrap's inline ``ZipFile`` verbatim as
    ``index.py``. Offline the template holds the publisher's placeholder for the
    code (``image_bootstrap_inline`` substitutes the handler at publish), so this
    shows the packaging, not that a published module carries the handler."""
    tree, sources = standard
    inline = sources[tree]["Resources"]["ImageBootstrapFunction"]["Properties"]["Code"][
        "ZipFile"
    ]
    body = _blocks(tree, "resource", "aws_lambda_function")["image_bootstrap_function"]
    path = re.search(r'filename\s*=\s*"\$\{path\.module\}/(zips/[^"]+)"', body)
    assert path, body
    with zipfile.ZipFile(tree / path.group(1)) as archive:
        assert archive.read("index.py").decode() == inline
    assert re.search(r'^\s*handler\s*=\s*"index\.handler"$', body, re.M)


def test_the_web_ui_deployer_receives_the_runtime_configuration(standard):
    tree, sources = standard
    wanted = set(
        sources[tree]["Resources"]["WebUIDeployment"]["Properties"]["RuntimeConfig"]
    )
    body = _blocks(tree, "resource", "aws_lambda_invocation")["web_ui_deployment"]
    config = re.search(r'"RuntimeConfig" = \{(.*?)\n      \}', body, re.S)
    assert config, body
    got = set(re.findall(r'^\s*"([A-Za-z]+)"\s*=', config.group(1), re.M))
    assert got == wanted
    assert '"ResourceType"      = "Custom::IdpWebUIDeployment"' in body


def test_the_tracking_table_index_check_is_a_no_op_under_terraform(
    standard, monkeypatch
):
    """Under CloudFormation the preflight refuses an update that would add more than
    one TrackingTable index, because DynamoDB adds one per update. The Terraform
    provider adds them one at a time, so the check has no job there: the module
    passes the properties through the bridge, whose ``StackId`` names no stack, and
    the handler then reads no table and calls nothing, even for a table that lacks
    every index."""
    import importlib
    import sys

    tree, sources = standard
    body = _blocks(tree, "resource", "aws_lambda_invocation")[
        "image_bootstrap_preflight"
    ]
    assert "function_name   = aws_lambda_function.cfn_bridge.function_name" in body
    props = sources[tree]["Resources"]["ImageBootstrapPreflight"]["Properties"]
    indexes = json.dumps(props["TrackingTableIndexes"], separators=(", ", ":"))
    assert f'"TrackingTableIndexes"       = {indexes}' in body, body
    assert '"TrackingTableLogicalId"     = "TrackingTable"' in body, body
    bridge = (REPO / "terraform" / "bridge" / "index.py").read_text()
    assert 'f"{stack}/terraform"' in bridge, (
        "the bridge's StackId is not where this looks"
    )

    # The inline handler itself, which is what runs under the bridge.
    sys.path.insert(0, str(REPO / "lib" / "idp_sdk"))
    h = importlib.import_module("idp_sdk._core.image_bootstrap_handler")

    calls: list[str] = []

    class Refuses:
        def __getattr__(self, name):
            def call(**_kw):
                calls.append(name)
                raise AssertionError(f"{name} called under Terraform")

            return call

    monkeypatch.setattr(h, "client", lambda service, region: Refuses())
    stack = "arn:aws:cloudformation:us-west-2:123456789012:stack/IDP1/terraform"
    assert stack.endswith(h.TERRAFORM_STACK_ID_SUFFIX)
    wired = {
        "Mode": "preflight",
        "StackName": "IDP1",
        "StackNameMaxLength": "25",
        "TrackingTableLogicalId": props["TrackingTableLogicalId"],
        "TrackingTableIndexes": props["TrackingTableIndexes"],
    }
    for request in ("Create", "Update"):
        event = {
            "RequestType": request,
            "StackId": stack,
            "LogicalResourceId": "ImageBootstrapPreflight",
            "ResourceProperties": wired,
            "OldResourceProperties": wired,
            "PhysicalResourceId": "p",
        }
        result = h.handle(event, None)
        assert result is not None and result.status == "SUCCESS", result
    assert calls == []


def test_the_label_stack_declares_no_export(standard):
    """The bootstrap's preflight refuses an update while another stack imports an
    export this release changes. A Terraform deployment's only CloudFormation stack
    is its label, whose outputs carry no ``Export``, so nothing can import from it.
    """
    tree, _sources_ = standard
    label = _blocks(tree, "resource", "aws_cloudformation_stack")
    assert set(label) == {"tf_label"}
    text = "\n".join(p.read_text() for p in tree.glob("*.tf"))
    outputs = re.search(r"cfn_label_outputs = merge\((.*?)\n  \)", text, re.S)
    assert outputs, "the label stack's outputs are not where this test looks"
    assert "Export" not in outputs.group(1)
    for module in _modules(tree)[1:]:
        assert not _blocks(module, "resource", "aws_cloudformation_stack"), module.name
