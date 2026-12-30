# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Which old functions the upgrade neutraliser shims, derived from the templates.

An upgrade from a release that packaged its functions as zip files replaces every
function, so every custom resource gets a new logical id (the ``G2`` renames in
``terraform/translator/renames.yaml``) or is removed. CloudFormation then sends the
**old** custom resource a Delete during cleanup, and that Delete runs the **old
release's** code, which for many resources destroys the state the renamed successor
has just adopted. The neutraliser (``UpgradeNeutraliser`` in ``template.yaml``,
``src/lambda/upgrade_neutraliser``) stops those Deletes by attaching a shim to each
old function that backs one. This module computes which functions those are.

The universe is every custom resource of every supported source release
(``SUPPORTED_FROM`` through the latest release tag), in the root template and every
stack it nests, read from the release's tagged source templates. A ``ServiceToken``
is resolved to the function behind it, through ``Fn::If`` branches and through a
nested stack's parameter to a function in its parent (``UpdateSchemaConfig`` in the
pattern stack is served by the root's ``UpdateConfigurationFunction``). Each custom
resource is then classified against the current templates:

``renamed``
    ``renames.yaml`` names it as the ``from`` of a ``forget_old`` entry.
``removed``
    the current templates no longer declare it.
``token-changes``
    the current templates still declare it, but its backing function is now an
    image, so the update would change its ``ServiceToken``, which CloudFormation
    refuses. The rename work owns making it ``renamed``; the neutraliser covers it
    either way, so the target list does not change when that lands.
``kept``
    in every release that declares it, its backing functions are the current ones
    with the package type each has now (a zip function still a zip, or an image
    function, as every one is from 0.7.0, still an image), so the update keeps its
    ``ServiceToken`` and it receives no Delete. A resource that is kept in some
    releases and not others is ``token-changes``, and only the backers of the
    releases that change it are targets.

Every backing function of a custom resource in the first three classes is a
**target**, named ``<nested-stack path>/<function logical id>`` (bare for the root
template, as in ``renames.yaml``). The shim answers every Delete such a function
receives without acting, except for the logical ids in ``PASS_DELETES``, whose old
Delete is a no-op or is wanted (it empties a repository or bucket cleanup must then
delete); each of those carries its own reason, and is checked to name a custom
resource the upgrade removes.

The released side is read from git tags. A clone without tags (CI checks out one
commit) cannot read them, so the result for the released side is committed as
``SNAPSHOT`` and regenerated with ``--write``; released tags never change, so the
snapshot goes stale only when a release is added, and
``scripts/tests/test_upgrade_neutraliser_targets.py`` fails then, naming the command.
The current side is always read from the working tree.

Usage::

    python3 scripts/upgrade_neutraliser_targets.py            # the classification
    python3 scripts/upgrade_neutraliser_targets.py --targets  # the target list
    python3 scripts/upgrade_neutraliser_targets.py --write    # refresh the snapshot
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import git_revisions  # noqa: E402
import image_inventory  # noqa: E402

#: The oldest release an upgrade into this one is supported from.
SUPPORTED_FROM = "0.5.16"
SNAPSHOT = REPO_ROOT / "scripts" / "upgrade_source_releases.json"
RENAMES = REPO_ROOT / "terraform" / "translator" / "renames.yaml"
ROOT_TEMPLATE = "template.yaml"
CUSTOM_RESOURCE_GENERIC = "AWS::CloudFormation::CustomResource"
FUNCTION_TYPES = ("AWS::Serverless::Function", "AWS::Lambda::Function")
STACK_TYPE = "AWS::CloudFormation::Stack"
BUILD_PROJECT_TYPE = "AWS::CodeBuild::Project"
_NESTED_URL = re.compile(r"^\./(?P<dir>.+?)/\.aws-sam/packaged\.ya?ml$")
_RELEASE_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")

#: Custom resources whose old Delete the shim hands to the original handler, by
#: logical id (the shim sees the logical id, not the stack). Every custom resource
#: the upgrade removes or renames under one of these ids must be listed here by its
#: full identity, with its own reason, so a shared id cannot carry a destructive
#: Delete through.
PASS_DELETES: dict[str, str] = {
    "PATTERNSTACK/DockerBuildRun": (
        "the old image build's Delete is ignored by start_codebuild for the build "
        "resource types in every supported release, so passing it changes nothing"
    ),
    "PATTERNSTACK/EcrRepositoryCleanup": (
        "empties the old unified ECRRepository, which this release removes; "
        "CloudFormation cannot delete a repository that still holds images, so the "
        "cleanup Delete of the repository needs this Delete to have run"
    ),
    "MULTIDOCDISCOVERYSTACK/DockerBuildRun": (
        "the old image build's Delete only answers SUCCESS: through 0.6.14 its own "
        "docker_build_lambda returns before reading any property, and from 0.6.15 "
        "start_codebuild ignores Custom::DockerBuild Deletes, so passing it changes "
        "nothing"
    ),
    "CodeBuildRun": (
        "the old web UI build's Delete is ignored by start_codebuild for the build "
        "resource types in every supported release, so passing it changes nothing"
    ),
    "WORKFLOWSSTACK/DmnEngineBuild": (
        "removes the old engine jar from EngineArtifactBucket, which this release "
        "removes; a bucket that still holds objects cannot be deleted"
    ),
}

CLASSES = ("renamed", "removed", "token-changes", "kept")
NEUTRALISER = "UpgradeNeutraliser"
NEUTRALISER_FUNCTION = "UpgradeNeutraliserFunction"


class TargetError(ValueError):
    """A template says something this module cannot resolve."""


@dataclass
class Function:
    package: str  # "Zip" or "Image"
    runtime: str | None
    layers: int
    code_signing: bool
    handler: str | None
    #: the explicit ``FunctionName`` text, or None for a generated name
    name: str | None = None
    #: whether the name starts with the root stack's name (generated names always do)
    name_has_stack_prefix: bool = True

    def as_json(self) -> dict[str, Any]:
        return {
            "package": self.package,
            "runtime": self.runtime,
            "layers": self.layers,
            "codeSigning": self.code_signing,
            "handler": self.handler,
            "functionName": self.name,
            "nameHasStackPrefix": self.name_has_stack_prefix,
        }


@dataclass
class BuildProject:
    """An ``AWS::CodeBuild::Project`` as one release declares it."""

    #: the explicit ``Name`` text, or None for a generated one
    name: str | None
    #: whether the name starts with the root stack's name. A generated CodeBuild
    #: project name is ``<logical id>-<random>`` and never does (measured), unlike a
    #: generated function name.
    name_has_stack_prefix: bool
    #: whether the project has no ``LogsConfig`` CloudWatch group of its own, so
    #: CodeBuild writes its builds to ``/aws/codebuild/<project name>``, a group it
    #: creates itself, outside the stack
    default_log_group: bool

    def as_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "nameHasStackPrefix": self.name_has_stack_prefix,
            "defaultLogGroup": self.default_log_group,
        }


def _build_project(props: dict, stack_name_vars: set[str]) -> BuildProject:
    value = props.get("Name")
    name, prefixed = (
        (None, False) if value is None else _explicit_name(value, stack_name_vars)
    )
    # CloudWatch logging is on by default; a GroupName sends it to that group, and
    # Status DISABLED turns it off.
    logs = (props.get("LogsConfig") or {}).get("CloudWatchLogs") or {}
    default = logs.get("GroupName") is None and logs.get("Status") != "DISABLED"
    return BuildProject(
        name=name, name_has_stack_prefix=prefixed, default_log_group=default
    )


@dataclass
class Tree:
    #: ``identity -> AWS::CodeBuild::Project``, for every build project in the tree
    build_projects: dict[str, BuildProject] = field(default_factory=dict)
    #: ``identity -> sorted backing-function identities``
    custom_resources: dict[str, list[str]] = field(default_factory=dict)
    #: ``identity -> custom-resource type``
    types: dict[str, str] = field(default_factory=dict)
    #: ``identity -> Function``, for every function in the tree
    functions: dict[str, Function] = field(default_factory=dict)
    #: ``logical id -> DeletionPolicy`` of every bucket in the root template
    root_buckets: dict[str, str] = field(default_factory=dict)
    #: ``logical id -> Condition or None`` of every resource in the root template
    root_resources: dict[str, str | None] = field(default_factory=dict)
    #: ``stack path -> source template``
    stack_templates: dict[str, str] = field(default_factory=dict)
    #: ``logical id -> the root resources it references or depends on``
    root_references: dict[str, set[str]] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Reading a tree of templates
# --------------------------------------------------------------------------- #


def identity(path: str, logical_id: str) -> str:
    return f"{path}/{logical_id}" if path else logical_id


def _intrinsic(value: Any, name: str) -> Any:
    if not isinstance(value, dict) or len(value) != 1:
        return None
    ((tag, argument),) = value.items()
    if tag in (f"!{name}", f"Fn::{name}", name):
        return argument
    return None


def _branches(value: Any) -> list[Any]:
    """Every value ``value`` can take through ``Fn::If``; ``AWS::NoValue`` is None."""
    arg = _intrinsic(value, "If")
    if isinstance(arg, list) and len(arg) == 3:
        return _branches(arg[1]) + _branches(arg[2])
    if _intrinsic(value, "Ref") == "AWS::NoValue":
        return [None]
    return [value]


def _layer_count(value: Any) -> int:
    most = 0
    for branch in _branches(value):
        if branch is None:
            continue
        if isinstance(branch, list):
            count = 0
            for item in branch:
                if any(b is not None for b in _branches(item)):
                    count += 1
            most = max(most, count)
        else:
            most = max(most, 1)
    return most


_SUB_NAME = re.compile(r"\$\{([A-Za-z0-9]+)(?:\.[A-Za-z0-9.]+)?\}")


def references(body: Any) -> set[str]:
    """Every logical id ``body`` names through ``Ref``, ``GetAtt``, ``Sub`` or
    ``DependsOn`` (parameters and pseudo-parameters included; intersect with the
    resources)."""
    found: set[str] = set()

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("Ref", "!Ref") and isinstance(value, str):
                    found.add(value)
                elif key in ("Fn::GetAtt", "!GetAtt"):
                    target = (
                        value.split(".", 1)[0] if isinstance(value, str) else value[0]
                    )
                    found.add(str(target))
                elif key in ("Fn::Sub", "!Sub"):
                    text = value if isinstance(value, str) else value[0]
                    bound = (
                        set(value[1])
                        if isinstance(value, list) and len(value) > 1
                        else set()
                    )
                    found.update(
                        n for n in _SUB_NAME.findall(str(text)) if n not in bound
                    )
                    if isinstance(value, list) and len(value) > 1:
                        visit(value[1])
                    continue
                elif key == "DependsOn":
                    found.update(
                        [value] if isinstance(value, str) else list(value or [])
                    )
                    continue
                visit(value)
        elif isinstance(node, list):
            for item in node:
                visit(item)

    visit(body)
    return found


#: The prefixes the neutraliser finds a function by: the root stack's name, which every
#: generated name in the tree starts with (a nested stack's name starts with it too,
#: and the root's is at most 25 characters, which CloudFormation keeps whole), or
#: ``GENAIIDP-`` and the root stack's name.
_NAME_PREFIX = re.compile(r"^(GENAIIDP-)?\$\{(?P<var>[A-Za-z0-9:]+)\}-")


def _explicit_name(value: Any, stack_name_vars: set[str]) -> tuple[str | None, bool]:
    if value is None:
        return None, True
    text = _intrinsic(value, "Sub")
    if isinstance(text, list):
        text = None  # a variable map can rebind anything; treat as unknown
    if not isinstance(text, str):
        return json.dumps(value, sort_keys=True), False
    match = _NAME_PREFIX.match(text)
    return text, bool(match and match.group("var") in stack_name_vars)


def _function(
    resource_type: str, props: dict, globals_fn: dict, stack_name_vars: set[str]
) -> Function:
    serverless = resource_type == "AWS::Serverless::Function"

    def prop(name: str) -> Any:
        if name in props:
            return props[name]
        return globals_fn.get(name) if serverless else None

    package = prop("PackageType") or "Zip"
    runtime = prop("Runtime")
    name, prefixed = _explicit_name(props.get("FunctionName"), stack_name_vars)
    return Function(
        package=str(package),
        runtime=runtime if isinstance(runtime, str) else None,
        layers=_layer_count(prop("Layers") or []),
        code_signing=prop("CodeSigningConfigArn") is not None,
        handler=prop("Handler") if isinstance(prop("Handler"), str) else None,
        name=name,
        name_has_stack_prefix=prefixed,
    )


def _token_targets(token: Any) -> list[tuple[str, str]]:
    """``[(kind, name)]``: ``("fn", logical id)`` or ``("param", parameter name)``."""
    out: list[tuple[str, str]] = []
    for branch in _branches(token):
        if branch is None:
            continue
        getatt = _intrinsic(branch, "GetAtt")
        if isinstance(getatt, str):
            getatt = getatt.split(".", 1)
        if isinstance(getatt, list) and getatt and isinstance(getatt[0], str):
            out.append(("fn", getatt[0]))
            continue
        ref = _intrinsic(branch, "Ref")
        if isinstance(ref, str):
            out.append(("param", ref))
            continue
        raise TargetError(f"ServiceToken {json.dumps(branch)[:160]} is not resolvable")
    return out


def read_tree(read: Callable[[str], str | None]) -> Tree:
    """Read the root template and every stack it nests through ``read(path)``."""
    tree = Tree()
    # (template path, stack path, {parameter: [(stack path, token)]} from the parent)
    pending: list[tuple[str, str, dict[str, list[tuple[str, Any]]]]] = [
        (ROOT_TEMPLATE, "", {})
    ]
    while pending:
        template_path, stack_path, params = pending.pop(0)
        text = read(template_path)
        if text is None:
            raise TargetError(
                f"{template_path} (stack {stack_path or 'root'}) is missing"
            )
        document = image_inventory.load_text(text)
        tree.stack_templates[stack_path] = template_path
        resources = document.get("Resources") or {}
        globals_fn = (document.get("Globals") or {}).get("Function") or {}
        # The variables that hold the root stack's name: AWS::StackName (a nested
        # stack's own name starts with the root's), and in a nested stack every
        # parameter the root passes as its own name.
        stack_name_vars = {"AWS::StackName"} | {
            pname
            for pname, passed in params.items()
            if passed
            and not passed[0][0]
            and _intrinsic(passed[0][1], "Ref") == "AWS::StackName"
        }
        for lid, body in resources.items():
            if not isinstance(body, dict):
                continue
            rtype = str(body.get("Type", ""))
            props = body.get("Properties") or {}
            if not stack_path:
                condition = body.get("Condition")
                tree.root_resources[lid] = (
                    condition if isinstance(condition, str) else None
                )
                tree.root_references[lid] = references(body) & set(resources)
                if rtype == "AWS::S3::Bucket":
                    tree.root_buckets[lid] = str(body.get("DeletionPolicy") or "Delete")
            if rtype in FUNCTION_TYPES:
                tree.functions[identity(stack_path, lid)] = _function(
                    rtype, props, globals_fn, stack_name_vars
                )
            elif rtype == BUILD_PROJECT_TYPE:
                tree.build_projects[identity(stack_path, lid)] = _build_project(
                    props, stack_name_vars
                )
        for lid, body in resources.items():
            if not isinstance(body, dict):
                continue
            rtype = str(body.get("Type", ""))
            props = body.get("Properties") or {}
            if rtype.startswith("Custom::") or rtype == CUSTOM_RESOURCE_GENERIC:
                backers: set[str] = set()
                for kind, name in _token_targets(props.get("ServiceToken")):
                    if kind == "fn":
                        backers.add(identity(stack_path, name))
                        continue
                    passed = params.get(name)
                    if not passed:
                        raise TargetError(
                            f"{identity(stack_path, lid)}: ServiceToken parameter "
                            f"{name} is not passed by the parent stack"
                        )
                    for parent_path, token in passed:
                        for pkind, pname in _token_targets(token):
                            if pkind != "fn":
                                raise TargetError(
                                    f"{identity(stack_path, lid)}: parameter {name} "
                                    "is passed through more than one level"
                                )
                            backers.add(identity(parent_path, pname))
                cr = identity(stack_path, lid)
                tree.custom_resources[cr] = sorted(backers)
                tree.types[cr] = rtype
            elif rtype == STACK_TYPE:
                url = props.get("TemplateURL")
                match = _NESTED_URL.match(url.strip()) if isinstance(url, str) else None
                if not match:
                    raise TargetError(
                        f"{template_path}: nested stack {lid} has TemplateURL {url!r}"
                    )
                child_params: dict[str, list[tuple[str, Any]]] = {}
                for pname, pvalue in (props.get("Parameters") or {}).items():
                    child_params[pname] = [(stack_path, pvalue)]
                pending.append(
                    (
                        f"{match.group('dir')}/template.yaml",
                        identity(stack_path, lid),
                        child_params,
                    )
                )
    return tree


def working_tree_reader(root: Path = REPO_ROOT) -> Callable[[str], str | None]:
    def read(path: str) -> str | None:
        p = root / path
        return p.read_text(encoding="utf-8") if p.is_file() else None

    return read


def tag_reader(tag: str, root: Path = REPO_ROOT) -> Callable[[str], str | None]:
    """Read a path at ``tag``: None if the release did not have it.

    Absence is answered from the tag's tree listing, and ``read_tree`` refuses it
    with a ``TargetError`` naming the template. Every other git failure raises
    ``GitError`` instead, a tag whose commit this clone lacks included: ``git show``
    reports that one as a path missing from the tag, so it used to reach
    ``read_tree`` as an absent template and fail with a message blaming the
    template rather than the clone (#2758).
    """

    def read(path: str) -> str | None:
        return git_revisions.show_at(root, tag, path)

    return read


# --------------------------------------------------------------------------- #
# Releases and the snapshot
# --------------------------------------------------------------------------- #


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def building_release(root: Path = REPO_ROOT) -> str | None:
    """The ``X.Y.Z`` release the tree builds, from ``VERSION``, or None without one.

    A ``.dev`` or ``rc`` stamp counts as its release. This release is the current
    side of an upgrade, never a source of one: release preparation gives it a
    CHANGELOG heading before its tag exists, and after the tag the tree still builds
    it until ``VERSION`` moves to the next development version.
    """
    path = root / "VERSION"
    if not path.is_file():
        return None
    match = re.match(r"\d+\.\d+\.\d+", path.read_text(encoding="utf-8").strip())
    return match.group(0) if match else None


def release_tags(root: Path = REPO_ROOT) -> list[str]:
    """Every ``vX.Y.Z`` tag at or after ``SUPPORTED_FROM``, oldest first, apart from
    the release the tree builds (``building_release``)."""
    building = building_release(root)
    versions = []
    for tag in git_revisions.git(root, "tag", "--list", "v*").split():
        if not _RELEASE_TAG.match(tag) or tag[1:] == building:
            continue
        if version_key(tag[1:]) >= version_key(SUPPORTED_FROM):
            versions.append(tag[1:])
    return sorted(versions, key=version_key)


def released_changelog_versions(root: Path = REPO_ROOT) -> list[str]:
    """The released versions CHANGELOG.md records, at or after ``SUPPORTED_FROM``.

    The release the tree builds (``building_release``) is the current side of an
    upgrade, not one anyone upgrades from, so its heading is not counted, as
    ``release_tags`` does not count its tag. It becomes a source release when
    ``VERSION`` moves to the next development version.
    """
    text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    building = building_release(root)
    found = set()
    for match in re.finditer(r"^## \[(\d+\.\d+\.\d+)\]", text, re.MULTILINE):
        version = match.group(1)
        if version == building:
            continue
        if version_key(version) >= version_key(SUPPORTED_FROM):
            found.add(version)
    return sorted(found, key=version_key)


def nested_stacks(tree: Tree) -> list[str]:
    """The root template's nested-stack logical ids (the first level of the tree)."""
    return sorted(p for p in tree.stack_templates if p and "/" not in p)


def build_log_group_names(
    snapshot: dict[str, Any], identities: Iterable[str]
) -> list[str]:
    """The ``/aws/codebuild/<project name>`` patterns of ``identities``, from every
    release's ``Name`` of each, with ``${AWS::StackName}`` as the root stack's name.

    A project in a nested stack is named from that stack's own name,
    ``<root>-<nested logical id>-<suffix>``, so each nesting level becomes
    ``-<logical id>-*``. The patterns name exactly these projects' groups, so another
    stack whose name merely starts with this one's is out of the role's reach."""
    names: set[str] = set()
    for ident in identities:
        *path, _logical_id = ident.split("/")
        for record in snapshot["releases"].values():
            project = (record.get("buildProjects") or {}).get(ident)
            if not project:
                continue
            name = str(project["name"])
            head = "${AWS::StackName}-"
            if not name.startswith(head):
                raise TargetError(f"{ident}: name {name!r} is not {head}...")
            nesting = "".join(f"{segment}-*-" for segment in path)
            names.add(
                f"/aws/codebuild/${{AWS::StackName}}-{nesting}{name[len(head) :]}"
            )
    return sorted(names)


def build_log_group_arns(names: Iterable[str]) -> list[str]:
    """Both ARN forms of each log group: ``log-group:<name>`` and ``<name>:*``."""
    return [
        '!Sub "arn:${AWS::Partition}:logs:${AWS::Region}:${AWS::AccountId}'
        f':log-group:{name}{suffix}"'
        for name in names
        for suffix in ("", ":*")
    ]


def nested_stack_arn(logical_id: str) -> str:
    """The ARN pattern of a root's nested stack: CloudFormation names it
    ``<root>-<logical id>-<suffix>``, and a stack it nests in turn starts the same way.
    Naming each logical id keeps another root stack whose name merely starts with
    this one's out of the role's reach."""
    return (
        '!Sub "arn:${AWS::Partition}:cloudformation:${AWS::Region}:${AWS::AccountId}'
        f':stack/${{AWS::StackName}}-{logical_id}-*/*"'
    )


def release_record(tree: Tree) -> dict[str, Any]:
    """What the snapshot keeps of one release: its custom resources and their backers."""
    backers = sorted({b for bs in tree.custom_resources.values() for b in bs})
    missing = [b for b in backers if b not in tree.functions]
    if missing:
        raise TargetError(f"backing functions not declared: {missing}")
    return {
        "customResources": {
            cr: {"type": tree.types[cr], "backers": tree.custom_resources[cr]}
            for cr in sorted(tree.custom_resources)
        },
        "backingFunctions": {b: tree.functions[b].as_json() for b in backers},
        "nestedStacks": nested_stacks(tree),
        "rootBuckets": dict(sorted(tree.root_buckets.items())),
        "buildProjects": {
            ident: tree.build_projects[ident].as_json()
            for ident in sorted(tree.build_projects)
        },
    }


def build_snapshot(versions: Iterable[str], root: Path = REPO_ROOT) -> dict[str, Any]:
    releases = {}
    for version in versions:
        releases[version] = release_record(read_tree(tag_reader(f"v{version}", root)))
    return {
        "supportedFrom": SUPPORTED_FROM,
        "generatedBy": "python3 scripts/upgrade_neutraliser_targets.py --write",
        "releases": releases,
    }


def load_snapshot(path: Path = SNAPSHOT) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# Classification and targets
# --------------------------------------------------------------------------- #


def _renames_document(path: Path = RENAMES) -> dict[str, Any]:
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def forget_old_renames(path: Path = RENAMES) -> dict[str, str]:
    """``from -> to`` for every ``forget_old`` entry under ``renames``."""
    out = {}
    for entry in _renames_document(path).get("renames") or []:
        if isinstance(entry, dict) and entry.get("forget_old"):
            out[str(entry["from"])] = str(entry["to"])
    return out


def neutralise_list(path: Path = RENAMES) -> list[dict[str, Any]] | None:
    """The ``neutralise`` list of ``renames.yaml``: every custom resource the release
    renames because its ServiceToken changes, with the function whose old code
    receives the old resource's Delete. ``None`` when the file has no such list."""
    document = _renames_document(path)
    if "neutralise" not in document:
        return None
    return [e for e in document.get("neutralise") or [] if isinstance(e, dict)]


@dataclass
class Classification:
    #: ``old custom-resource identity -> class``
    classes: dict[str, str]
    #: ``old custom-resource identity -> sorted backing identities, over every release``
    backers: dict[str, list[str]]
    #: ``old custom-resource identity -> releases that declare it``
    releases: dict[str, list[str]]
    #: every function identity the neutraliser shims when it finds it as a zip function
    targets: list[str]
    #: ``backing identity -> the function, as the newest release declaring it has it``
    functions: dict[str, dict[str, Any]]
    #: root buckets an older release declared that this one removes, to empty
    legacy_cleanup: list[str]
    #: the root template's nested-stack logical ids, in any supported release or now
    nested_stacks: list[str]
    #: zip functions this release still declares; never targets
    current_zip: list[str]
    #: build projects of a supported release that this one removes, that wrote their
    #: builds to CodeBuild's own ``/aws/codebuild/<name>`` group in at least one
    #: release, and whose name starts with the root stack's: the upgrade deletes that
    #: group (``LegacyBuildProjects``)
    legacy_build_projects: list[str] = field(default_factory=list)
    #: the same, but with a generated name (``<logical id>-<random>``), which no IAM
    #: pattern can tie to one stack: left for the operator (the migration page)
    unscoped_build_projects: list[str] = field(default_factory=list)
    #: the ``/aws/codebuild/...`` name patterns of ``legacy_build_projects``
    legacy_build_log_groups: list[str] = field(default_factory=list)
    #: ``old custom-resource identity -> sorted backing identities of the releases
    #: whose upgrade sends it a Delete`` (empty for ``kept``): what must be targets
    changed_backers: dict[str, list[str]] = field(default_factory=dict)


def old_function_identity(entry: dict[str, Any], current: Tree) -> str:
    """The ``<path>/<logical id>`` a ``neutralise`` entry's ``oldFunction`` names."""
    template, _, function = str(entry["oldFunction"]).partition("#")
    paths = {t: p for p, t in current.stack_templates.items()}
    if template not in paths:
        raise TargetError(f"{entry['oldFunction']}: no stack of the tree is {template}")
    return identity(paths[template], function)


def unreleased_renames(
    entries: Iterable[dict[str, Any]], current: Tree, released: Iterable[str]
) -> dict[str, str]:
    """``renamed identity -> old function identity`` for the core-stack ``neutralise``
    entries no supported release declares: custom resources added since the newest
    release, which a stack built from the development branch in between has."""
    released = set(released)
    out = {}
    for entry in entries:
        if entry.get("stack") is None:
            # A feature stack, deployed on its own: its own UpgradeNeutraliser covers
            # it, written by scripts/feature_upgrade_neutraliser.py and checked by
            # scripts/tests/test_feature_stack_host_contract.py.
            continue
        renamed = identity(str(entry["stack"]), str(entry["from"]))
        if renamed not in released:
            out[renamed] = old_function_identity(entry, current)
    return out


def classify(
    snapshot: dict[str, Any],
    current: Tree,
    renames: dict[str, str],
    neutralise: list[dict[str, Any]] | None = None,
) -> Classification:
    backers: dict[str, set[str]] = {}
    #: ``custom resource -> [(its backers, each one's (package type, fixed
    #: FunctionName)) in each release]``
    declared: dict[
        str, list[tuple[frozenset[str], dict[str, tuple[str, str | None]]]]
    ] = {}
    releases: dict[str, list[str]] = {}
    functions: dict[str, dict[str, Any]] = {}
    old_buckets: dict[str, str] = {}
    #: ``identity -> [record of that build project in each release declaring it]``
    old_projects: dict[str, list[dict[str, Any]]] = {}
    nested: set[str] = set(nested_stacks(current))
    for version in sorted(snapshot["releases"], key=version_key):
        record = snapshot["releases"][version]
        for ident, project in (record.get("buildProjects") or {}).items():
            old_projects.setdefault(ident, []).append(project)
        for cr, body in record["customResources"].items():
            backers.setdefault(cr, set()).update(body["backers"])
            releases.setdefault(cr, []).append(version)
            declared.setdefault(cr, []).append(
                (
                    frozenset(body["backers"]),
                    {
                        b: (
                            str(record["backingFunctions"][b]["package"]),
                            record["backingFunctions"][b].get("functionName"),
                        )
                        for b in body["backers"]
                    },
                )
            )
        functions.update(record["backingFunctions"])
        old_buckets.update(record.get("rootBuckets") or {})
        nested.update(record.get("nestedStacks") or [])
    current_zip = sorted(i for i, f in current.functions.items() if f.package == "Zip")
    classes: dict[str, str] = {}
    changed: dict[str, list[str]] = {}
    targets: set[str] = set()
    for cr, old in sorted(backers.items()):
        if cr in renames:
            cls = "renamed"
        elif cr not in current.custom_resources:
            cls = "removed"
        else:
            # Per release: an upgrade from a release whose backers are the current
            # ones, each with the package type and the fixed FunctionName it has
            # now, keeps every function and so the ServiceToken. A zip function is
            # kept as a zip; an image function (every one from 0.7.0) is updated in
            # place under the same ARN. A changed FunctionName replaces the
            # function, so its ARN and the ServiceToken change (#2898).
            now = set(current.custom_resources[cr])
            changes = [
                ids
                for ids, shapes in declared[cr]
                if not (
                    ids == now
                    and all(
                        b in current.functions
                        and (current.functions[b].package, current.functions[b].name)
                        == shapes[b]
                        for b in ids
                    )
                )
            ]
            cls = "token-changes" if changes else "kept"
            old = set().union(*changes) if changes else set()
        classes[cr] = cls
        changed[cr] = sorted(old) if cls != "kept" else []
        if cls != "kept":
            targets.update(old)
    # Released functions, plus the old functions of the renamed resources no release
    # has declared yet (a stack built from the development branch has them). Not
    # every current backer: the role may reconfigure and invoke every function with a
    # target's identity in its tree, which after the upgrade are this release's
    # images under the same logical ids, so the list is kept to what an upgrade can
    # meet.
    targets.update(unreleased_renames(neutralise or [], current, backers).values())
    targets.difference_update(current_zip)
    targets.discard(NEUTRALISER_FUNCTION)
    legacy = sorted(
        lid
        for lid, policy in old_buckets.items()
        if lid not in current.root_buckets
        and policy not in ("Retain", "RetainExceptOnCreate")
    )
    # A project whose default group exists only because some release built without a
    # LogsConfig. The group is named by the project's physical name, read at run time,
    # so a project counts only if every release that declares it names it from the
    # root stack's name; one with a generated name in any release is unscoped.
    removed_projects = {
        ident: records
        for ident, records in old_projects.items()
        if ident not in current.build_projects
        and any(r["defaultLogGroup"] for r in records)
    }
    legacy_projects = sorted(
        i
        for i, records in removed_projects.items()
        if all(r["name"] and r["nameHasStackPrefix"] for r in records)
    )
    unscoped_projects = sorted(set(removed_projects) - set(legacy_projects))
    return Classification(
        classes=classes,
        backers={k: sorted(v) for k, v in backers.items()},
        releases=releases,
        targets=sorted(targets),
        functions=functions,
        legacy_cleanup=legacy,
        nested_stacks=sorted(nested),
        current_zip=current_zip,
        legacy_build_projects=legacy_projects,
        unscoped_build_projects=unscoped_projects,
        legacy_build_log_groups=build_log_group_names(snapshot, legacy_projects),
        changed_backers=changed,
    )


def pass_delete_logical_ids() -> list[str]:
    """The logical ids the shim passes to the original handler."""
    return sorted({cr.rsplit("/", 1)[-1] for cr in PASS_DELETES})


def target_logical_ids(targets: Iterable[str]) -> list[str]:
    """The function logical ids of ``targets``, for the role's tag condition."""
    return sorted({t.rsplit("/", 1)[-1] for t in targets})


def compute(root: Path = REPO_ROOT) -> Classification:
    return classify(
        load_snapshot(),
        read_tree(working_tree_reader(root)),
        forget_old_renames(),
        neutralise_list(),
    )


# --------------------------------------------------------------------------- #
# The template blocks
# --------------------------------------------------------------------------- #

#: ``block name -> indentation of its items`` in template.yaml. Each block sits
#: between ``# BEGIN upgrade-neutraliser <name>`` and ``# END upgrade-neutraliser
#: <name>`` comment lines and is written by ``--write-template``.
BLOCKS = {
    "function-logical-ids": 20,
    "depends-on": 6,
    "targets": 8,
    "pass-delete-logical-ids": 8,
    "legacy-cleanup": 8,
    "legacy-build-projects": 8,
    "unscoped-build-projects": 8,
    "legacy-build-log-group-arns": 16,
    "nested-stack-arns-cfn": 16,
    "nested-stack-arns-tag": 20,
    "order-after": 8,
}
_BLOCK = re.compile(
    r"(?P<begin>^[ ]*# BEGIN upgrade-neutraliser (?P<name>[a-z-]+)[^\n]*\n)"
    r"(?P<body>.*?)"
    r"(?P<end>^[ ]*# END upgrade-neutraliser (?P=name)\n)",
    re.MULTILINE | re.DOTALL,
)


#: The condition of the stack's own KMS key and its alias. The key may be named only in
#: the deployment-key form, and the condition nowhere outside the key's own resources
#: (``scripts/tests/test_customer_managed_kms_key.py``); the neutraliser is ordered
#: after the key by its log group's ``KmsKeyId``, and an alias orders nothing.
STACK_KEY_CONDITION = "CreateStackKmsKey"


def already_ordered(current: Tree) -> set[str]:
    """The root resources the neutraliser waits for through its ``ServiceToken``: its
    function and everything that function references, transitively. (Not through the
    neutraliser's own ``DependsOn`` and ``OrderAfter``, which are what is computed.)"""
    seen: set[str] = {NEUTRALISER_FUNCTION}
    pending = [NEUTRALISER_FUNCTION]
    while pending:
        lid = pending.pop()
        for ref in current.root_references.get(lid, set()):
            if ref not in seen:
                seen.add(ref)
                pending.append(ref)
    return seen


def ordering(current: Tree) -> tuple[list[str], list[tuple[str, str]]]:
    """``(DependsOn, [(condition, logical id)])``: every other root resource.

    ``DependsOn`` cannot name a resource whose condition is false (CloudFormation
    refuses the template), so a conditional resource is ordered through a ``Ref``
    under its own condition in the ``OrderAfter`` property instead. A resource the
    neutraliser already waits for through its own references (its function, that
    function's role and log group, and what they name) is not listed again.
    """
    depends, order = [], []
    implied = already_ordered(current)
    for lid, condition in sorted(current.root_resources.items()):
        if lid == NEUTRALISER or lid in implied or condition == STACK_KEY_CONDITION:
            continue
        if condition:
            order.append((condition, lid))
        else:
            depends.append(lid)
    return depends, order


def render_blocks(result: Classification, current: Tree) -> dict[str, str]:
    depends, order = ordering(current)

    def items(values: Iterable[str], indent: int) -> str:
        return "".join(f"{' ' * indent}- {v}\n" for v in values)

    return {
        "function-logical-ids": items(
            target_logical_ids(result.targets), BLOCKS["function-logical-ids"]
        ),
        "depends-on": items(depends, BLOCKS["depends-on"]),
        "targets": items(result.targets, BLOCKS["targets"]),
        "pass-delete-logical-ids": items(
            pass_delete_logical_ids(), BLOCKS["pass-delete-logical-ids"]
        ),
        "legacy-cleanup": items(result.legacy_cleanup, BLOCKS["legacy-cleanup"]),
        "legacy-build-projects": items(
            result.legacy_build_projects, BLOCKS["legacy-build-projects"]
        ),
        "unscoped-build-projects": items(
            result.unscoped_build_projects, BLOCKS["unscoped-build-projects"]
        ),
        "legacy-build-log-group-arns": items(
            build_log_group_arns(result.legacy_build_log_groups),
            BLOCKS["legacy-build-log-group-arns"],
        ),
        "nested-stack-arns-cfn": items(
            (nested_stack_arn(n) for n in result.nested_stacks),
            BLOCKS["nested-stack-arns-cfn"],
        ),
        "nested-stack-arns-tag": items(
            (nested_stack_arn(n) for n in result.nested_stacks),
            BLOCKS["nested-stack-arns-tag"],
        ),
        "order-after": "".join(
            f"{' ' * BLOCKS['order-after']}- !If [{c}, !Ref {lid}, !Ref AWS::NoValue]\n"
            for c, lid in order
        ),
    }


def template_blocks(text: str) -> dict[str, str]:
    """The current body of every block in ``text``."""
    return {m.group("name"): m.group("body") for m in _BLOCK.finditer(text)}


def write_blocks(text: str, blocks: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group("name")
        if name not in blocks:
            raise TargetError(f"template.yaml has an unknown block {name!r}")
        return match.group("begin") + blocks[name] + match.group("end")

    out = _BLOCK.sub(replace, text)
    missing = set(blocks) - set(template_blocks(out))
    if missing:
        raise TargetError(f"template.yaml lacks the blocks {sorted(missing)}")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--write", action="store_true", help="refresh the snapshot")
    parser.add_argument(
        "--write-template",
        action="store_true",
        help="rewrite the generated blocks of template.yaml",
    )
    parser.add_argument("--targets", action="store_true", help="print the targets")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)
    if args.write:
        versions = release_tags()
        SNAPSHOT.write_text(
            json.dumps(build_snapshot(versions), indent=1, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"wrote {SNAPSHOT.relative_to(REPO_ROOT)} for {', '.join(versions)}")
        return 0
    current = read_tree(working_tree_reader())
    result = classify(load_snapshot(), current, forget_old_renames(), neutralise_list())
    if args.write_template:
        path = REPO_ROOT / ROOT_TEMPLATE
        text = path.read_text(encoding="utf-8")
        path.write_text(
            write_blocks(text, render_blocks(result, current)), encoding="utf-8"
        )
        print(f"rewrote the upgrade-neutraliser blocks of {ROOT_TEMPLATE}")
        return 0
    if args.targets:
        print("\n".join(result.targets))
        return 0
    if args.json:
        print(
            json.dumps(
                {
                    "classes": result.classes,
                    "backers": result.backers,
                    "targets": result.targets,
                    "passDeleteLogicalIds": pass_delete_logical_ids(),
                    "legacyCleanup": result.legacy_cleanup,
                    "legacyBuildProjects": result.legacy_build_projects,
                    "unscopedBuildProjects": result.unscoped_build_projects,
                },
                indent=1,
                sort_keys=True,
            )
        )
        return 0
    for cls in CLASSES:
        members = [cr for cr, c in result.classes.items() if c == cls]
        print(f"{cls}: {len(members)}")
        for cr in members:
            print(f"  {cr} <- {', '.join(result.backers[cr])}")
    print(f"targets: {len(result.targets)}")
    for target in result.targets:
        print(f"  {target}")
    print(f"legacy cleanup: {', '.join(result.legacy_cleanup) or 'none'}")
    print(
        "legacy build log groups deleted: "
        f"{', '.join(result.legacy_build_projects) or 'none'}"
    )
    print(
        "legacy build log groups left to the operator: "
        f"{', '.join(result.unscoped_build_projects) or 'none'}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
