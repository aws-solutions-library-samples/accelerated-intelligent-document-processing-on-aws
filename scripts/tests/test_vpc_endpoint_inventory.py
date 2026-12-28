# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""``scripts/vpc_endpoint_inventory.yaml`` against the code and the endpoint tools.

The inventory is the one maintained list of the services the function code calls and
how each is reached from a VPC with no egress route. This module holds it to three
things:

1. **The code.** A static scan of function code fails on any AWS service name the
   inventory does not list, and on any name the inventory lists that the code no longer
   calls. For the "needs egress" entries it also requires every direct caller to be
   named, because that list is what decides which functions get an egress path.
2. **The endpoint tools.** ``scripts/vpc-endpoints.yaml`` and
   ``scripts/create_vpc_endpoints.sh`` must offer exactly the inventory's endpoints,
   with the inventory's defaults, and their defaults must be the sets this module
   names (``TEMPLATE_DEFAULT_ENDPOINTS``, ``CREATE_SCRIPT_DEFAULT_ENDPOINTS``), so a
   default can change only on purpose. The two deploy helpers are held to it by
   ``test_vpc_endpoint_parameter_coverage.py``.
3. **The docs.** The generated tables in both VPC pages must match.

The scan, and what it does not see
----------------------------------

Scope is the deployed function code: ``src/lambda``, ``nested/*/src``,
``patterns/*/src``, ``lib/idp_common_pkg/idp_common``, the image bootstrap's two modules in
``lib/idp_sdk/idp_sdk/_core`` and
``feature-platform/main-stack-extensions``, tracked ``.py`` files, plus the Python
functions written inline in any template ``scripts/discover_templates.sh cfn`` finds
(``InlineCode`` or ``Code.ZipFile``, named ``<template>#<LogicalId>``), with test code
(a ``tests``/``test`` directory, ``test_*.py``, ``*_test.py``, ``conftest.py``) outside
it, because tests are not deployed. It records:

* ``<anything>.client("x")``, ``.resource("x")`` and ``.create_client("x")``, the
  service given positionally or as ``service_name=``, when ``"x"`` is a botocore
  service name (or the receiver is ``boto3`` itself, so a misspelt name still shows);
* calls to a **same-file wrapper**, a function that passes one of its own parameters to
  such a factory, with a literal in that position (``_client("cognito-idp", api)``);
* a factory call on a ``boto3``/``botocore``/session receiver whose service is not a
  literal and not a wrapper's own parameter, which fails as an unreviewed dynamic name.

Known blind spots, each of which needs review when it is added rather than trust in a
green run here:

* A wrapper defined in one file and called from another, and a factory passed around
  as a value (``factory("cloudformation", region)`` in
  ``idp_common/utils/terraform_stack.py``).
* A dynamic service name on a receiver that does not mention boto3, botocore or a
  session.
* A literal on a receiver other than ``boto3`` that the installed botocore does not
  know as a service: it is dropped as a non-AWS ``.client(...)`` method, so the result
  depends on the botocore version the suite runs with (the one ``uv.lock`` pins).
* Two wrappers with the same name in one file: the last one read decides which
  argument position is taken as the service.
* SDKs that create their clients inside a third-party package: the ``bedrock_agentcore``
  SDK, Strands models, the ``mlflow`` client, and plain HTTP calls (``urllib``,
  ``requests``) to non-AWS hosts. The inventory lists the ones known today by hand.
* Indirect callers. An ``idp_common`` module that calls a service is named, not every
  function that imports it; the needs-egress entries list the indirect callers found
  by searching imports and IAM grants, which this module does not enforce.
* Code outside the scope above: other feature-platform extensions, container images
  built from other trees, CloudFormation custom resources implemented by AWS, and the
  services Lambda, CodeBuild and Step Functions reach on a function's behalf.
"""

from __future__ import annotations

import ast
import os
import re
import stat
import subprocess
import sys
import textwrap
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import botocore.session
import pytest
import yaml

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "scripts"))
import vpc_endpoint_inventory as inventory  # noqa: E402

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

_TEMPLATE = _REPO / "scripts" / "vpc-endpoints.yaml"
_CREATE_SCRIPT = _REPO / "scripts" / "create_vpc_endpoints.sh"

#: The deployed function code the scan reads. A git pathspec's ``*`` crosses ``/``.
SCAN_PATHSPECS = (
    "src/lambda/*.py",
    "nested/*/src/*.py",
    "patterns/*/src/*.py",
    "lib/idp_common_pkg/idp_common/*.py",
    "feature-platform/main-stack-extensions/*.py",
    # The image bootstrap, which every image-owning stack deploys as
    # ImageBootstrapFunction from these two modules.
    "lib/idp_sdk/idp_sdk/_core/image_bootstrap_handler.py",
    "lib/idp_sdk/idp_sdk/_core/oci_ecr.py",
)

#: The ``ZipFile`` of every ImageBootstrapFunction, which the publish replaces with the
#: bootstrap's code.
IMAGE_BOOTSTRAP_CODE_TOKEN = "<IMAGE_BOOTSTRAP_CODE_TOKEN>"

_FACTORIES = {"client", "resource", "create_client"}
_DYNAMIC_RECEIVER = re.compile(r"boto3|botocore|session", re.IGNORECASE)

#: What each tool creates with default settings: the endpoints it created before
#: the inventory existed, with ecr.api and cloudformation added for the image
#: bootstrap and codebuild and ecr.dkr removed, since no deployed stack builds an
#: image. A change to either default set has to be made here on purpose.
TEMPLATE_DEFAULT_ENDPOINTS = frozenset(
    {
        "execute-api", "sqs", "states", "kms", "logs", "bedrock-runtime", "ssm",
        "ssmmessages", "ec2messages", "secretsmanager", "lambda", "events", "athena",
        "textract", "sts", "monitoring", "ecr.api", "cloudformation",
    }
)  # fmt: skip
CREATE_SCRIPT_DEFAULT_ENDPOINTS = (
    # Gateway, then Interface, in the order the script creates them.
    "s3", "dynamodb",
    "sqs", "states", "lambda", "logs", "monitoring", "kms", "ssm", "sts",
    "bedrock-runtime", "textract", "events", "ecr.api", "cloudformation", "glue",
)  # fmt: skip


# ── The scan ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Call:
    path: str
    line: int
    service: str


@dataclass(frozen=True)
class Dynamic:
    path: str
    line: int
    source: str


def _known_services() -> frozenset[str]:
    return frozenset(botocore.session.get_session().get_available_services())


def _is_test_code(path: str) -> bool:
    parts = path.split("/")
    name = parts[-1]
    return (
        any(p in ("tests", "test") for p in parts[:-1])
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
    )


def _service_arg(call: ast.Call, index: int = 0) -> ast.expr | None:
    if len(call.args) > index:
        return call.args[index]
    for kw in call.keywords:
        if kw.arg == "service_name":
            return kw.value
    return None


def _call_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return None


def _positional_params(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    names = [a.arg for a in [*fn.args.posonlyargs, *fn.args.args]]
    return names[1:] if names and names[0] in ("self", "cls") else names


def _wrappers(tree: ast.AST) -> dict[str, tuple[int, str]]:
    """Function name → position and name of the parameter it forwards to a factory."""
    found: dict[str, tuple[int, str]] = {}
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        params = _positional_params(fn)
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and _call_name(node) in _FACTORIES:
                arg = _service_arg(node)
                if isinstance(arg, ast.Name) and arg.id in params:
                    found[fn.name] = (params.index(arg.id), arg.id)
    return found


def scan_source(
    text: str, path: str, known: frozenset[str]
) -> tuple[list[Call], list[Dynamic]]:
    tree = ast.parse(text, filename=path)
    wrappers = _wrappers(tree)
    calls: list[Call] = []
    dynamic: list[Dynamic] = []

    def literal(node: ast.expr | None) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        return None

    def visit(node: ast.AST, params: frozenset[str]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            params = frozenset(_positional_params(node))
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if name in _FACTORIES:
                receiver = (
                    ast.unparse(node.func.value)
                    if isinstance(node.func, ast.Attribute)
                    else ""
                )
                arg = _service_arg(node)
                value = literal(arg)
                if value is not None:
                    if value in known or receiver == "boto3":
                        calls.append(Call(path, node.lineno, value))
                elif (
                    arg is not None
                    and _DYNAMIC_RECEIVER.search(receiver)
                    and not (isinstance(arg, ast.Name) and arg.id in params)
                ):
                    dynamic.append(Dynamic(path, node.lineno, ast.unparse(node)))
            elif name in wrappers:
                index, param = wrappers[name]
                arg = node.args[index] if len(node.args) > index else None
                for kw in node.keywords:
                    if kw.arg == param:
                        arg = kw.value
                value = literal(arg)
                if value is not None and value in known:
                    calls.append(Call(path, node.lineno, value))
        for child in ast.iter_child_nodes(node):
            visit(child, params)

    visit(tree, frozenset())
    return calls, dynamic


def _scanned_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", *SCAN_PATHSPECS],
        cwd=_REPO,
        capture_output=True,
        check=True,
    ).stdout.decode()
    return sorted(p for p in out.split("\0") if p and not _is_test_code(p))


def _templates() -> list[str]:
    out = subprocess.run(
        ["bash", "scripts/discover_templates.sh", "cfn"],
        cwd=_REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert out, "scripts/discover_templates.sh cfn found no templates"
    return sorted(out)


def _inline_functions() -> dict[str, str]:
    """``<template>#<LogicalId>`` → Python source, for every function written inline.

    ``InlineCode`` (``AWS::Serverless::Function``) and ``Code.ZipFile``
    (``AWS::Lambda::Function``) on a Python runtime. A body given as ``!Sub`` is read
    as its template string, which is still Python with ``${...}`` inside literals.
    """
    found: dict[str, str] = {}
    for template in _templates():
        doc = yaml.load(  # noqa: S506 - safe-loader subclass
            (_REPO / template).read_text(encoding="utf-8"), Loader=_CfnLoader
        )
        resources = doc.get("Resources") if isinstance(doc, dict) else None
        if not isinstance(resources, dict):
            continue
        for logical_id, res in resources.items():
            props = res.get("Properties") if isinstance(res, dict) else None
            if not isinstance(props, dict):
                continue
            runtime = props.get("Runtime")
            if not (isinstance(runtime, str) and runtime.startswith("python")):
                continue
            code = props.get("InlineCode")
            if code is None and isinstance(props.get("Code"), dict):
                code = props["Code"].get("ZipFile")
            if isinstance(code, dict) and isinstance(code.get("Fn::Sub"), str):
                code = code["Fn::Sub"]
            if code is None:
                continue
            assert isinstance(code, str), (
                f"{template}#{logical_id}: inline code the scan cannot read ({type(code)})"
            )
            found[f"{template}#{logical_id}"] = code
    return found


@pytest.fixture(scope="module")
def scan() -> tuple[list[str], list[Call], list[Dynamic]]:
    known = _known_services()
    files = _scanned_files()
    calls: list[Call] = []
    dynamic: list[Dynamic] = []
    for path in files:
        c, d = scan_source((_REPO / path).read_text(encoding="utf-8"), path, known)
        calls += c
        dynamic += d
    for unit, code in _inline_functions().items():
        if code == IMAGE_BOOTSTRAP_CODE_TOKEN:
            # The publish replaces it with the bootstrap's modules, which
            # SCAN_PATHSPECS reads.
            continue
        c, d = scan_source(code, unit, known)
        calls += c
        dynamic += d
    return files, calls, dynamic


@pytest.fixture(scope="module")
def entries() -> list[inventory.Entry]:
    return inventory.load()


def _unit(path: str) -> str:
    """The function directory a file belongs to, or the file for library code.

    Inline template code is already named ``<template>#<LogicalId>``.
    """
    if "#" in path:
        return path
    patterns = (
        r"src/lambda/[^/]+",
        r"(?:nested|patterns)/[^/]+/src/lambda/[^/]+",
        r"(?:nested|patterns)/[^/]+/src/[^/]+",
        r"feature-platform/main-stack-extensions/lambdas/[^/]+",
    )
    for pattern in patterns:
        m = re.match(pattern + r"(?=/)", path)
        if m:
            return m.group(0)
    return path


def _covers(used_by: tuple[str, ...], unit: str) -> bool:
    return any(unit == p or unit.startswith(p.rstrip("/") + "/") for p in used_by)


def test_the_scan_reads_every_root(scan) -> None:
    """Non-vacuity, per root: a pathspec that matches nothing reads as a clean pass."""
    files, calls, _ = scan
    for spec in SCAN_PATHSPECS:
        prefix = spec.split("*")[0]
        assert any(c.path.startswith(prefix) for c in calls), (
            f"the scan found no client call under {spec!r}; the pathspec or the scanner "
            "is broken, and every assertion below would pass vacuously for that tree"
        )
    inline = _inline_functions()
    assert IMAGE_BOOTSTRAP_CODE_TOKEN in inline.values(), (
        "the template walk found no ImageBootstrapFunction; it is broken, and inline "
        "code would go unread"
    )
    # No deployed template writes another function inline any more, so no inline
    # client call is required; the bootstrap found above is what shows the walk works.
    assert any(c.path.endswith("check_feature_entitlement/index.py") for c in calls if c.service == "marketplace-entitlement"), (
        "the same-file wrapper route found nothing; _marketplace_client('marketplace-"
        "entitlement', ...) is the call it exists to see"
    )  # fmt: skip


def test_every_service_the_code_calls_is_in_the_inventory(scan, entries) -> None:
    _, calls, _ = scan
    listed = inventory.by_boto3_name(entries)
    missing: dict[str, list[str]] = defaultdict(list)
    for c in calls:
        if c.service not in listed:
            missing[c.service].append(f"{c.path}:{c.line}")
    assert not missing, (
        "function code calls AWS services scripts/vpc_endpoint_inventory.yaml does not "
        "list. Add each to an entry's boto3 list (and, for a new service, decide how a "
        "VPC with no egress reaches it):\n"
        + "\n".join(
            f"  {s}: {', '.join(sites[:5])}" for s, sites in sorted(missing.items())
        )
    )


def test_no_unreviewed_dynamic_service_name(scan) -> None:
    _, _, dynamic = scan
    assert not dynamic, (
        "a client factory is called with a service name the scan cannot read, so the "
        "inventory cannot be checked against it. Use a literal, or a same-file wrapper "
        "whose own parameter is the service name:\n"
        + "\n".join(f"  {d.path}:{d.line}: {d.source}" for d in dynamic)
    )


def test_every_listed_service_is_still_called(scan, entries) -> None:
    """Staleness: a name nothing calls any more pre-approves whatever next uses it."""
    _, calls, _ = scan
    called = {c.service for c in calls}
    stale = sorted(
        f"{e.name}: {name}" for e in entries for name in e.boto3 if name not in called
    )
    assert not stale, (
        "the inventory lists boto3 service names no scanned function code calls. "
        "Remove them, or, if the call moved outside the scan's scope, say so in "
        "used_by_note and drop the name:\n  " + "\n  ".join(stale)
    )


def test_needs_egress_entries_name_every_direct_caller(scan, entries) -> None:
    """The needs-egress list decides which functions get an egress path."""
    _, calls, _ = scan
    problems = []
    for e in inventory.needs_egress_entries(entries):
        for c in calls:
            if c.service in e.boto3 and not _covers(e.used_by, _unit(c.path)):
                problems.append(f"{e.name}: {_unit(c.path)} ({c.path}:{c.line})")
    assert not problems, (
        "a needs_egress entry's used_by does not name every function that calls it, so "
        "a deployer following it would leave that caller with no route:\n  "
        + "\n  ".join(sorted(set(problems)))
    )


def _codebuild_projects() -> set[str]:
    """``<template>#<LogicalId>`` for every CodeBuild project, which builds in the VPC."""
    found = set()
    for template in _templates():
        doc = yaml.load(  # noqa: S506 - safe-loader subclass
            (_REPO / template).read_text(encoding="utf-8"), Loader=_CfnLoader
        )
        resources = doc.get("Resources") if isinstance(doc, dict) else None
        for logical_id, res in (resources or {}).items():
            if isinstance(res, dict) and res.get("Type") == "AWS::CodeBuild::Project":
                found.add(f"{template}#{logical_id}")
    return found


def test_used_by_paths_exist(entries) -> None:
    """A path, or ``<template>#<LogicalId>`` for an inline function or a CodeBuild project."""
    refs = set(_inline_functions()) | _codebuild_projects()
    missing = sorted(
        f"{e.name}: {p}"
        for e in entries
        for p in e.used_by
        if not ((_REPO / p).exists() if "#" not in p else p in refs)
    )
    assert not missing, "used_by names paths that do not exist:\n  " + "\n  ".join(
        missing
    )


# The scanner itself, on synthetic input, so a broken scanner cannot read as a clean
# tree.

_SYNTHETIC = textwrap.dedent(
    """
    import os
    import boto3

    a = boto3.client("pinpoint")
    b = boto3.Session().resource(service_name="dynamodb")
    c = boto3.client("not-a-real-service")
    d = something_else.client("nonsense")

    def _client(name, api=False):
        return boto3.client(name)

    class Holder:
        def _get(self, service):
            return self.session.client(service)

    e = _client("sns", True)
    e2 = _client(name="xray")
    f = Holder()._get("glue")
    g = boto3.client(os.environ["SERVICE"])
    """
)


def test_scanner_finds_literals_wrappers_and_dynamic_names() -> None:
    known = frozenset({"pinpoint", "dynamodb", "sns", "glue", "xray"})
    calls, dynamic = scan_source(_SYNTHETIC, "x.py", known)
    assert sorted(c.service for c in calls) == [
        "dynamodb", "glue", "not-a-real-service", "pinpoint", "sns", "xray",
    ]  # fmt: skip
    assert [d.source for d in dynamic] == ["boto3.client(os.environ['SERVICE'])"]


def test_a_service_missing_from_the_inventory_fails(entries) -> None:
    """The red path of the main assertion, driven on a call the inventory lacks."""
    calls, _ = scan_source(
        'import boto3\nboto3.client("pinpoint")\n', "x.py", frozenset({"pinpoint"})
    )
    listed = inventory.by_boto3_name(entries)
    assert [c.service for c in calls if c.service not in listed] == ["pinpoint"]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/lambda/user_sync/index.py", False),
        ("src/lambda/start_codebuild/test_index.py", True),
        ("lib/idp_common_pkg/idp_common/tests/x.py", True),
        ("nested/workflows/src/engine_build/conftest.py", True),
        ("patterns/unified/src/x/thing_test.py", True),
    ],
)
def test_test_code_is_outside_the_scan(path: str, expected: bool) -> None:
    assert _is_test_code(path) is expected


# ── The loader's schema rules, on broken input ───────────────────────────────


def _write(tmp_path: Path, entry: dict[str, Any]) -> Path:
    path = tmp_path / "inv.yaml"
    path.write_text(yaml.safe_dump({"entries": [entry]}), encoding="utf-8")
    return path


_GOOD = {
    "name": "sns",
    "endpoint": "sns",
    "type": "Interface",
    "boto3": ["sns"],
    "purpose": "p",
    "used_by": [],
    "template": {"parameter": "CreateSnsEndpoint", "default": False},
    "create_script": "optional",
}


def test_the_good_shape_loads(tmp_path: Path) -> None:
    assert inventory.load(_write(tmp_path, _GOOD))[0].endpoint == "sns"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"create_script": None}, "one endpoint tool only"),
        ({"template": None}, "one endpoint tool only"),
        ({"needs_egress": "x"}, "cannot also carry"),
        ({"endpoint": None}, "has no endpoint"),
        ({"type": "Gatewayish"}, "type must be"),
        ({"surprise": 1}, "unknown keys"),
        (
            {
                "template": {
                    "parameter": "CreateSnsEndpoint",
                    "default": True,
                    "deprecated": True,
                }
            },
            "deprecated",
        ),
        ({"template": None, "create_script": None}, "exactly one of"),
    ],
)
def test_the_loader_refuses_a_broken_entry(
    tmp_path: Path, change: dict[str, Any], message: str
) -> None:
    entry = {k: v for k, v in {**_GOOD, **change}.items() if v is not None}
    with pytest.raises(inventory.InventoryError, match=message):
        inventory.load(_write(tmp_path, entry))


def test_the_loader_refuses_a_duplicate_boto3_name(tmp_path: Path) -> None:
    other = {
        **_GOOD,
        "name": "sns2",
        "endpoint": "sns2",
        "template": {"parameter": "CreateSns2Endpoint", "default": False},
    }
    path = tmp_path / "inv.yaml"
    path.write_text(yaml.safe_dump({"entries": [_GOOD, other]}), encoding="utf-8")
    with pytest.raises(inventory.InventoryError, match="duplicate boto3"):
        inventory.load(path)


# ── scripts/vpc-endpoints.yaml ───────────────────────────────────────────────


class _CfnLoader(_YamlLoaderBase):
    pass


def _intrinsic(loader: yaml.Loader, suffix: str, node: yaml.Node) -> dict[str, Any]:
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)  # type: ignore[arg-type]
    return {"Ref" if suffix == "Ref" else f"Fn::{suffix}": value}


_CfnLoader.add_multi_constructor("!", _intrinsic)


@pytest.fixture(scope="module")
def template() -> dict[str, Any]:
    return yaml.load(_TEMPLATE.read_text(encoding="utf-8"), Loader=_CfnLoader)  # noqa: S506 - safe-loader subclass


def _endpoint_parameters(template: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        k: v
        for k, v in template["Parameters"].items()
        if k.startswith("Create") and k.endswith("Endpoint")
    }


def test_template_parameters_match_the_inventory(template, entries) -> None:
    declared = _endpoint_parameters(template)
    offers = inventory.template_offers(entries)
    assert set(declared) == set(offers), (
        "scripts/vpc-endpoints.yaml and the inventory disagree on the endpoint "
        f"parameters.\n  only in the template: {sorted(set(declared) - set(offers))}\n"
        f"  only in the inventory: {sorted(set(offers) - set(declared))}"
    )
    for name, block in declared.items():
        entry = offers[name]
        assert entry.template is not None
        expected = "true" if entry.template.default else "false"
        assert block.get("Default") == expected, (
            f"{name}: Default {block.get('Default')!r}, inventory says {expected!r}"
        )
        assert block.get("AllowedValues") == ["true", "false"], name
        assert (
            "DEPRECATED" in block.get("Description", "")
        ) == entry.template.deprecated, (
            f"{name}: the template's DEPRECATED marker and the inventory's deprecated flag disagree"
        )


def _sub_suffix(service_name: Any) -> str | None:
    if isinstance(service_name, dict) and isinstance(service_name.get("Fn::Sub"), str):
        m = re.fullmatch(
            r"com\.amazonaws\.\$\{AWS::Region\}\.(.+)", service_name["Fn::Sub"]
        )
        return m.group(1) if m else None
    return None


def test_every_template_endpoint_resource_matches_the_inventory(
    template, entries
) -> None:
    by_endpoint = {e.endpoint: e for e in entries if e.endpoint}
    conditions = template["Conditions"]
    seen: dict[str, str] = {}
    for logical_id, res in template["Resources"].items():
        if res.get("Type") != "AWS::EC2::VPCEndpoint":
            continue
        props = res["Properties"]
        suffix = _sub_suffix(props.get("ServiceName"))
        assert suffix in by_endpoint, (
            f"{logical_id}: service {suffix!r} is not in the inventory"
        )
        entry = by_endpoint[suffix]
        assert entry.template is not None, (
            f"{logical_id}: the inventory says the template does not offer {suffix}"
        )
        assert props.get("VpcEndpointType") == entry.type, logical_id
        condition = res.get("Condition")
        if entry.template.route_tables:
            assert condition == "CreateGatewayEndpoints", logical_id
        else:
            assert conditions.get(condition) == {
                "Fn::Equals": [{"Ref": entry.template.parameter}, "true"]
            }, (
                f"{logical_id}: Condition {condition!r} is not Equals [Ref {entry.template.parameter}, 'true']"
            )
            assert props.get("PrivateDnsEnabled") is True, logical_id
        assert suffix not in seen, (
            f"{suffix} is created by both {seen[suffix]} and {logical_id}"
        )
        seen[suffix] = logical_id
    offered = {e.endpoint for e in entries if e.template is not None}
    assert set(seen) == offered, (
        f"inventory template offers with no resource: {sorted(offered - set(seen))}"
    )


def test_template_defaults_are_the_endpoints_it_created_before(entries) -> None:
    on = {
        e.endpoint
        for e in entries
        if e.template is not None and e.template.default and e.endpoint
    }
    assert on == TEMPLATE_DEFAULT_ENDPOINTS, (
        "a default deployment of scripts/vpc-endpoints.yaml would no longer create the "
        "endpoints TEMPLATE_DEFAULT_ENDPOINTS names; a new endpoint must default to "
        "false unless that set is changed on purpose.\n"
        f"  now on by default: {sorted(on - TEMPLATE_DEFAULT_ENDPOINTS)}\n"
        f"  no longer on:      {sorted(TEMPLATE_DEFAULT_ENDPOINTS - on)}"
    )


#: CloudFormation's limit on an inline template body, which is how both
#: deploy-vpc-endpoints.py (TemplateBody=) and the command check-vpc-endpoints.sh
#: prints (--template-file with no --s3-bucket) pass this template.
_INLINE_TEMPLATE_LIMIT = 51_200


def test_the_template_still_fits_an_inline_deploy() -> None:
    size = len(_TEMPLATE.read_bytes())
    assert size < _INLINE_TEMPLATE_LIMIT, (
        f"scripts/vpc-endpoints.yaml is {size} bytes, over the {_INLINE_TEMPLATE_LIMIT}"
        "-byte limit for an inline template body, so deploy-vpc-endpoints.py and the "
        "command check-vpc-endpoints.sh prints would both be refused at deploy time. "
        "Shorten the template, or make both tools upload it to S3 first."
    )


# ── scripts/create_vpc_endpoints.sh ──────────────────────────────────────────


def _bash_array(name: str) -> list[str]:
    text = _CREATE_SCRIPT.read_text(encoding="utf-8")
    m = re.search(rf"^{name}=\((.*?)^\)", text, re.MULTILINE | re.DOTALL)
    assert m, f"{name} not found in {_CREATE_SCRIPT.name}"
    values = re.findall(r'^\s*"([^"]+)"\s*$', m.group(1), re.MULTILINE)
    assert values, f"{name} in {_CREATE_SCRIPT.name} parsed as empty"
    return values


def test_create_script_lists_match_the_inventory(entries) -> None:
    default = _bash_array("GATEWAY_ENDPOINTS") + _bash_array("INTERFACE_ENDPOINTS")
    optional = _bash_array("OPTIONAL_INTERFACE_ENDPOINTS")
    for label, have, want in (
        (
            "created by default",
            default,
            inventory.create_script_offers(entries, "default"),
        ),
        (
            "optional (--with)",
            optional,
            inventory.create_script_offers(entries, "optional"),
        ),
    ):
        assert len(have) == len(set(have)), f"{label}: duplicate in the script: {have}"
        assert set(have) == set(want), (
            f"scripts/create_vpc_endpoints.sh and the inventory disagree on the {label} "
            f"endpoints.\n  only in the script: {sorted(set(have) - set(want))}\n"
            f"  only in the inventory: {sorted(set(want) - set(have))}"
        )
    gateways = {e.endpoint for e in entries if e.type == "Gateway"}
    assert set(_bash_array("GATEWAY_ENDPOINTS")) == gateways


def _run_create_script(
    tmp_path: Path, *args: str, existing: str = ""
) -> subprocess.CompletedProcess[str]:
    """Run the script with an offline ``aws`` stand-in on PATH."""
    stub = tmp_path / "aws"
    stub.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *describe-vpc-endpoints*) printf "%s" "$STUB_EXISTING" ;;\n'
        '  *describe-route-tables*) echo "rtb-1" ;;\n'
        "esac\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    env = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}",
        "STUB_EXISTING": existing,
    }
    return subprocess.run(
        ["bash", str(_CREATE_SCRIPT), "--vpc-id", "vpc-1", "--subnet-ids", "subnet-a,subnet-b",
         "--security-group-id", "sg-1", "--region", "r", "--dry-run", *args],
        capture_output=True, text=True, env=env, check=False,
    )  # fmt: skip


def _created(result: subprocess.CompletedProcess[str]) -> list[str]:
    return re.findall(
        r"^CREATE \w+ +com\.amazonaws\.r\.(\S+)$", result.stdout, re.MULTILINE
    )


def test_create_script_default_run_creates_what_it_always_has(tmp_path: Path) -> None:
    result = _run_create_script(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _created(result) == list(CREATE_SCRIPT_DEFAULT_ENDPOINTS)


def test_create_script_with_adds_only_what_it_names(tmp_path: Path) -> None:
    result = _run_create_script(tmp_path, "--with", "sns,glue", "--with", "execute-api")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _created(result) == [
        *CREATE_SCRIPT_DEFAULT_ENDPOINTS,
        "sns",
        "execute-api",
    ]


def test_create_script_refuses_an_unknown_endpoint(tmp_path: Path) -> None:
    result = _run_create_script(tmp_path, "--with", "sns,not-an-endpoint")
    assert result.returncode != 0
    assert "not-an-endpoint" in result.stdout
    assert _created(result) == []


def test_create_script_skips_only_an_exact_existing_endpoint(tmp_path: Path) -> None:
    """An existing ssmmessages endpoint is not an existing ssm endpoint."""
    # The AWS CLI's text output is one tab-separated line.
    existing = "com.amazonaws.r.ssmmessages\tcom.amazonaws.r.sqs\n"
    result = _run_create_script(tmp_path, existing=existing)
    assert result.returncode == 0, result.stdout + result.stderr
    created = _created(result)
    assert "ssm" in created
    assert "sqs" not in created
    assert "SKIP  (exists) com.amazonaws.r.sqs" in result.stdout


# ── scripts/check-vpc-endpoints.sh ───────────────────────────────────────────

_CHECK_SCRIPT = _REPO / "scripts" / "check-vpc-endpoints.sh"

_CHECK_STUB = """#!/bin/sh
# Offline stand-in for the AWS CLI, for check-vpc-endpoints.sh.
case "$*" in
  *describe-stacks*StackStatus*)
    if [ -n "$STUB_STACK_STATUS" ]; then echo "$STUB_STACK_STATUS"; else exit 255; fi ;;
  *describe-stacks*LambdaVpcSecurityGroupId*) echo "sg-stub" ;;
  *describe-stacks*LambdaSubnetIds*) echo "subnet-a,subnet-b" ;;
  *describe-vpc-endpoints*)
    for svc in $STUB_EXISTING; do
      case "$*" in *"service-name,Values=com.amazonaws.r.$svc "*) echo 1; exit 0 ;; esac
    done
    echo 0 ;;
  *describe-vpcs*) echo "10.0.0.0/16" ;;
  *describe-security-groups*) echo "[]" ;;
  *) echo "" ;;
esac
"""


def _run_check_script(
    tmp_path: Path, *args: str, existing: str, stack_status: str = ""
) -> subprocess.CompletedProcess[str]:
    stub = tmp_path / "aws"
    stub.write_text(_CHECK_STUB, encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    env = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}",
        "STUB_EXISTING": existing,
        "STUB_STACK_STATUS": stack_status,
    }
    return subprocess.run(
        ["bash", str(_CHECK_SCRIPT), "--vpc-id", "vpc-1", "--stack-name", "idp",
         "--region", "r", *args],
        capture_output=True, text=True, env=env, check=False,
    )  # fmt: skip


def _overrides(result: subprocess.CompletedProcess[str]) -> list[str]:
    """The printed command's parameter overrides, one per line as pasted."""
    lines = result.stdout.splitlines()
    start = lines.index("  --parameter-overrides \\") + 1
    return [line.strip().rstrip(" \\") for line in lines[start:] if line.strip()]


_ALL_DEFAULTS = " ".join(
    service
    for service in (
        "execute-api sqs states kms logs monitoring bedrock-runtime ssm ssmmessages "
        "ec2messages secretsmanager lambda cloudformation ecr.api events athena "
        "textract sts"
    ).split()
)


def test_check_script_prints_a_command_that_pastes(tmp_path: Path) -> None:
    result = _run_check_script(tmp_path, existing="sqs")
    assert result.returncode == 0, result.stderr
    overrides = _overrides(result)
    assert overrides[0] == "IDPStackName=idp"
    assert "CreateSqsEndpoint=false" in overrides
    assert not any("\\n" in line for line in result.stdout.splitlines()), result.stdout


def test_check_script_never_switches_off_an_endpoint_an_existing_stack_owns(
    tmp_path: Path,
) -> None:
    """On an update, Create<X>Endpoint=false would delete the stack's own endpoint."""
    result = _run_check_script(
        tmp_path,
        "--optional-endpoints",
        "sns",
        existing=_ALL_DEFAULTS,
        stack_status="CREATE_COMPLETE",
    )
    assert result.returncode == 0, result.stderr
    overrides = _overrides(result)
    assert "CreateSnsEndpoint=true" in overrides
    assert not [o for o in overrides if o.endswith("=false")], overrides


def test_check_script_switches_on_a_missing_required_endpoint_on_an_existing_stack(
    tmp_path: Path,
) -> None:
    """deploy keeps a stored "false", so a missing endpoint must be named."""
    present = _ALL_DEFAULTS.replace("athena ", "")
    result = _run_check_script(
        tmp_path, existing=present, stack_status="UPDATE_COMPLETE"
    )
    assert result.returncode == 0, result.stderr
    overrides = _overrides(result)
    assert "CreateAthenaEndpoint=true" in overrides, overrides
    assert not [o for o in overrides if o.endswith("=false")], overrides


def test_check_script_on_a_new_stack_skips_existing_endpoints(tmp_path: Path) -> None:
    result = _run_check_script(
        tmp_path, "--optional-endpoints", "sns", existing=_ALL_DEFAULTS
    )
    assert result.returncode == 0, result.stderr
    overrides = _overrides(result)
    assert "CreateSnsEndpoint=true" in overrides
    assert "CreateExecuteApiEndpoint=false" in overrides


def test_check_script_refuses_an_unknown_optional_endpoint(tmp_path: Path) -> None:
    result = _run_check_script(tmp_path, "--optional-endpoints", "nope", existing="")
    assert result.returncode != 0
    assert "not an optional endpoint: nope" in result.stderr


# ── The docs ─────────────────────────────────────────────────────────────────


def test_the_generated_doc_tables_are_current(entries) -> None:
    stale = inventory.stale_pages(entries)
    assert not stale, (
        "the endpoint tables in "
        + ", ".join(str(p.relative_to(_REPO)) for p in stale)
        + " do not match scripts/vpc_endpoint_inventory.yaml. Run: "
        "python3 scripts/vpc_endpoint_inventory.py --write-docs"
    )


def test_a_stale_doc_table_is_detected(entries) -> None:
    """The red path: drop one entry and the rendered block must differ."""
    assert inventory.render_docs_block(entries[1:]) != inventory.render_docs_block(
        entries
    )
    page = inventory.DOC_PAGES[0]
    _, current, _ = inventory.split_generated_region(
        page.read_text(encoding="utf-8"), page
    )
    assert current == inventory.render_docs_block(entries)
