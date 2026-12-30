# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""What every extension (feature) stack template must hold to its host.

An extension is deployed as a stack of its own, beside a host stack it imports
values from. Two facts make that contract stricter in this release:

* **The host's upgrade changes the value of four exports** (the three feature
  platform function ARNs and ``DmnEngineFunctionArn``), because their functions
  became container images. CloudFormation cannot change an export another stack
  imports, so an extension template that imports one blocks the host's upgrade.
  This release's extension templates import none of them; they find the host's
  functions when they run (``idp_common.cfn.host_functions``).
* **Extensions are updated before the host** (the host's preflight refuses while an
  old extension still imports a changing export), so every extension template of
  this release must also install, update and uninstall on a host of the previous
  release. Everything it imports must therefore be exported by that host too.

It also checks each extension's own image bootstrap: the stack copies its images
into its own repository before anything that pulls one is created, and the
bootstrap's permissions are scoped to that repository and, for Lambda, to this
stack's own functions by the ``aws:cloudformation:stack-id`` tag.

The previous release's exports are read from its git tag. A clone without tags (CI
checks out one commit) uses ``PREVIOUS_HOST_EXPORTS``, which this file's ``--write``
regenerates; with the tag present the test fails when the two differ.

    python3 scripts/tests/test_feature_stack_host_contract.py --write
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import git_revisions  # noqa: E402
import image_inventory  # noqa: E402

sys.path.insert(0, str(REPO / "scripts" / "tests"))
import release_history  # noqa: E402

pytestmark = pytest.mark.unit

#: The release whose host every extension template of this release must work on:
#: the newest released section of CHANGELOG.md, derived rather than written so it
#: follows each release (``release_history``). It was once a literal, and stayed on
#: 0.6.18 after 0.7.0 shipped, so the host-value append-only check below compared
#: against a release that published none and passed whatever the host did (#2962).
#: ``test_the_previous_release_is_the_newest_release_tag`` fails when it, or the
#: snapshot below, lags the newest release tag.
PREVIOUS_RELEASE = release_history.latest_released_version(REPO)
PREVIOUS_HOST_EXPORTS = REPO / "scripts" / "tests" / "previous_host_exports.json"
HOST_TEMPLATE = "feature-platform/main-stack-extensions/template.yaml"
WORKFLOWS_TEMPLATE = "nested/workflows/template.yaml"
#: The exports whose value this release changes, by suffix after the host's name.
CHANGING_EXPORTS = (
    "RegisterFeatureFunctionArn",
    "RegisterFeatureHooksFunctionArn",
    "ApplyFeatureConfigPresetFunctionArn",
    "DmnEngineFunctionArn",
)
FUNCTION_TYPES = ("AWS::Serverless::Function", "AWS::Lambda::Function")
BOOTSTRAP = "ImageBootstrap"
BOOTSTRAP_FUNCTION = "ImageBootstrapFunction"
BOOTSTRAP_ROLE = "ImageBootstrapRole"
BOOTSTRAP_TYPE = "Custom::IdpImageBootstrap"
#: The prefixes a host export name starts with, by template.
_HOST_PREFIX = re.compile(
    r"^\$\{(?:MainStackName|StackName|AWS::StackName)\}-(?P<x>.+)$"
)
_IMPORT = re.compile(r"^\$\{MainStackName\}-(?P<x>[A-Za-z0-9]+)$")


# --------------------------------------------------------------------------- #
# Reading templates
# --------------------------------------------------------------------------- #


def feature_templates() -> List[str]:
    """Every extension template: tracked ``feature-platform/*/template.yaml`` but the host's."""
    return [
        t
        for t in image_inventory._tracked(image_inventory.FEATURE_TEMPLATE_GLOB, REPO)
        if t != HOST_TEMPLATE
    ]


def _arg(value: Any, name: str) -> Any:
    if isinstance(value, dict) and len(value) == 1:
        ((tag, argument),) = value.items()
        if tag in (f"!{name}", f"Fn::{name}", name):
            return argument
    return None


def _sub_text(value: Any) -> Optional[str]:
    if isinstance(value, str):
        return value
    argument = _arg(value, "Sub")
    if isinstance(argument, str):
        return argument
    if isinstance(argument, list) and argument and isinstance(argument[0], str):
        return argument[0]
    return None


def _walk(value: Any) -> Iterator[Any]:
    yield value
    if isinstance(value, dict):
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)


def imports_in(document: Dict[str, Any]) -> List[str]:
    """The ``Fn::ImportValue`` names of a document, as their ``Sub`` text."""
    names = []
    for node in _walk(document):
        argument = _arg(node, "ImportValue")
        if argument is not None:
            text = _sub_text(argument)
            names.append(text if text is not None else json.dumps(argument))
    return names


def export_names(document: Dict[str, Any]) -> List[str]:
    out = []
    for body in ((document or {}).get("Outputs") or {}).values():
        name = ((body or {}).get("Export") or {}).get("Name")
        if name is not None:
            text = _sub_text(name)
            out.append(text if text is not None else json.dumps(name))
    return out


def host_export_suffixes(read) -> Set[str]:
    """The export names (after the host's name) of the host tree ``read`` reads."""
    suffixes: Set[str] = set()
    root = read("template.yaml")
    templates = ["template.yaml"]
    for body in (root.get("Resources") or {}).values():
        if (body or {}).get("Type") != "AWS::CloudFormation::Stack":
            continue
        url = str(((body or {}).get("Properties") or {}).get("TemplateURL") or "")
        match = re.match(r"^\./(.+?)/\.aws-sam/packaged\.ya?ml$", url)
        if match:
            templates.append(f"{match.group(1)}/template.yaml")
    for template in templates:
        for name in export_names(read(template)):
            match = _HOST_PREFIX.match(name)
            if match:
                suffixes.add(match.group("x"))
    return suffixes


def current_host_exports() -> Set[str]:
    return host_export_suffixes(lambda path: image_inventory.load_template(path, REPO))


def tagged_host_exports(release: str) -> Optional[Set[str]]:
    """The host exports at ``v<release>``, or None in a clone without the tag."""

    def read(path: str) -> Dict[str, Any]:
        text = subprocess.run(
            ["git", "-C", str(REPO), "show", f"v{release}:{path}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return image_inventory.load_text(text)

    try:
        return host_export_suffixes(read)
    except subprocess.CalledProcessError:
        return None


def previous_host_exports() -> Set[str]:
    data = json.loads(PREVIOUS_HOST_EXPORTS.read_text(encoding="utf-8"))
    assert data["release"] == PREVIOUS_RELEASE, (
        f"{PREVIOUS_HOST_EXPORTS.name} is for {data['release']}, not "
        f"{PREVIOUS_RELEASE}; regenerate it with --write"
    )
    return set(data["exports"])


def _resources(template: str) -> Dict[str, Any]:
    return image_inventory.load_template(template, REPO).get("Resources") or {}


def _statements(role: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for policy in (role.get("Properties") or {}).get("Policies") or []:
        for statement in (policy.get("PolicyDocument") or {}).get("Statement") or []:
            if isinstance(statement, dict):
                out.append(statement)
    return out


def _as_list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else [value]


def _depends_on(body: Dict[str, Any]) -> Set[str]:
    return set(_as_list(body.get("DependsOn") or []))


def _image_users(resources: Dict[str, Any]) -> List[str]:
    """Every resource that pulls one of the stack's images: functions and containers."""
    users = []
    for name, body in resources.items():
        if name == BOOTSTRAP_FUNCTION or not isinstance(body, dict):
            continue
        if body.get("Type") in FUNCTION_TYPES or (body.get("Metadata") or {}).get(
            "IdpImage"
        ):
            users.append(name)
    return users


def _repository(resources: Dict[str, Any]) -> str:
    names = [n for n, b in resources.items() if b.get("Type") == "AWS::ECR::Repository"]
    assert len(names) == 1, f"expected one image repository, found {names}"
    return names[0]


#: Extension templates kept outside this checkout, held to the same contract:
#: absolute paths, separated by os.pathsep (an extension repository runs
#: ``IDP_EXTENSION_CONTRACT_TEMPLATES=<its templates> pytest <checkout>/scripts/tests/
#: test_feature_stack_host_contract.py``). Their paths follow the out-of-tree rules
#: (``Stacks`` names the project-relative template, the neutraliser's source is
#: ``${IDP_PLATFORM_CHECKOUT}/src/lambda/upgrade_neutraliser``), and their released
#: versions are read from ``IDP_EXTENSION_CONTRACT_RELEASED_REFS``: git refs
#: of their own repository, as ``feature_upgrade_neutraliser.py --released-ref``
#: reads them, one list for all or one per template (:func:`released_refs`).
OUT_OF_TREE_VARIABLE = "IDP_EXTENSION_CONTRACT_TEMPLATES"
RELEASED_REFS_VARIABLE = "IDP_EXTENSION_CONTRACT_RELEASED_REFS"
OUT_OF_TREE = [
    str(Path(p).expanduser().resolve())
    for p in os.environ.get(OUT_OF_TREE_VARIABLE, "").split(os.pathsep)
    if p.strip()
]


def is_out_of_tree(template: str) -> bool:
    return Path(template).is_absolute()


def project_dir(template: str) -> Path:
    """The directory holding ``feature.yaml`` above an out-of-tree template."""
    path = Path(template)
    for parent in path.parents:
        if (parent / "feature.yaml").is_file():
            return parent
    return path.parent


def stacks_entry(template: str) -> str:
    """How the template's ``ImageBootstrap`` ``Stacks`` names it."""
    if not is_out_of_tree(template):
        return template
    return Path(template).relative_to(project_dir(template)).as_posix()


def custom_resources(document: Dict[str, Any]) -> Set[str]:
    return {
        name
        for name, body in (document.get("Resources") or {}).items()
        if str((body or {}).get("Type") or "").startswith("Custom::")
        or (body or {}).get("Type") == "AWS::CloudFormation::CustomResource"
    }


def renamed_custom_resources(template: str) -> Set[str]:
    """The custom resources that must wait for the neutraliser.

    In this checkout, those ``terraform/translator/renames.yaml`` renames. Outside
    it, those the template declares that a released version of it (each ref of
    ``IDP_EXTENSION_CONTRACT_RELEASED_REFS`` holding it) did not: a renamed or new
    custom resource, whose Create must not run before the neutraliser has.
    """
    if not is_out_of_tree(template):
        return {e["to"] for e in _neutralise_entries() if e["template"] == template}
    refs = released_refs(template)
    document = image_inventory.load_template(template, REPO)
    current = custom_resources(document)
    path = Path(template)
    top = git_revisions.git(path.parent, "rev-parse", "--show-toplevel").strip()
    relative = path.relative_to(Path(top).resolve()).as_posix()
    released: Set[str] = set()
    for ref in [r for r in refs if r]:
        old = git_revisions.show_at(Path(top), ref, relative)
        if old is not None:
            released |= custom_resources(image_inventory.load_text(old))
    return (current - released) - set(fun.NEUTRALISER_RESOURCES) if released else set()


def neutraliser_prerequisites(
    resources: Dict[str, Any], globals_: Optional[Dict[str, Any]] = None
) -> Set[str]:
    """The neutraliser's own resources and all they depend on (the generator's
    :func:`feature_upgrade_neutraliser.neutraliser_prerequisites`, SAM-aware)."""
    return fun.neutraliser_prerequisites(resources, globals_)


def released_refs(template: str) -> List[str]:
    """The git refs holding released versions of an out-of-tree ``template``.

    ``IDP_EXTENSION_CONTRACT_RELEASED_REFS`` is either one comma-separated list
    for every template (``v1.2.0,v1.3.0``), or ``;``-separated entries
    ``<template path>=<ref>[,<ref>]`` giving each template its own (a monorepo's
    extensions are tagged separately); an entry without ``=`` is the list for a
    template no entry names. A path is resolved from the working directory.
    """
    shared: List[str] = []
    own: Dict[str, List[str]] = {}
    for entry in os.environ.get(RELEASED_REFS_VARIABLE, "").split(";"):
        if not entry.strip():
            continue
        name, sep, refs = entry.partition("=")
        values = [r.strip() for r in (refs if sep else name).split(",") if r.strip()]
        if sep:
            own[str(Path(name.strip()).expanduser().resolve())] = values
        else:
            shared.extend(values)
    return own.get(str(Path(template).resolve()), shared)


def released_refs_entries() -> List[str]:
    """The template paths ``IDP_EXTENSION_CONTRACT_RELEASED_REFS`` names."""
    return [
        str(Path(entry.partition("=")[0].strip()).expanduser().resolve())
        for entry in os.environ.get(RELEASED_REFS_VARIABLE, "").split(";")
        if "=" in entry
    ]


def test_every_released_refs_entry_names_a_template_under_test():
    """A mistyped path would otherwise give its template no released versions."""
    unknown = sorted(set(released_refs_entries()) - set(OUT_OF_TREE))
    assert not unknown, (
        f"{RELEASED_REFS_VARIABLE} names templates not in "
        f"{OUT_OF_TREE_VARIABLE}: {unknown}"
    )


def test_every_template_under_test_has_released_refs_when_they_are_set():
    """With only per-template entries, a template none names would get no released
    versions, and every check against them would compare nothing. ``<path>=`` with
    no refs says so on purpose (an extension not released yet)."""
    if not os.environ.get(RELEASED_REFS_VARIABLE, "").strip():
        pytest.skip(f"{RELEASED_REFS_VARIABLE} is not set")
    named = set(released_refs_entries())
    unnamed = sorted(
        t
        for t in OUT_OF_TREE
        if str(Path(t).resolve()) not in named and not released_refs(t)
    )
    assert not unnamed, (
        f"{RELEASED_REFS_VARIABLE} gives no released refs to {unnamed}: name each "
        "(<path>= for one not released yet) or add a shared list"
    )


def released_documents(template: str) -> List[tuple]:
    """``[(ref, parsed template)]`` for each released version of ``template``.

    In this checkout, each supported release tag that holds it
    (``feature_upgrade_neutraliser.released_tags``); outside it, each ref of
    :func:`released_refs` in the template's own repository.
    """
    if is_out_of_tree(template):
        path = Path(template)
        top = Path(
            git_revisions.git(path.parent, "rev-parse", "--show-toplevel").strip()
        )
        relative = path.resolve().relative_to(top.resolve()).as_posix()
        refs = released_refs(template)
    else:
        top, relative, refs = REPO, template, fun.released_tags()
    found = []
    for ref in refs:
        text = git_revisions.show_at(top, ref, relative)
        if text is not None:
            found.append((ref, image_inventory.load_text(text)))
    return found


def _function_names(template: str, document: Dict[str, Any]) -> Dict[str, tuple]:
    """``{FunctionName as written: (logical id, packaging)}`` for each named function."""
    resources = document.get("Resources") or {}
    named = {}
    for record in image_inventory.functions_in(template, document):
        name = ((resources.get(record.logical_id) or {}).get("Properties") or {}).get(
            "FunctionName"
        )
        if name is None:
            continue
        text = _sub_text(name)
        named[text if text is not None else json.dumps(name, sort_keys=True)] = (
            record.logical_id,
            record.packaging,
        )
    return named


def _package_type(packaging: str) -> str:
    """Lambda's ``PackageType``: inline code and a code location are both ``Zip``."""
    return "Image" if packaging == "image" else "Zip"


def replaced_named_functions(template: str) -> List[str]:
    """Functions replaced from a released version while keeping its fixed name.

    Changing a function's package type (a zip function becoming a container image)
    makes CloudFormation replace it, and it cannot replace a resource with a fixed
    name: the update fails with "CloudFormation cannot update a stack when a
    custom-named resource requires replacing" and rolls back. A function moved to a
    new logical id under the released name fails too, because the new resource is
    created before the old one is deleted and the name is still taken. A new name
    (an ``-img`` suffix, as the host gave its own functions that became images) is
    what lets either happen.
    """
    current = _function_names(template, image_inventory.load_template(template, REPO))
    found = []
    for ref, document in released_documents(template):
        for name, (logical_id, packaging) in _function_names(
            template, document
        ).items():
            if name not in current:
                continue
            now_id, now_packaging = current[name]
            if _package_type(now_packaging) != _package_type(packaging):
                found.append(
                    f"{now_id} keeps the FunctionName {name!r} that {logical_id} had "
                    f"at {ref}, as a {_package_type(packaging)} function rather than "
                    f"{_package_type(now_packaging)}"
                )
            elif now_id != logical_id:
                found.append(
                    f"{now_id} keeps the FunctionName {name!r} that {logical_id} had "
                    f"at {ref}, under a new logical id"
                )
    return sorted(set(found))


#: ``host_functions`` names -> the logical id an older host gave the function.
HOST_FUNCTION_LOGICAL_IDS = {
    "register-feature": "RegisterFeatureFunction",
    "register-feature-hooks": "RegisterFeatureHooksFunction",
    "apply-feature-config-preset": "ApplyFeatureConfigPresetFunction",
}


def called_host_functions(template: str, resources: Dict[str, Any]) -> Set[str]:
    """The host functions the UI deployer's code names, which it is granted."""
    import ast

    root = project_dir(template) if is_out_of_tree(template) else REPO
    label = stacks_entry(template)
    code = image_inventory.function_code_dir(
        label, resources["UiDeployerFunction"], root
    )
    assert code is not None, f"{template}: UiDeployerFunction names no code directory"
    called: Set[str] = set()
    for module in sorted(code.rglob("*.py")):
        if {"tests", "test"} & set(module.relative_to(code).parts):
            continue
        for node in ast.walk(ast.parse(module.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Constant)
                and node.value in HOST_FUNCTION_LOGICAL_IDS
            ):
                called.add(node.value)
    return called


FEATURES = feature_templates() + OUT_OF_TREE
WITH_FUNCTIONS = [
    t
    for t in FEATURES
    if any((b or {}).get("Type") in FUNCTION_TYPES for b in _resources(t).values())
    and t != "feature-platform/seller-entitlement-service/template.yaml"
]


# --------------------------------------------------------------------------- #
# The four exports this release changes
# --------------------------------------------------------------------------- #


def test_the_universe_is_not_empty():
    assert len(FEATURES) >= 7, FEATURES
    assert "feature-platform/pii-anonymizer/template.yaml" in WITH_FUNCTIONS


@pytest.mark.parametrize("template", FEATURES)
def test_no_extension_template_imports_an_export_this_release_changes(template):
    document = image_inventory.load_template(template, REPO)
    found = sorted(
        name
        for name in imports_in(document)
        if any(name.endswith(f"-{export}") for export in CHANGING_EXPORTS)
    )
    text = (REPO / template).read_text(encoding="utf-8")
    spelled = sorted({e for e in CHANGING_EXPORTS if f"-{e}" in text})
    assert not found and not spelled, (
        f"{template} imports {found or spelled}, whose value this release changes; "
        "while an extension imports it the host cannot be upgraded. Find the host "
        "function at run time instead (idp_common.cfn.host_functions)."
    )


def test_the_changing_exports_are_the_ones_the_host_preflight_names():
    preflight = _resources("template.yaml")["ImageBootstrapPreflight"]["Properties"]
    named = {
        _HOST_PREFIX.match(_sub_text(item) or "").group("x")
        for item in preflight["ExportsChangingThisRelease"]
    }
    # All four, DmnEngineFunctionArn included. It has no importer in this repository,
    # but a stack of a deployment's owner can import it, and CloudFormation would then
    # refuse the export's change only at the end of the update, after every function
    # was replaced; the preflight refuses at the start instead.
    assert named == set(CHANGING_EXPORTS), named


# --------------------------------------------------------------------------- #
# Transition compatibility: install on this release's host and the previous one's
# --------------------------------------------------------------------------- #


def test_the_previous_host_snapshot_matches_its_tag():
    tagged = tagged_host_exports(PREVIOUS_RELEASE)
    if tagged is None:
        pytest.skip(f"no v{PREVIOUS_RELEASE} tag in this clone; the snapshot is used")
    assert tagged == previous_host_exports(), (
        f"{PREVIOUS_HOST_EXPORTS.name} differs from v{PREVIOUS_RELEASE}'s templates; "
        "run python3 scripts/tests/test_feature_stack_host_contract.py --write"
    )


@pytest.mark.parametrize("template", FEATURES)
def test_every_import_is_exported_by_this_host_and_the_previous_one(template):
    document = image_inventory.load_template(template, REPO)
    current, previous = current_host_exports(), previous_host_exports()
    problems = []
    for name in imports_in(document):
        match = _IMPORT.match(name)
        if not match:
            problems.append(f"{name} is not an import of a host export")
            continue
        suffix = match.group("x")
        if suffix not in current:
            problems.append(f"{suffix} is not exported by this release's host")
        if suffix not in previous:
            problems.append(
                f"{suffix} is not exported by a {PREVIOUS_RELEASE} host, so the "
                "extension cannot be installed or updated there before the host is"
            )
    assert not problems, f"{template}: " + "; ".join(sorted(set(problems)))


# --------------------------------------------------------------------------- #
# The extension's own image bootstrap
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("template", WITH_FUNCTIONS)
def test_the_extension_copies_its_own_images_before_anything_pulls_one(template):
    resources = _resources(template)
    repository = _repository(resources)
    bootstrap = resources.get(BOOTSTRAP)
    assert bootstrap and bootstrap.get("Type") == BOOTSTRAP_TYPE, (
        f"{template} has no {BOOTSTRAP}; nothing would copy its images into "
        f"{repository} and the first function CloudFormation creates would fail"
    )
    props = bootstrap["Properties"]
    assert props["ServiceToken"] == {"!GetAtt": f"{BOOTSTRAP_FUNCTION}.Arn"}
    assert props["Mode"] == "copy"
    assert props["RepositoryUri"] == {"!GetAtt": f"{repository}.RepositoryUri"}
    assert props["Stacks"] == [stacks_entry(template)], (
        "the bootstrap must copy exactly this template's images"
    )
    assert props["SourceBucket"] == "<ARTIFACT_BUCKET_TOKEN>"
    assert props["ManifestKey"] == "<IMAGES_MANIFEST_KEY_TOKEN>"
    assert props["ManifestSha256"] == "<IMAGES_MANIFEST_SHA256_TOKEN>"
    assert int(props["ServiceTimeout"]) == 3600
    function = resources[BOOTSTRAP_FUNCTION]
    assert function["Properties"]["Code"] == {"ZipFile": "<IMAGE_BOOTSTRAP_CODE_TOKEN>"}
    users = _image_users(resources)
    assert users
    waiting = sorted(u for u in users if BOOTSTRAP not in _depends_on(resources[u]))
    assert not waiting, (
        f"{template}: {waiting} can be created before {BOOTSTRAP} has copied the "
        "images they pull; give each DependsOn: ImageBootstrap"
    )


@pytest.mark.parametrize("template", WITH_FUNCTIONS)
def test_the_bootstrap_role_reaches_only_this_stack(template):
    resources = _resources(template)
    repository = _repository(resources)
    statements = _statements(resources[BOOTSTRAP_ROLE])
    by_action: Dict[str, List[Dict[str, Any]]] = {}
    for statement in statements:
        if statement.get("Effect") != "Allow":
            continue
        for action in _as_list(statement.get("Action")):
            by_action.setdefault(action, []).append(statement)
    assert not [a for a in by_action if a.startswith("kms:")], (
        "pushing to a KMS-encrypted repository needs no KMS permission (measured)"
    )
    for action in [a for a in by_action if a.startswith("ecr:")]:
        for statement in by_action[action]:
            assert statement["Resource"] == {"!GetAtt": f"{repository}.Arn"}, (
                f"{action} must be granted on this stack's repository only"
            )
    (invoke,) = by_action["lambda:InvokeFunction"]
    condition = invoke.get("Condition", {}).get("StringEquals", {})
    assert condition.get("aws:ResourceTag/aws:cloudformation:stack-id") == {
        "!Ref": "AWS::StackId"
    }, "the continuation invoke is scoped by this stack's stack-id tag"
    assert (
        condition.get("aws:ResourceTag/aws:cloudformation:logical-id")
        == BOOTSTRAP_FUNCTION
    )
    (describe,) = by_action["cloudformation:DescribeStacks"]
    assert describe["Resource"] == {"!Ref": "AWS::StackId"}
    (read,) = by_action["s3:GetObject"]
    assert _sub_text(read["Resource"]).endswith(
        ":s3:::<ARTIFACT_BUCKET_TOKEN>/<PUBLIC_ARTIFACTS_PREFIX_TOKEN>/*/images/*"
    )
    allowed = set(by_action) - {
        "logs:CreateLogStream",
        "logs:PutLogEvents",
        "cloudformation:DescribeStacks",
        "s3:GetObject",
        "lambda:InvokeFunction",
        # Active tracing where the template traces every function.
        "xray:PutTraceSegments",
        "xray:PutTelemetryRecords",
    }
    assert all(a.startswith("ecr:") for a in allowed), sorted(allowed)


# --------------------------------------------------------------------------- #
# Run-time resolution of the host's functions
# --------------------------------------------------------------------------- #


def _ui_deployer_role(resources: Dict[str, Any]) -> Dict[str, Any]:
    function = resources["UiDeployerFunction"]
    role = _arg(function["Properties"]["Role"], "GetAtt")
    return resources[str(role).split(".")[0]]


@pytest.mark.parametrize("template", WITH_FUNCTIONS)
def test_the_ui_deployer_finds_the_host_functions_at_run_time(template):
    resources = _resources(template)
    statements = _statements(_ui_deployer_role(resources))
    invokes = [
        s
        for s in statements
        if s.get("Effect") == "Allow"
        and "lambda:InvokeFunction" in _as_list(s["Action"])
    ]
    assert len(invokes) == 2, invokes
    # Least privilege: exactly the host functions the deployer's code calls.
    called = called_host_functions(template, resources)
    assert "register-feature" in called, (
        f"{template}: the UI deployer names no host function it registers with"
    )
    fixed = sorted(_sub_text(r) for r in _as_list(invokes[0]["Resource"]))
    assert [r.rsplit(":function:", 1)[1] for r in fixed] == sorted(
        f"${{MainStackName}}-fp-{name}" for name in called
    ), (
        f"{template}: the deployer calls {sorted(called)}, and is granted {fixed}; "
        "grant exactly the functions it calls"
    )
    # An older host's generated names, only the three functions' by their tag.
    older = invokes[1]
    assert _sub_text(older["Resource"]).endswith(":function:${MainStackName}-*")
    assert sorted(
        _as_list(
            older["Condition"]["StringEquals"][
                "aws:ResourceTag/aws:cloudformation:logical-id"
            ]
        )
    ) == sorted(HOST_FUNCTION_LOGICAL_IDS[name] for name in called)
    # Only this host's feature platform stack: another host whose name starts with
    # this one's (IDP and IDP-WF) has functions with the same logical ids.
    assert (
        _sub_text(
            older["Condition"]["StringLike"][
                "aws:ResourceTag/aws:cloudformation:stack-name"
            ]
        )
        == "${MainStackName}-FeaturePlatformStack-*"
    )
    denies = [
        s
        for s in statements
        if s.get("Effect") == "Deny"
        and "lambda:InvokeFunction" in _as_list(s["Action"])
    ]
    assert any(
        (s.get("Condition") or {})
        .get("StringEquals", {})
        .get("aws:ResourceTag/idp:api-resolver")
        == "true"
        for s in denies
    ), "the host's API resolvers take their caller from the event: deny them"
    assert any(
        "cloudformation:ListExports" in _as_list(s["Action"]) for s in statements
    ), "an older host's functions are found through ListExports"
    environment = (
        resources["UiDeployerFunction"]["Properties"].get("Environment") or {}
    ).get("Variables") or {}
    stale = sorted(
        k for k in environment if k.endswith("_FUNCTION_ARN") and "HOOK" not in k
    )
    assert not stale, f"{template}: the deployer no longer reads {stale}"
    assert environment.get("MAIN_STACK_NAME") == {"!Ref": "MainStackName"}


@pytest.mark.parametrize("template", WITH_FUNCTIONS)
def test_the_ui_deployer_code_resolves_rather_than_reading_an_arn(template):
    resources = _resources(template)
    root = project_dir(template) if is_out_of_tree(template) else REPO
    code = image_inventory.function_code_dir(
        stacks_entry(template), resources["UiDeployerFunction"], root
    )
    assert code is not None, f"{template}: UiDeployerFunction names no code"
    handler = code / "handler.py"
    text = handler.read_text(encoding="utf-8")
    assert "host_functions" in text, (
        f"{handler} does not use idp_common.cfn.host_functions"
    )
    for env in (
        "REGISTER_FEATURE_FUNCTION_ARN",
        "REGISTER_FEATURE_HOOKS_FUNCTION_ARN",
        "APPLY_FEATURE_CONFIG_PRESET_FUNCTION_ARN",
    ):
        assert f'"{env}"' not in text, f"{handler} still reads {env}"


# --------------------------------------------------------------------------- #
# The data generator's AgentCore Runtime role
# --------------------------------------------------------------------------- #


def test_the_generator_runtime_role_pulls_its_container_with_ecr_actions_only():
    template = "feature-platform/idp-data-generator/template.yaml"
    resources = _resources(template)
    repository = _repository(resources)
    statements = _statements(resources["AgentCoreRuntimeExecutionRole"])
    ecr = {}
    for statement in statements:
        for action in _as_list(statement.get("Action")):
            if action.startswith("ecr:"):
                ecr[action] = statement
    # AgentCore validates the role against the digest-form ContainerUri with these
    # (measured with a copied image in a KMS-encrypted repository, no KMS grant).
    assert {
        "ecr:GetAuthorizationToken",
        "ecr:BatchGetImage",
        "ecr:GetDownloadUrlForLayer",
    } <= set(ecr)
    assert ecr["ecr:GetAuthorizationToken"]["Resource"] == "*"
    for action in ("ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"):
        assert ecr[action]["Resource"] == {"!GetAtt": f"{repository}.Arn"}
    writes = sorted(
        a
        for a in ecr
        if a.split(":", 1)[1].startswith(
            ("Put", "Upload", "Initiate", "Complete", "Delete", "BatchDelete")
        )
    )
    assert not writes, writes
    for statement in statements:
        if any(a.startswith("ecr:") for a in _as_list(statement.get("Action"))):
            assert not any(
                a.startswith("kms:") for a in _as_list(statement.get("Action"))
            ), "pulling from the KMS-encrypted repository needs no KMS grant"


# --------------------------------------------------------------------------- #
# The extension's upgrade neutraliser
# --------------------------------------------------------------------------- #

import feature_upgrade_neutraliser as fun  # noqa: E402

RENAMES = REPO / "terraform" / "translator" / "renames.yaml"


def _neutralise_entries() -> List[Dict[str, Any]]:
    import yaml

    data = yaml.safe_load(RENAMES.read_text(encoding="utf-8")) or {}
    return [e for e in data.get("neutralise") or [] if e.get("stack") is None]


def test_the_generated_neutraliser_blocks_are_current():
    assert fun.main(["--check"]) == 0, (
        "an extension template's neutraliser block is stale; run "
        "python3 scripts/feature_upgrade_neutraliser.py --write"
    )


def test_the_released_backers_snapshot_matches_the_tags():
    live = fun.released_backers()
    if live is None:
        pytest.skip("no release tags in this clone; the snapshot is used")
    assert live == fun.snapshot(), (
        "run python3 scripts/feature_upgrade_neutraliser.py --write-snapshot"
    )


_OWN = {"UpgradeNeutraliserFunction", "ImageBootstrapFunction"}


def test_no_target_is_the_neutralisers_own_or_the_image_bootstrap():
    """Every release from 0.7.0 declares both, and the bootstrap is a live zip function,
    which the neutraliser would read as an old copy and shim."""
    released = fun.released_backers() or fun.snapshot()
    assert not {d: sorted(_OWN & set(b)) for d, b in released.items() if _OWN & set(b)}
    for template in fun.extension_templates():
        assert not _OWN & set(fun.targets_for(template, released)), template


from git_revisions import GitError  # noqa: E402
from tag_repository import drop_object, tagged_repo  # noqa: E402

_ONE_BACKER = """\
Resources:
  BackerFunction:
    Type: AWS::Serverless::Function
  Registration:
    Type: Custom::RegisterFeature
    Properties:
      ServiceToken: !GetAtt BackerFunction.Arn
"""


def _backed_by(logical_id: str) -> str:
    return _ONE_BACKER.replace("BackerFunction", logical_id)


_SECOND_BACKER = """\
Resources:
  SecondFunction:
    Type: AWS::Lambda::Function
  Second:
    Type: AWS::CloudFormation::CustomResource
    Properties:
      ServiceToken: !GetAtt [SecondFunction, Arn]
"""


def test_released_backers_walks_every_supported_release_tag(tmp_path, monkeypatch):
    """The tag walk behind the snapshot, over a repository built here.

    ``test_the_released_backers_snapshot_matches_the_tags`` runs the same walk over
    this clone's own tags and skips without them, which a CI clone that fetches no
    tags does every time. This one owns its tags, so the walk is exercised, and
    checked, in every clone: which tags count as releases, in what order, and which
    templates under ``feature-platform/`` are read as extensions."""
    repo = tagged_repo(
        tmp_path,
        [
            # Older than SUPPORTED_FROM: its backer is not one an upgrade can meet.
            (["v0.5.15"], {"feature-platform/ext/template.yaml": _backed_by("TooOld")}),
            (["v0.5.16"], {"feature-platform/ext/template.yaml": _ONE_BACKER}),
            (
                ["v0.6.0", "v0.10.0"],
                {
                    # BackerFunction is gone here, and an upgrade from 0.5.16
                    # still meets it: the walk is a union over the releases. The
                    # ServiceToken here is the list form of GetAtt.
                    "feature-platform/ext/template.yaml": _SECOND_BACKER,
                    fun.HOST_TEMPLATE: _backed_by("HostFunction"),
                    fun.NOT_EXTENSIONS[0]: _backed_by("NotAnExtension"),
                    "feature-platform/ext/README.md": "not a template\n",
                },
            ),
            # Not a release tag: a pre-release is never what a stack runs.
            (
                ["v0.7.0-rc1"],
                {"feature-platform/ext/template.yaml": _backed_by("Unreleased")},
            ),
        ],
    )
    monkeypatch.setattr(fun, "REPO_ROOT", repo)

    # Numeric order, so v0.10.0 sorts after v0.6.0 rather than between 0.1 and 0.2.
    assert fun.released_tags() == ["v0.5.16", "v0.6.0", "v0.10.0"]
    assert fun.released_backers() == {
        "feature-platform/ext": ["BackerFunction", "SecondFunction"]
    }


def test_released_backers_is_none_without_release_tags(tmp_path, monkeypatch):
    repo = tagged_repo(
        tmp_path, [([], {"feature-platform/ext/template.yaml": _ONE_BACKER})]
    )
    monkeypatch.setattr(fun, "REPO_ROOT", repo)
    assert fun.released_tags() == []
    assert fun.released_backers() is None


def _two_releases(tmp_path: Path) -> Path:
    return tagged_repo(
        tmp_path,
        [
            (["v0.5.16"], {"feature-platform/ext/template.yaml": _ONE_BACKER}),
            (["v0.6.0"], {"feature-platform/ext/template.yaml": _SECOND_BACKER}),
        ],
    )


def test_released_backers_fails_on_a_tag_whose_commit_is_missing(tmp_path, monkeypatch):
    """A clone holding a tag but not its commit stops the walk (#2758).

    ``git ls-tree`` fails on such a tag, and read as an empty listing that release
    contributed no backer, so ``SecondFunction`` dropped out of the targets."""
    repo = _two_releases(tmp_path)
    drop_object(repo, "v0.6.0^{commit}")
    monkeypatch.setattr(fun, "REPO_ROOT", repo)
    assert fun.released_tags() == ["v0.5.16", "v0.6.0"]
    with pytest.raises(GitError, match=r"ls-tree .*v0\.6\.0"):
        fun.released_backers()


def test_released_backers_fails_on_a_template_whose_blob_is_missing(
    tmp_path, monkeypatch
):
    """A listed template the clone cannot read stops the walk too; an empty read
    would have parsed as a template with no resources."""
    repo = _two_releases(tmp_path)
    drop_object(repo, "v0.6.0:feature-platform/ext/template.yaml")
    monkeypatch.setattr(fun, "REPO_ROOT", repo)
    with pytest.raises(GitError, match=r"`git show v0\.6\.0:"):
        fun.released_backers()


def test_released_backers_reads_a_directory_name_git_would_quote(tmp_path, monkeypatch):
    """``ls-tree`` quotes a non-ASCII name unless ``-z`` is passed, and a quoted
    name never matched the template pattern, so the extension was skipped."""
    repo = tagged_repo(
        tmp_path,
        [(["v0.5.16"], {"feature-platform/caf\u00e9/template.yaml": _ONE_BACKER})],
    )
    monkeypatch.setattr(fun, "REPO_ROOT", repo)
    assert fun.released_backers() == {"feature-platform/caf\u00e9": ["BackerFunction"]}


def test_every_feature_neutralise_entry_is_a_target_of_its_templates_neutraliser():
    entries = _neutralise_entries()
    assert len(entries) >= 8, entries
    for entry in entries:
        template = entry["template"]
        old_template, _, function = entry["oldFunction"].partition("#")
        assert old_template == template, entry
        props = _resources(template)["UpgradeNeutraliser"]["Properties"]
        assert function in props["Targets"], (
            f"{template}: the old {function} serves {entry['from']}, whose Delete "
            "runs the previous release's code, but the neutraliser does not shim it"
        )


@pytest.mark.parametrize("template", WITH_FUNCTIONS)
def test_the_neutraliser_runs_last_and_finds_functions_by_the_stack_id_tag(template):
    resources = _resources(template)
    neutraliser = resources["UpgradeNeutraliser"]
    assert neutraliser["Type"] == "Custom::IdpUpgradeNeutraliser"
    props = neutraliser["Properties"]
    assert props["ServiceToken"] == {"!GetAtt": "UpgradeNeutraliserFunction.Arn"}
    assert props["FindFunctionsBy"] == "stack-id-tag"
    assert props["PassDeleteLogicalIds"] == []
    assert props["ReleaseVersion"] == "<FEATURE_VERSION_TOKEN>"
    ordered = set(_depends_on(neutraliser))
    for item in props.get("OrderAfter") or []:
        branches = _arg(item, "If")
        ordered.add(_arg(branches[1], "Ref"))
    # Its own function, role and log group come first through ServiceToken; the
    # renamed custom resources come after it.
    document = image_inventory.load_template(template, REPO)
    # A custom resource the neutraliser itself needs cannot wait for it, and the
    # generator records each one; the record must be exactly what it computes, so a
    # wait that is merely missing still fails below.
    recorded = set(
        ((neutraliser.get("Metadata") or {}).get("IdpUpgradeNeutraliser") or {}).get(
            "CreatedBeforeIt"
        )
        or []
    )
    assert recorded == set(fun.created_before_it(document)), (
        f"{template}: CreatedBeforeIt records {sorted(recorded)}, and the custom "
        f"resources the neutraliser needs are {fun.created_before_it(document)}; "
        "run python3 scripts/feature_upgrade_neutraliser.py --write"
    )
    # And it may name only the image bootstrap: any other custom resource created
    # before the neutraliser would act before the previous release's Deletes are
    # made harmless. The generator refuses that; this catches a hand-edited record.
    assert recorded <= fun.NEUTRALISER_OWN_PREREQUISITES, (
        f"{template}: CreatedBeforeIt names {sorted(recorded)}; only "
        f"{sorted(fun.NEUTRALISER_OWN_PREREQUISITES)} may be created before the "
        "neutraliser. Stop its function depending on the others (a value under "
        "Globals.Function reaches it too)"
    )
    renamed = renamed_custom_resources(template) - recorded
    waiting = {n for n, b in resources.items() if fun.waits_for(b)}
    if is_out_of_tree(template):
        # Its renames are not recorded here: one new since a released version must
        # wait, and one renamed in an earlier release may still. Only a custom
        # resource waits, or the ordering below would close a cycle.
        assert renamed <= waiting <= custom_resources(document), (
            f"{template}: the custom resources new since its released versions, "
            f"{sorted(renamed)}, must wait for the neutraliser, and only custom "
            f"resources may; waiting are {sorted(waiting)}"
        )
        renamed = waiting
    assert (renamed or is_out_of_tree(template)) and waiting == renamed, (
        f"{template}: the renamed custom resources {sorted(renamed)} must wait for "
        f"the neutraliser, so a failure rolls back before they re-register; "
        f"waiting are {sorted(waiting)}"
    )
    others = (
        set(resources)
        - set(fun.NEUTRALISER_RESOURCES)
        - fun.after_neutraliser(resources, document.get("Globals"))
    )
    assert ordered == others, (
        f"{template}: the neutraliser must wait for every other resource; missing "
        f"{sorted(others - ordered)}, unknown {sorted(ordered - others)}"
    )
    function = resources["UpgradeNeutraliserFunction"]
    assert function["Metadata"]["IdpImage"]["source"] == (
        fun.OUT_OF_TREE_NEUTRALISER_SOURCE
        if is_out_of_tree(template)
        else fun.NEUTRALISER_SOURCE
    )
    assert BOOTSTRAP in _depends_on(function)


@pytest.mark.parametrize("template", WITH_FUNCTIONS)
def test_the_neutraliser_may_change_only_this_stacks_target_functions(template):
    resources = _resources(template)
    targets = resources["UpgradeNeutraliser"]["Properties"]["Targets"]
    statements = _statements(resources["UpgradeNeutraliserRole"])
    changing = [
        s
        for s in statements
        if s.get("Effect") == "Allow"
        and "lambda:UpdateFunctionConfiguration" in _as_list(s["Action"])
    ]
    assert len(changing) == 1
    condition = changing[0]["Condition"]["StringEquals"]
    assert condition["aws:ResourceTag/aws:cloudformation:stack-id"] == {
        "!Ref": "AWS::StackId"
    }
    assert condition["aws:ResourceTag/aws:cloudformation:logical-id"] == targets
    assert set(_as_list(changing[0]["Action"])) == {
        "lambda:GetFunctionConfiguration",
        "lambda:GetFunctionCodeSigningConfig",
        "lambda:UpdateFunctionConfiguration",
        "lambda:InvokeFunction",
    }
    for statement in statements:
        if statement.get("Effect") != "Allow":
            continue
        for action in _as_list(statement["Action"]):
            if action.startswith("lambda:") and statement is not changing[0]:
                assert "function:" not in str(statement["Resource"]), (
                    action,
                    statement,
                )
            assert not action.startswith(("kms:", "iam:", "s3:")), action


# --------------------------------------------------------------------------- #
# Regenerating the snapshot
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# Host values: the Parameter Store set every host publishes for its extensions
# --------------------------------------------------------------------------- #

sys.path.insert(0, str(REPO / "lib" / "idp_feature_sdk"))
from idp_feature_sdk import host_values  # noqa: E402

_HOST_VALUE_NAME = re.compile(
    r"^/idp/\$\{(?:MainStackName|StackName|AWS::StackName)\}/(?P<x>[A-Za-z0-9]+)$"
)
ROOT_HOST_VALUES = (
    "ApplicationWebUrl",
    "HostVersion",
    "HttpApiFieldFunctionMapParameterName",
)


def host_value_parameters(read) -> Dict[str, Dict[str, Any]]:
    """``{name: {"template", "logical_id", "body"}}`` of every ``/idp/<host>/<name>``
    parameter in the host tree ``read`` reads (the root and its nested stacks)."""
    found: Dict[str, Dict[str, Any]] = {}
    root = read("template.yaml")
    templates = ["template.yaml"]
    for body in (root.get("Resources") or {}).values():
        if (body or {}).get("Type") != "AWS::CloudFormation::Stack":
            continue
        url = str(((body or {}).get("Properties") or {}).get("TemplateURL") or "")
        match = re.match(r"^\./(.+?)/\.aws-sam/packaged\.ya?ml$", url)
        if match:
            templates.append(f"{match.group(1)}/template.yaml")
    for template in templates:
        for logical_id, body in (read(template).get("Resources") or {}).items():
            if (body or {}).get("Type") != "AWS::SSM::Parameter":
                continue
            name = _sub_text(((body or {}).get("Properties") or {}).get("Name"))
            match = _HOST_VALUE_NAME.match(name or "")
            if match:
                assert match.group("x") not in found, f"{match.group('x')} twice"
                found[match.group("x")] = {
                    "template": template,
                    "logical_id": logical_id,
                    "body": body,
                }
    return found


def current_host_values() -> Dict[str, Dict[str, Any]]:
    return host_value_parameters(lambda path: image_inventory.load_template(path, REPO))


def tagged_host_values(release: str) -> Optional[Set[str]]:
    """The host-value names at ``v<release>``, or None in a clone without the tag."""

    def read(path: str) -> Dict[str, Any]:
        text = subprocess.run(
            ["git", "-C", str(REPO), "show", f"v{release}:{path}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return image_inventory.load_text(text)

    try:
        return set(host_value_parameters(read)) - set(host_values.CONTRACT_NAMES)
    except subprocess.CalledProcessError:
        return None


def tagged_contract_names(release: str) -> Optional[Set[str]]:
    """The names under ``/idp/<host>/`` at ``v<release>`` that are not host values
    (``ContractVersion``, the client values, ...), or None without the tag."""

    def read(path: str) -> Dict[str, Any]:
        text = subprocess.run(
            ["git", "-C", str(REPO), "show", f"v{release}:{path}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return image_inventory.load_text(text)

    try:
        published = set(host_value_parameters(read))
    except subprocess.CalledProcessError:
        return None
    values = tagged_host_values(release)
    return None if values is None else published - values


def previous_contract_names() -> Set[str]:
    data = json.loads(PREVIOUS_HOST_EXPORTS.read_text(encoding="utf-8"))
    assert data["release"] == PREVIOUS_RELEASE
    return set(data["contractNames"])


def previous_host_values() -> Set[str]:
    data = json.loads(PREVIOUS_HOST_EXPORTS.read_text(encoding="utf-8"))
    assert data["release"] == PREVIOUS_RELEASE
    return set(data["hostValues"])


def test_the_host_publishes_exactly_the_contract():
    published = set(current_host_values())
    expected = set(host_values.HOST_VALUE_NAMES) | set(host_values.CONTRACT_NAMES)
    assert published == expected, (
        f"missing {sorted(expected - published)}, not in the contract "
        f"{sorted(published - expected)}; the contract is "
        "idp_feature_sdk.host_values.HOST_VALUE_NAMES"
    )


def test_the_host_publishes_the_contract_version_the_sdk_reads():
    body = current_host_values()[host_values.CONTRACT_VERSION_NAME]["body"]
    assert str(body["Properties"]["Value"]) == host_values.CONTRACT_VERSION
    # Unconditional within the Feature Platform stack: an installer reads its
    # presence as "this host publishes the set".
    assert "Condition" not in body


def test_the_host_publishes_what_deployed_it():
    """``HostDeploymentTool`` is the template parameter the translator fixes to
    ``terraform`` (``TERRAFORM_FIXED_PARAMETERS``), so a CloudFormation stack
    publishes ``cloudformation`` and the Terraform module ``terraform``."""
    entry = current_host_values()[host_values.DEPLOYMENT_TOOL_NAME]
    assert entry["template"] == HOST_TEMPLATE
    assert "Condition" not in entry["body"]
    assert entry["body"]["Properties"]["Value"] in (
        {"Ref": "HostDeploymentTool"},
        {"!Ref": "HostDeploymentTool"},
    )
    parameter = image_inventory.load_template(HOST_TEMPLATE, REPO)["Parameters"][
        "HostDeploymentTool"
    ]
    assert parameter["Default"] == "cloudformation"
    assert sorted(parameter["AllowedValues"]) == sorted(host_values.DEPLOYMENT_TOOLS)


def test_the_host_publishes_where_its_runner_keeps_extension_state():
    """``idp-feature-cli deploy --terraform --terraform-state runner`` reads the
    runner's bucket from it (#2888): the runner's own bucket, published exactly
    when the runner exists, as the runner's environment names it."""
    entry = current_host_values()[host_values.RUNNER_STATE_BUCKET_NAME]
    assert entry["template"] == HOST_TEMPLATE
    assert entry["body"]["Condition"] == "IsExtensionTerraformRunner"
    assert entry["body"]["Properties"]["Value"] in (
        {"Ref": "ExtensionTerraformStateBucket"},
        {"!Ref": "ExtensionTerraformStateBucket"},
    )
    resources = image_inventory.load_template(HOST_TEMPLATE, REPO)["Resources"]
    assert resources["ExtensionTerraformStateBucket"]["Condition"] == (
        "IsExtensionTerraformRunner"
    )


def _env(variables: Any, name: str) -> Any:
    """``name`` from a Lambda's ``Variables`` map or a task's ``Environment`` list."""
    if isinstance(variables, dict):
        return variables[name]
    return next(v["Value"] for v in variables if v["Name"] == name)


def test_the_configuration_and_the_cli_apply_the_runners_boundary():
    """The extension Terraform runner (removed in 0.7.1) put the host's
    PermissionsBoundaryArn, else ExtensionRoleBoundaryPolicy, on every role an
    extension created. ``--terraform-state runner`` reads the boundary from
    ``/idp/<host>/ExtensionTerraformPermissionsBoundaryArn`` and the generated
    configuration gets it from the configuration Lambda's environment; a value
    that differs from the runner's on either path plans the boundary's removal
    from the roles the runner made."""
    resources = image_inventory.load_template(HOST_TEMPLATE, REPO)["Resources"]
    entry = current_host_values()[host_values.RUNNER_PERMISSIONS_BOUNDARY_NAME]
    assert entry["template"] == HOST_TEMPLATE
    assert entry["body"]["Condition"] == "IsExtensionTerraformRunner"
    published = entry["body"]["Properties"]["Value"]
    branches = published.get("Fn::If") or published.get("!If")
    assert branches is not None, published
    assert branches[0] == "HasPermissionsBoundary"
    assert branches[1] in (
        {"Ref": "PermissionsBoundaryArn"},
        {"!Ref": "PermissionsBoundaryArn"},
    )
    assert branches[2] in (
        {"Ref": "ExtensionRoleBoundaryPolicy"},
        {"!Ref": "ExtensionRoleBoundaryPolicy"},
    )
    lambda_value = _env(
        resources["ExtensionTerraformFunction"]["Properties"]["Environment"][
            "Variables"
        ],
        "PERMISSIONS_BOUNDARY_ARN",
    )
    branches = lambda_value.get("Fn::If") or lambda_value.get("!If")
    assert branches is not None, lambda_value
    assert branches[0] == "IsExtensionTerraformRunner"
    assert branches[1] == published


def test_register_feature_knows_what_deployed_the_host():
    """registerFeature accepts a Terraform install's service principals only on a
    Terraform host, which it reads from ``HOST_DEPLOYMENT_TOOL``. That must be the
    parameter the translator fixes, so the host's module sets ``terraform`` and a
    CloudFormation stack keeps the ``cloudformation`` default."""
    template = image_inventory.load_template(HOST_TEMPLATE, REPO)
    variables = template["Resources"]["RegisterFeatureFunction"]["Properties"][
        "Environment"
    ]["Variables"]
    assert variables["HOST_DEPLOYMENT_TOOL"] in (
        {"Ref": "HostDeploymentTool"},
        {"!Ref": "HostDeploymentTool"},
    )
    # A Terraform install's deployment must be <MainStackName>-feature-<featureId>,
    # the name the extensions' InvokeHostResolvers grant builds the function's from.
    assert variables["MAIN_STACK_NAME"] in (
        {"Ref": "MainStackName"},
        {"!Ref": "MainStackName"},
    )
    translator = REPO / "terraform" / "translator"
    if str(translator) not in sys.path:
        sys.path.insert(0, str(translator))
    from idp_tf.expand import fix_parameters, load_template

    fixed = fix_parameters(load_template(REPO / HOST_TEMPLATE))
    assert (
        fixed["Resources"]["RegisterFeatureFunction"]["Properties"]["Environment"][
            "Variables"
        ]["HOST_DEPLOYMENT_TOOL"]
        == "terraform"
    )


def test_the_extension_pages_read_modules_where_the_catalog_publishes_them():
    """The catalog's OSS entries are under ``<prefix>/extensions/<id>`` with the
    version-free publish prefix (``publish.py``'s ``artifactPrefix``), so that is
    the prefix the feature platform stack checks a module's location against;
    the versioned ``<ARTIFACT_PREFIX_TOKEN>`` would refuse every extension."""
    root = image_inventory.load_template("template.yaml", REPO)
    parameters = root["Resources"]["FeaturePlatformStack"]["Properties"]["Parameters"]
    assert parameters["ArtifactBucketName"] == "<ARTIFACT_BUCKET_TOKEN>"
    assert parameters["ArtifactPrefix"] == "<PUBLIC_ARTIFACTS_PREFIX_TOKEN>"
    publish = (REPO / "lib/idp_sdk/idp_sdk/_core/publish.py").read_text()
    assert '"<PUBLIC_ARTIFACTS_PREFIX_TOKEN>": self.prefix,' in publish
    assert '"artifactPrefix": f"{self.prefix}/extensions/' in publish


@pytest.mark.parametrize("name", sorted(host_values.HOST_VALUE_NAMES))
def test_each_host_value_is_a_plain_standard_string(name):
    properties = current_host_values()[name]["body"]["Properties"]
    assert properties["Type"] == "String", "no host value is a secret"
    assert properties.get("Tier", "Standard") == "Standard"


@pytest.mark.parametrize(
    "name", sorted(set(host_values.HOST_VALUE_NAMES) - set(ROOT_HOST_VALUES))
)
def test_a_host_value_with_an_export_has_the_exports_value_and_condition(name):
    """The parameter and the export it replaces carry the same value under the same
    condition, so an extension reads the same thing whichever source it is given."""
    entry = current_host_values()[name]
    assert entry["template"] in (HOST_TEMPLATE, WORKFLOWS_TEMPLATE)
    outputs = image_inventory.load_template(entry["template"], REPO)["Outputs"]
    (output,) = [
        body
        for body in outputs.values()
        if _sub_text(((body or {}).get("Export") or {}).get("Name"))
        in (f"${{MainStackName}}-{name}", f"${{StackName}}-{name}")
    ]
    assert entry["body"]["Properties"]["Value"] == output["Value"]
    assert entry["body"].get("Condition") == output.get("Condition")


@pytest.mark.parametrize("name", ROOT_HOST_VALUES)
def test_the_root_host_values_exist_with_the_feature_platform(name):
    entry = current_host_values()[name]
    assert entry["template"] == "template.yaml"
    assert entry["body"].get("Condition") == "IsFeaturePlatformEnabled"


def test_the_web_url_host_value_is_the_web_url_output():
    root = image_inventory.load_template("template.yaml", REPO)
    value = current_host_values()["ApplicationWebUrl"]["body"]["Properties"]["Value"]
    assert value == root["Outputs"]["ApplicationWebURL"]["Value"]


def test_the_host_version_host_value_is_the_stamped_release():
    value = current_host_values()["HostVersion"]["body"]["Properties"]["Value"]
    assert value == "<VERSION>"


def test_the_headless_transform_removes_the_root_host_values():
    from idp_sdk._core import template_transform

    removed = template_transform.HeadlessTemplateTransformer.__new__(
        template_transform.HeadlessTemplateTransformer
    )
    template_transform.HeadlessTemplateTransformer.__init__(removed)
    for name in ROOT_HOST_VALUES:
        logical_id = current_host_values()[name]["logical_id"]
        assert logical_id in removed.feature_platform_resources, logical_id


def test_the_previous_host_values_snapshot_matches_its_tag():
    tagged = tagged_host_values(PREVIOUS_RELEASE)
    if tagged is None:
        pytest.skip(f"no v{PREVIOUS_RELEASE} tag in this clone; the snapshot is used")
    assert tagged_contract_names(PREVIOUS_RELEASE) == previous_contract_names(), (
        f"{PREVIOUS_HOST_EXPORTS.name} differs from v{PREVIOUS_RELEASE}'s templates; "
        "run python3 scripts/tests/test_feature_stack_host_contract.py --write"
    )
    assert tagged == previous_host_values(), (
        f"{PREVIOUS_HOST_EXPORTS.name} differs from v{PREVIOUS_RELEASE}'s templates; "
        "run python3 scripts/tests/test_feature_stack_host_contract.py --write"
    )


def test_the_host_values_are_append_only_against_the_previous_release():
    """No host value the previous release published is gone or renamed.

    CloudFormation refuses to delete an export another stack imports, and does not
    refuse deleting a parameter an extension reads: this is what stands in for
    that. The comparison is with what the previous release published, so it binds
    only while that is not empty, which
    ``test_the_previous_release_published_host_values`` holds; the contract's other
    names are compared in
    ``test_the_contract_names_are_append_only_against_the_previous_release``.
    """
    gone = sorted(previous_host_values() - set(host_values.HOST_VALUE_NAMES))
    assert not gone, (
        f"{gone} were published by {PREVIOUS_RELEASE} and are not now; host values "
        "are append-only within contract version "
        f"{host_values.CONTRACT_VERSION}"
    )


def test_the_contract_names_are_append_only_against_the_previous_release():
    """No other name the previous release published under ``/idp/<host>/`` is gone:
    ``ContractVersion``, ``ContractRevision`` and the client values ``idp-cli`` and
    the SDK read (``idp_feature_sdk.host_values.CLIENT_VALUE_NAMES``) follow the same
    rule as the host values, and a client of that release reads them."""
    gone = sorted(previous_contract_names() - set(current_host_values()))
    assert not gone, (
        f"{gone} were published by {PREVIOUS_RELEASE} and are not now; the names "
        "under /idp/<host>/ are append-only within contract version "
        f"{host_values.CONTRACT_VERSION}"
    )


def test_the_previous_release_published_host_values():
    """The append-only check above is vacuous against a release that published no
    host value, as 0.6.18 did; every release from 0.7.0 publishes them."""
    assert previous_host_values(), (
        f"{PREVIOUS_HOST_EXPORTS.name} lists no host value for {PREVIOUS_RELEASE}, so "
        "the append-only check compares against nothing"
    )


def test_the_previous_release_is_the_newest_release_tag():
    """``PREVIOUS_RELEASE`` and its snapshot are the newest release tag (#2962).

    The CHANGELOG is what ``PREVIOUS_RELEASE`` is read from; a release tag that is
    newer means the CHANGELOG or the snapshot was not moved on with it, and every
    comparison in this file would be against an older host than the one an
    extension of this release meets. The release this checkout builds is left out,
    so the check reads the same at a release tag. Regenerate the snapshot with
    ``python3 scripts/tests/test_feature_stack_host_contract.py --write``, which
    ``make release`` runs when it starts the next cycle.
    """
    building = release_history.building_version(REPO)
    tags = [t[1:] for t in fun.released_tags() if t[1:] != building]
    if not tags:
        message = "no release tags in this clone; fetch them (git fetch --tags)"
        if IN_CI and not OUT_OF_TREE:
            pytest.fail(
                f"{message}. This CI job must clone with full history and tags."
            )
        pytest.skip(message)
    newest = tags[-1]
    assert PREVIOUS_RELEASE == newest, (
        f"the newest release tag is v{newest} and CHANGELOG.md's newest released "
        f"section is {PREVIOUS_RELEASE}"
    )
    recorded = json.loads(PREVIOUS_HOST_EXPORTS.read_text(encoding="utf-8"))["release"]
    assert recorded == newest, (
        f"{PREVIOUS_HOST_EXPORTS.name} is for {recorded}, not v{newest}; run "
        "python3 scripts/tests/test_feature_stack_host_contract.py --write"
    )


@pytest.mark.parametrize("template", FEATURES)
def test_every_extension_template_reads_host_values_through_the_contract(template):
    document = host_values.load_template(REPO / template)
    problems = host_values.template_problems(document)
    assert not problems, f"{template}: " + "; ".join(problems)


_SSM_HOST_VALUE = re.compile(
    r"^\{\{resolve:ssm:/idp/\$\{MainStackName\}/[A-Za-z0-9]+\}\}$"
)


def import_nodes_outside_a_pair(document: Dict[str, Any]) -> List[str]:
    """The ``Fn::ImportValue`` / ``!ImportValue`` nodes of a parsed template that
    are not the export branch of a host-value pair.

    A pair is ``!If [HostValuesFromSsm, !Sub '{{resolve:ssm:/idp/${MainStackName}/
    <Name>}}', {Fn::ImportValue: ...}]``. Counted on the parsed document, so the
    words "Fn::ImportValue" in a description or a comment are not an import, and
    either spelling of a real one is.
    """
    paired: Set[int] = set()
    for node in _walk(document):
        branches = _arg(node, "If")
        if not (isinstance(branches, list) and len(branches) == 3):
            continue
        condition, ssm, export = branches
        text = _sub_text(ssm)
        if (
            condition == "HostValuesFromSsm"
            and text is not None
            and _SSM_HOST_VALUE.match(text)
            and _arg(export, "ImportValue") is not None
        ):
            paired.add(id(export))
    found = []
    for node in _walk(document):
        argument = _arg(node, "ImportValue")
        if argument is not None and id(node) not in paired:
            text = _sub_text(argument)
            found.append(text if text is not None else json.dumps(argument))
    return found


@pytest.mark.parametrize("template", FEATURES)
def test_no_extension_template_imports_a_host_export_outside_a_pair(template):
    """Every host import is the export branch of a host-value pair."""
    document = image_inventory.load_template(template, REPO)
    unpaired = import_nodes_outside_a_pair(document)
    assert not unpaired, (
        f"{template}: these Fn::ImportValue are not in a HostValuesFromSsm pair: "
        f"{unpaired}"
    )
    # The same imports counted on the raw text, in key or tag position and outside
    # comments, so a spelling the parser mis-models cannot hide one from both.
    parsed = sum(1 for node in _walk(document) if _arg(node, "ImportValue") is not None)
    written = len(_WRITTEN_IMPORT.findall(_without_comments(template_path(template))))
    assert parsed == written, (
        f"{template}: {written} host imports written, {parsed} parsed; the parser "
        "and the text disagree, so the pair check above cannot be trusted"
    )


#: ``Fn::ImportValue`` as a mapping key (quoted or not) or ``!ImportValue`` as a tag.
_WRITTEN_IMPORT = re.compile(r"""(?:['"]?Fn::ImportValue['"]?\s*:|!ImportValue\b)""")


def _without_comments(path: Path) -> str:
    """The template's text with each comment removed, from a ``#`` that starts a
    line or follows whitespace outside quotes (YAML's rule) to the end of the line."""
    kept = []
    for line in path.read_text(encoding="utf-8").splitlines():
        quote = None
        for at, char in enumerate(line):
            if quote:
                quote = None if char == quote else quote
            elif char in "'\"":
                quote = char
            elif char == "#" and (at == 0 or line[at - 1].isspace()):
                line = line[:at]
                break
        kept.append(line)
    return "\n".join(kept)


def template_path(template: str) -> Path:
    return REPO / template


def test_a_feature_with_functions_registers_the_values_it_reads():
    for template in WITH_FUNCTIONS:
        document = host_values.load_template(REPO / template)
        registered = host_values.registered_host_values(document)
        assert list(registered) == ["RegisterFeatureResourceG2"], template


#: Whether this is a CI run. Both platforms set ``CI``; the platform-specific
#: names are recognised too. Same rule as ``IN_CI`` in
#: ``test_ui_test_discovery.py``.
IN_CI = bool(os.getenv("CI") or os.getenv("GITLAB_CI") or os.getenv("GITHUB_ACTIONS"))


def require_release_tags() -> None:
    """Stop when this clone has no release tags: skip off CI, fail in CI (#2820).

    The name check below reads each bundled extension's released versions from the
    release tags, and with none it compares nothing and passes, which reads exactly
    like a pass on the evidence. Every CI job of this repository that runs it clones
    the full history with tags (``fetch-depth: 0`` on GitHub, ``GIT_DEPTH: 0`` and
    ``--tags`` on GitLab's ``coverage_trees``, held by
    ``test_the_two_ci_jobs_running_this_suite_clone_the_release_tags``), so there a
    tagless clone is a broken checkout, not an input to accept. An extension
    repository's run (``IDP_EXTENSION_CONTRACT_TEMPLATES`` set) checks its own
    templates against its own refs and is not held to this checkout's tags.
    """
    if fun.released_tags():
        return
    message = (
        "no release tags in this clone, so the FunctionName check has no released "
        "version to compare against; fetch them (git fetch --tags) to run it"
    )
    if IN_CI and not OUT_OF_TREE:
        pytest.fail(f"{message}. This CI job must clone with full history and tags.")
    pytest.skip(message)


@pytest.mark.parametrize("template", FEATURES)
def test_a_function_that_changes_package_type_takes_a_new_name(template):
    if not is_out_of_tree(template):
        require_release_tags()
    found = replaced_named_functions(template)
    assert not found, (
        f"{template}: CloudFormation cannot replace a function with a fixed name, and "
        "a change of package type or logical id replaces it; give each a new "
        f"FunctionName (an -img suffix, say): {found}"
    )


@pytest.mark.parametrize("template", FEATURES)
def test_the_template_has_no_dependency_cycle_once_sam_expands_it(template):
    """The backstop for an edge SAM adds that the neutraliser's ordering does not
    model: CloudFormation would refuse the expanded template outright."""
    import sam_cycles  # noqa: PLC0415

    found = sam_cycles.template_cycles(REPO / template)
    assert not found, (
        f"{template}: once SAM expands it, these resources depend on each other in a "
        f"circle, which CloudFormation refuses: {found}"
    )


def test_this_clone_has_the_release_tags_the_name_check_reads():
    """In a clone without tags the check above would compare nothing."""
    require_release_tags()
    assert any(released_documents(t) for t in feature_templates())


@pytest.mark.parametrize("in_ci", [True, False])
@pytest.mark.parametrize("out_of_tree", [[], ["/elsewhere/template.yaml"]])
def test_a_tagless_clone_fails_the_name_check_only_in_this_repositorys_ci(
    monkeypatch, in_ci, out_of_tree
):
    monkeypatch.setattr(fun, "released_tags", lambda: [])
    monkeypatch.setitem(globals(), "IN_CI", in_ci)
    monkeypatch.setitem(globals(), "OUT_OF_TREE", out_of_tree)
    fails = in_ci and not out_of_tree
    expected = pytest.fail.Exception if fails else pytest.skip.Exception
    # Both outcomes are caught and the one that happened is asserted: a skip raised
    # inside pytest.raises(fail) would pass straight through and record this test as
    # skipped, which is the silent outcome this guard exists to prevent.
    with pytest.raises(
        (pytest.fail.Exception, pytest.skip.Exception), match="no release tags"
    ) as raised:
        require_release_tags()
    assert raised.type is expected, raised.type


def test_a_tagged_clone_runs_the_name_check(monkeypatch):
    monkeypatch.setattr(fun, "released_tags", lambda: ["v0.6.18"])
    monkeypatch.setitem(globals(), "IN_CI", True)
    monkeypatch.setitem(globals(), "OUT_OF_TREE", [])
    require_release_tags()


def _gitlab_job(name: str) -> Dict[str, Any]:
    import yaml  # noqa: PLC0415

    text = (REPO / ".gitlab-ci.yml").read_text(encoding="utf-8")
    return yaml.safe_load(text)[name]


def test_the_two_ci_jobs_running_this_suite_clone_the_release_tags():
    """The jobs that run the ``scripts`` suite clone with full history and tags.

    GitLab's ``coverage_trees`` runs it under ``make coverage-all-cicd`` and GitHub's
    ``scripts_coverage`` does on GitHub. A shallow GitLab clone fetches no release
    tag, and the name check then compared nothing (#2820); ``require_release_tags``
    now fails there instead, so these two settings are what keep it green.
    """
    import yaml  # noqa: PLC0415

    variables = _gitlab_job("coverage_trees").get("variables") or {}
    assert str(variables.get("GIT_DEPTH")) == "0", variables
    flags = str(variables.get("GIT_FETCH_EXTRA_FLAGS", "")).split()
    assert "--tags" in flags, variables

    workflow = yaml.safe_load(
        (REPO / ".github" / "workflows" / "developer-tests.yml").read_text(
            encoding="utf-8"
        )
    )
    steps = workflow["jobs"]["scripts_coverage"]["steps"]
    checkouts = [
        s for s in steps if str(s.get("uses", "")).startswith("actions/checkout")
    ]
    assert checkouts and all(
        (s.get("with") or {}).get("fetch-depth") == 0 for s in checkouts
    ), checkouts


def _write() -> int:
    tagged = tagged_host_exports(PREVIOUS_RELEASE)
    tagged_values = tagged_host_values(PREVIOUS_RELEASE)
    tagged_names = tagged_contract_names(PREVIOUS_RELEASE)
    if tagged is None or tagged_values is None or tagged_names is None:
        print(f"no v{PREVIOUS_RELEASE} tag; fetch the tags first", file=sys.stderr)
        return 1
    PREVIOUS_HOST_EXPORTS.write_text(
        json.dumps(
            {
                "release": PREVIOUS_RELEASE,
                "source": (
                    "the export names (after the host stack's name) of the root "
                    "template and every stack it nests at the release's git tag; "
                    "regenerate with python3 "
                    "scripts/tests/test_feature_stack_host_contract.py --write"
                ),
                "exports": sorted(tagged),
                "hostValues": sorted(tagged_values),
                "contractNames": sorted(tagged_names),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {len(tagged)} exports to {PREVIOUS_HOST_EXPORTS}")
    return 0


if __name__ == "__main__":
    sys.exit(_write() if "--write" in sys.argv else 0)
