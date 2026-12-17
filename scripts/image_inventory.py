# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The canonical image inventory, derived from the templates.

Every Lambda function in every template a deployment uses is read here and classified
by how it is packaged (``image``, ``zip`` or ``inline``). The image functions are
grouped into image records: one record per distinct image, naming the functions that
pull it. Nothing in this module is a hand-maintained list of images. The templates are
the single source, so a function converted to an image extends the inventory with no
edit here.

Two spellings of an image function are read:

* **The target form**, which the prebuilt-image work converts every function to:
  ``ImageUri: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:<key>>"``, with
  ``Metadata.IdpImage: {source: <dir>, recipe: <recipe>}``. The publisher replaces the
  token with the image's manifest digest. Functions sharing a key share one image, so
  they must agree on its source and recipe.
* **The legacy tag form** in today's templates:
  ``!Sub "${ECRRepository.RepositoryUri}:<key>-${ImageVersion}"``. The key is the
  literal text before the first substitution. A tag that is computed entirely
  (``${DeciderImageBuild.ImageTag}``) has no literal key, so the function's logical id
  stands in for it. This reader is deleted once no template uses the form.

An ``ImageUri`` in neither form is refused with an :class:`InventoryError` rather than
skipped, because an image the inventory cannot read is an image nothing would build.

The template universe is the root ``template.yaml``, every stack it deploys as an
``AWS::CloudFormation::Stack`` (followed transitively), and every tracked
``feature-platform/*/template.yaml``. Templates outside that universe (customer samples,
notebook examples, test infrastructure) are not packaged by the publisher;
``scripts/tests/test_image_inventory.py`` holds the list of them and checks it is
closed.

Usage::

    python3 scripts/image_inventory.py            # per-template counts and the images
    python3 scripts/image_inventory.py --json     # the machine-readable inventory

This module imports only the standard library and PyYAML. The CloudFormation YAML
loader is loaded from ``lib/idp_sdk/idp_sdk/_core/cfn_yaml.py`` by path, so the
SDK package itself is not imported.
"""

from __future__ import annotations

import argparse
import ast
import functools
import importlib.util
import json
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
ROOT_TEMPLATE = "template.yaml"
FEATURE_TEMPLATE_GLOB = "feature-platform/*/template.yaml"

FUNCTION_TYPES = ("AWS::Serverless::Function", "AWS::Lambda::Function")
REPOSITORY_TYPE = "AWS::ECR::Repository"
STACK_TYPE = "AWS::CloudFormation::Stack"

#: The custom-resource type the image bootstrap serves. The bootstrap is the one
#: function that cannot be an image, because it fills the repository the images live
#: in; see :func:`bootstrap_verdict`.
BOOTSTRAP_RESOURCE_TYPE = "Custom::IdpImageBootstrap"

#: The token the publisher replaces with the bootstrap's code, and the source files it
#: concatenates into that code. A bootstrap whose ``Code.ZipFile`` is the token is
#: judged by reading these files.
BOOTSTRAP_CODE_TOKEN = "<IMAGE_BOOTSTRAP_CODE_TOKEN>"
BOOTSTRAP_CODE_SOURCES = (
    "lib/idp_sdk/idp_sdk/_core/oci_ecr.py",
    "lib/idp_sdk/idp_sdk/_core/image_bootstrap_handler.py",
)

#: Third-party modules the bootstrap may import: the managed python runtime provides
#: boto3 and botocore, and nothing else outside the standard library.
BOOTSTRAP_ALLOWED_THIRD_PARTY = frozenset({"boto3", "botocore"})

_CFN_YAML = REPO_ROOT / "lib" / "idp_sdk" / "idp_sdk" / "_core" / "cfn_yaml.py"
_DIGEST_TOKEN = re.compile(r"@<IMAGE_DIGEST:(?P<key>[a-z0-9][a-z0-9._-]*)>")
_LEGACY_URI = re.compile(r"^\$\{[A-Za-z0-9_.]+\}:(?P<tag>.+)$")
_NESTED_URL = re.compile(r"^\./(?P<dir>.+?)/\.aws-sam/packaged\.ya?ml$")


class InventoryError(ValueError):
    """A template says something the inventory cannot read, so it refuses."""


@dataclass(frozen=True)
class FunctionRecord:
    """One Lambda function, as the template declares it."""

    template: str
    logical_id: str
    resource_type: str
    packaging: str  # "image", "zip" or "inline"
    image_key: str | None = None
    image_form: str | None = None  # "digest" or "legacy-tag", for images only
    source: str | None = None
    recipe: str | None = None
    command: tuple[str, ...] | None = None
    condition: str | None = None

    @property
    def member(self) -> str:
        """The ``<template>#<logical id>`` spelling gate predicates take."""
        return f"{self.template}#{self.logical_id}"


@dataclass(frozen=True)
class ImageRecord:
    """One distinct image and the functions that pull it."""

    scope: str  # "root" for the root stack and its nested stacks, else the template
    key: str
    form: str
    source: str | None
    recipe: str | None
    users: tuple[str, ...] = field(default=())  # "<template>#<logical id>", sorted


@dataclass(frozen=True)
class Inventory:
    templates: tuple[str, ...]
    functions: tuple[FunctionRecord, ...]
    images: tuple[ImageRecord, ...]

    def non_image_functions(self) -> tuple[FunctionRecord, ...]:
        return tuple(f for f in self.functions if f.packaging != "image")

    def counts(self) -> dict[str, dict[str, int]]:
        """``{template: {"image": n, "zip": n, "inline": n, "total": n}}``."""
        table: dict[str, dict[str, int]] = {}
        for template in self.templates:
            row = {"image": 0, "zip": 0, "inline": 0, "total": 0}
            for record in self.functions:
                if record.template == template:
                    row[record.packaging] += 1
                    row["total"] += 1
            table[template] = row
        return table


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #


@functools.lru_cache(maxsize=1)
def _cfn_yaml() -> Any:
    spec = importlib.util.spec_from_file_location("_cfn_yaml_for_inventory", _CFN_YAML)
    if spec is None or spec.loader is None:
        raise InventoryError(f"cannot load the CloudFormation loader at {_CFN_YAML}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_text(text: str) -> dict[str, Any]:
    """Parse one template; an intrinsic comes back as ``{"!Tag": value}``."""
    document = _cfn_yaml().load_cfn_yaml(text)
    return document if isinstance(document, dict) else {}


def load_template(rel_path: str, root: Path = REPO_ROOT) -> dict[str, Any]:
    """Parse one template. Cached per path and content, so treat it as read-only."""
    text = (root / rel_path).read_text(encoding="utf-8")
    return _load_cached(str(root / rel_path), text)


@functools.lru_cache(maxsize=64)
def _load_cached(_path: str, text: str) -> dict[str, Any]:
    return load_text(text)


def _intrinsic(value: Any, *names: str) -> Any:
    """The argument of ``value`` if it is one of the intrinsics ``names``, else None.

    Each name is accepted in short (``!Sub``) and long (``Fn::Sub``) form; ``Ref`` has
    no ``Fn::`` prefix in its long form.
    """
    if not isinstance(value, dict) or len(value) != 1:
        return None
    ((tag, argument),) = value.items()
    for name in names:
        if tag in (f"!{name}", f"Fn::{name}", name):
            return argument
    return None


def referenced_logical_id(value: Any) -> str | None:
    """The logical id a ``ServiceToken`` names: ``GetAtt X.Arn``, ``Ref X``, ``Sub``."""
    get_att = _intrinsic(value, "GetAtt")
    if isinstance(get_att, str):
        return get_att.split(".", 1)[0]
    if isinstance(get_att, list) and get_att and isinstance(get_att[0], str):
        return get_att[0]
    ref = _intrinsic(value, "Ref")
    if isinstance(ref, str):
        return ref
    sub = _intrinsic(value, "Sub")
    if isinstance(sub, list) and sub:
        sub = sub[0]
    if isinstance(sub, str):
        match = re.fullmatch(r"\$\{([A-Za-z0-9]+)(?:\.Arn)?\}", sub.strip())
        if match:
            return match.group(1)
    return None


# --------------------------------------------------------------------------- #
# The template universe
# --------------------------------------------------------------------------- #


def _tracked(pathspec: str, root: Path) -> list[str]:
    result = subprocess.run(
        [
            "git",
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            pathspec,
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return sorted({line for line in result.stdout.splitlines() if line})


def nested_templates(parent: str, root: Path = REPO_ROOT) -> list[str]:
    """Source templates of every ``AWS::CloudFormation::Stack`` in ``parent``.

    ``TemplateURL`` names the build artifact ``./<dir>/.aws-sam/packaged.yaml``; the
    relation that matters is between source templates, so it is resolved back to
    ``<dir>/template.yaml``. A nested stack whose source cannot be found is refused.
    """
    found: list[str] = []
    resources = load_template(parent, root).get("Resources") or {}
    for logical_id, body in resources.items():
        if not isinstance(body, dict) or body.get("Type") != STACK_TYPE:
            continue
        url = (body.get("Properties") or {}).get("TemplateURL")
        match = _NESTED_URL.match(url.strip()) if isinstance(url, str) else None
        if not match:
            raise InventoryError(
                f"{parent}: nested stack {logical_id} has TemplateURL {url!r}, which is "
                "not ./<dir>/.aws-sam/packaged.yaml, so its source template is unknown"
            )
        source = f"{match.group('dir')}/template.yaml"
        if not (root / source).is_file():
            raise InventoryError(
                f"{parent}: nested stack {logical_id} resolves to {source}, which does "
                "not exist"
            )
        found.append(source)
    return found


def root_stack_templates(root: Path = REPO_ROOT) -> list[str]:
    """The root template and every stack it deploys, transitively, in walk order."""
    ordered: list[str] = []
    pending = [ROOT_TEMPLATE]
    while pending:
        template = pending.pop(0)
        if template in ordered:
            continue
        ordered.append(template)
        pending.extend(nested_templates(template, root))
    return ordered


def inventory_templates(root: Path = REPO_ROOT) -> list[str]:
    """Every template the inventory reads: the root closure, then the features."""
    templates = root_stack_templates(root)
    for feature in _tracked(FEATURE_TEMPLATE_GLOB, root):
        if feature not in templates:
            templates.append(feature)
    return templates


# --------------------------------------------------------------------------- #
# Functions
# --------------------------------------------------------------------------- #


def _packaging(resource_type: str, properties: dict, globals_fn: dict) -> str:
    serverless = resource_type == "AWS::Serverless::Function"
    package_type = properties.get(
        "PackageType", globals_fn.get("PackageType") if serverless else None
    )
    if package_type == "Image":
        return "image"
    if package_type not in (None, "Zip"):
        raise InventoryError(f"PackageType {package_type!r} is neither Image nor Zip")
    if serverless and "InlineCode" in properties:
        return "inline"
    code = properties.get("Code")
    if not serverless and isinstance(code, dict) and "ZipFile" in code:
        return "inline"
    return "zip"


def _image_uri(resource_type: str, properties: dict, globals_fn: dict) -> Any:
    if resource_type == "AWS::Serverless::Function":
        return properties.get("ImageUri", globals_fn.get("ImageUri"))
    code = properties.get("Code")
    return code.get("ImageUri") if isinstance(code, dict) else None


def _uri_text(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    sub = _intrinsic(value, "Sub")
    if isinstance(sub, list) and sub:
        sub = sub[0]
    return sub if isinstance(sub, str) else None


def read_image(
    template: str, logical_id: str, resource: dict, globals_fn: dict
) -> tuple[str, str, str | None, str | None]:
    """``(key, form, source, recipe)`` for one image function, or InventoryError."""
    properties = resource.get("Properties") or {}
    resource_type = resource.get("Type", "")
    where = f"{template}: {logical_id}"
    text = _uri_text(_image_uri(resource_type, properties, globals_fn))
    if text is None:
        raise InventoryError(
            f"{where} is PackageType Image, but its ImageUri is not a string or a !Sub "
            "of one, so the inventory cannot tell which image it pulls"
        )
    metadata = (resource.get("Metadata") or {}).get("IdpImage")
    digest = _DIGEST_TOKEN.search(text)
    if digest:
        if not isinstance(metadata, dict):
            raise InventoryError(
                f"{where} pulls <IMAGE_DIGEST:{digest.group('key')}> but has no "
                "Metadata.IdpImage, so the build would not know how to produce it"
            )
        source, recipe = metadata.get("source"), metadata.get("recipe")
        if not (
            isinstance(source, str) and source and isinstance(recipe, str) and recipe
        ):
            raise InventoryError(
                f"{where}: Metadata.IdpImage must give a non-empty 'source' and "
                f"'recipe', and gives {metadata!r}"
            )
        return digest.group("key"), "digest", source.rstrip("/"), recipe
    legacy = _LEGACY_URI.match(text.strip())
    if legacy:
        literal = legacy.group("tag").split("${", 1)[0].rstrip("-")
        if literal and not re.fullmatch(r"[A-Za-z0-9._-]+", literal):
            raise InventoryError(f"{where}: image tag prefix {literal!r} is not a name")
        return literal or logical_id, "legacy-tag", None, None
    raise InventoryError(
        f"{where} has ImageUri {text!r}, which is neither "
        "'${<repository uri>}@<IMAGE_DIGEST:<key>>' nor the legacy "
        "'${<repository uri>}:<key>-${<version>}', so the inventory cannot read it"
    )


def _command(resource: dict) -> tuple[str, ...] | None:
    image_config = (resource.get("Properties") or {}).get("ImageConfig") or {}
    command = image_config.get("Command") if isinstance(image_config, dict) else None
    if isinstance(command, list) and all(isinstance(c, str) for c in command):
        return tuple(command)
    return None


def functions_in(template: str, document: Mapping[str, Any]) -> list[FunctionRecord]:
    globals_fn = ((document.get("Globals") or {}).get("Function")) or {}
    records: list[FunctionRecord] = []
    for logical_id, resource in (document.get("Resources") or {}).items():
        if not isinstance(resource, dict):
            continue
        resource_type = resource.get("Type")
        if resource_type not in FUNCTION_TYPES:
            continue
        properties = resource.get("Properties") or {}
        try:
            packaging = _packaging(resource_type, properties, globals_fn)
        except InventoryError as error:
            raise InventoryError(f"{template}: {logical_id}: {error}") from None
        condition = resource.get("Condition")
        if packaging != "image":
            records.append(
                FunctionRecord(
                    template,
                    logical_id,
                    resource_type,
                    packaging,
                    condition=condition if isinstance(condition, str) else None,
                )
            )
            continue
        key, form, source, recipe = read_image(
            template, logical_id, resource, globals_fn
        )
        records.append(
            FunctionRecord(
                template,
                logical_id,
                resource_type,
                "image",
                image_key=key,
                image_form=form,
                source=source,
                recipe=recipe,
                command=_command(resource),
                condition=condition if isinstance(condition, str) else None,
            )
        )
    return records


def group_images(
    functions: Iterable[FunctionRecord], root_templates: Iterable[str]
) -> list[ImageRecord]:
    """One record per distinct image.

    A legacy image lives in its own stack's repository, so its scope is its template.
    A digest image of the root stack or one of its nested stacks lives in the root's
    one repository, so its scope is ``root``; a feature stack keeps its own. Functions
    sharing a key in one scope share the image and must agree on source and recipe.
    """
    in_root = set(root_templates)
    grouped: dict[tuple[str, str], list[FunctionRecord]] = {}
    for record in functions:
        if record.packaging != "image" or record.image_key is None:
            continue
        scope = (
            "root"
            if record.image_form == "digest" and record.template in in_root
            else record.template
        )
        grouped.setdefault((scope, record.image_key), []).append(record)
    images: list[ImageRecord] = []
    for (scope, key), users in sorted(grouped.items()):
        shapes = {(u.image_form, u.source, u.recipe) for u in users}
        if len(shapes) != 1:
            raise InventoryError(
                f"image {key!r} in scope {scope!r} is pulled by functions that "
                f"disagree on how it is built: "
                + "; ".join(
                    f"{u.member} -> form={u.image_form} source={u.source} "
                    f"recipe={u.recipe}"
                    for u in sorted(users, key=lambda u: u.member)
                )
            )
        ((form, source, recipe),) = shapes
        images.append(
            ImageRecord(
                scope=scope,
                key=key,
                form=form or "",
                source=source,
                recipe=recipe,
                users=tuple(sorted(u.member for u in users)),
            )
        )
    return images


def build_inventory(
    root: Path = REPO_ROOT, templates: Iterable[str] | None = None
) -> Inventory:
    chosen = list(templates) if templates is not None else inventory_templates(root)
    functions: list[FunctionRecord] = []
    for template in chosen:
        functions.extend(functions_in(template, load_template(template, root)))
    root_closure = (
        root_stack_templates(root) if (root / ROOT_TEMPLATE).is_file() else []
    )
    return Inventory(
        templates=tuple(chosen),
        functions=tuple(functions),
        images=tuple(group_images(functions, root_closure)),
    )


@functools.lru_cache(maxsize=1)
def repository_inventory() -> Inventory:
    """The inventory of this checkout, computed once per process."""
    return build_inventory()


# --------------------------------------------------------------------------- #
# The image bootstrap: the one function that is not an image
# --------------------------------------------------------------------------- #


def custom_resources_served_by(
    document: Mapping[str, Any], logical_id: str
) -> list[tuple[str, str]]:
    """``(custom resource logical id, type)`` for every resource whose token is it."""
    served: list[tuple[str, str]] = []
    for resource_id, resource in (document.get("Resources") or {}).items():
        if not isinstance(resource, dict):
            continue
        resource_type = resource.get("Type")
        if not isinstance(resource_type, str) or not (
            resource_type.startswith("Custom::")
            or resource_type == "AWS::CloudFormation::CustomResource"
        ):
            continue
        token = (resource.get("Properties") or {}).get("ServiceToken")
        if referenced_logical_id(token) == logical_id:
            served.append((resource_id, resource_type))
    return sorted(served)


def imported_modules(code: str) -> set[str]:
    """Every module ``code`` imports, as written (dotted, absolute)."""
    tree = ast.parse(code)
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                modules.add("." * node.level + (node.module or ""))
            elif node.module:
                modules.add(node.module)
    return modules


def disallowed_imports(code: str, own_modules: Iterable[str] = ()) -> list[str]:
    """Imports outside the standard library, boto3, botocore and ``own_modules``.

    ``own_modules`` are the dotted names of the sources concatenated into the same
    ``ZipFile`` body, which may refer to one another before concatenation.
    """
    own = set(own_modules)
    return sorted(
        module
        for module in imported_modules(code)
        if module not in own
        and (
            module.startswith(".")
            or (
                module.split(".", 1)[0] not in sys.stdlib_module_names
                and module.split(".", 1)[0] not in BOOTSTRAP_ALLOWED_THIRD_PARTY
            )
        )
    )


def inline_code(resource: Mapping[str, Any]) -> str | None:
    """A function's literal inline code (``InlineCode`` or ``Code.ZipFile``), if any."""
    properties = resource.get("Properties") or {}
    code = properties.get("InlineCode")
    if code is None and isinstance(properties.get("Code"), dict):
        code = properties["Code"].get("ZipFile")
    return code if isinstance(code, str) else None


def _bootstrap_code(zip_file: Any, root: Path) -> tuple[str | None, list[str], str]:
    """``(code, own module names, description)``; code None when it is unreadable."""
    if isinstance(zip_file, str) and zip_file.strip() == BOOTSTRAP_CODE_TOKEN:
        parts: list[str] = []
        for rel in BOOTSTRAP_CODE_SOURCES:
            path = root / rel
            if not path.is_file():
                return None, [], f"{BOOTSTRAP_CODE_TOKEN} names {rel}, which is absent"
            parts.append(path.read_text(encoding="utf-8"))
        own = []
        for rel in BOOTSTRAP_CODE_SOURCES:
            dotted = Path(rel).with_suffix("").parts
            own.append(dotted[-1])
            if "lib" in dotted:
                package_parts = dotted[dotted.index("lib") + 2 :]
                own.append(".".join(package_parts))
        return "\n".join(parts), own, f"the sources {list(BOOTSTRAP_CODE_SOURCES)}"
    if isinstance(zip_file, str):
        return zip_file, [], "its literal ZipFile body"
    return None, [], f"its ZipFile is {zip_file!r}, not a literal or the code token"


def bootstrap_verdict(
    template: str,
    document: Mapping[str, Any],
    logical_id: str,
    root: Path = REPO_ROOT,
) -> tuple[bool, str]:
    """Whether ``logical_id`` in ``template`` is a legitimate image bootstrap.

    Three things must all hold:

    1. it is an ``AWS::Lambda::Function`` whose code is ``Code.ZipFile`` (either a
       literal Python body or the publisher's code token);
    2. that code imports only the standard library, boto3 and botocore; and
    3. it is the ``ServiceToken`` of exactly one ``Custom::IdpImageBootstrap`` and of
       no other custom resource.
    """
    where = f"{template}#{logical_id}"
    resource = (document.get("Resources") or {}).get(logical_id)
    if not isinstance(resource, dict):
        return (False, f"{where} is not a resource of {template}")
    if resource.get("Type") != "AWS::Lambda::Function":
        return (
            False,
            f"{where} is {resource.get('Type')!r}; the bootstrap is an "
            "AWS::Lambda::Function with Code.ZipFile",
        )
    code_block = (resource.get("Properties") or {}).get("Code")
    if not isinstance(code_block, dict) or "ZipFile" not in code_block:
        return (False, f"{where} has no Code.ZipFile")
    code, own, described = _bootstrap_code(code_block["ZipFile"], root)
    if code is None:
        return (False, f"{where}: {described}")
    try:
        disallowed = disallowed_imports(code, own)
    except SyntaxError as error:
        return (False, f"{where}: {described} does not parse as Python: {error}")
    if disallowed:
        return (
            False,
            f"{where}: {described} imports {disallowed}, which are neither the "
            "standard library nor boto3/botocore",
        )
    served = custom_resources_served_by(document, logical_id)
    bootstraps = [rid for rid, rtype in served if rtype == BOOTSTRAP_RESOURCE_TYPE]
    others = [
        f"{rid} ({rtype})" for rid, rtype in served if rtype != BOOTSTRAP_RESOURCE_TYPE
    ]
    if len(bootstraps) != 1 or others:
        return (
            False,
            f"{where} serves {len(bootstraps)} {BOOTSTRAP_RESOURCE_TYPE} resource(s) "
            f"{bootstraps} and other custom resources {others}; a bootstrap serves "
            "exactly one of the first and none of the second",
        )
    return (
        True,
        f"{where} is Code.ZipFile importing only stdlib and boto3, and serves "
        f"{bootstraps[0]}",
    )


# --------------------------------------------------------------------------- #
# Today's build, for the comparison the gate makes
# --------------------------------------------------------------------------- #


def expected_images(document: Mapping[str, Any]) -> dict[str, list[str]]:
    """``{custom resource logical id: ExpectedImages}`` for each declaring resource."""
    found: dict[str, list[str]] = {}
    for logical_id, resource in (document.get("Resources") or {}).items():
        if not isinstance(resource, dict):
            continue
        value = (resource.get("Properties") or {}).get("ExpectedImages")
        if value is None:
            continue
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise InventoryError(
                f"{logical_id}: ExpectedImages is not a list of literal names: {value!r}"
            )
        found[logical_id] = list(value)
    return found


def buildspec_files(document: Mapping[str, Any], root: Path = REPO_ROOT) -> list[str]:
    """Repository buildspec files named by the template's CodeBuild projects."""
    found: list[str] = []
    for resource in (document.get("Resources") or {}).values():
        if (
            not isinstance(resource, dict)
            or resource.get("Type") != "AWS::CodeBuild::Project"
        ):
            continue
        spec = ((resource.get("Properties") or {}).get("Source") or {}).get("BuildSpec")
        if isinstance(spec, str) and "\n" not in spec and (root / spec).is_file():
            found.append(spec)
    return sorted(set(found))


def buildspec_loop_images(buildspec: str, root: Path = REPO_ROOT) -> list[str]:
    """The image names a ``for func_var in FUNCTION_...`` buildspec loop builds.

    The loop derives each tag as ``basename "$func_path" | sed 's/_/-/g'`` from the
    exported ``FUNCTION_<name>`` path, so that derivation is reproduced here. A loop
    variable with no export is refused: it would build nothing.
    """
    text = (root / buildspec).read_text(encoding="utf-8")
    exports = dict(re.findall(r'export\s+(FUNCTION_[A-Za-z0-9_]+)="([^"]+)"', text))
    looped: list[str] = []
    for body in re.findall(r"for\s+func_var\s+in\s+(.+?);\s*do", text, re.DOTALL):
        looped.extend(re.findall(r"FUNCTION_[A-Za-z0-9_]+", body))
    missing = [name for name in looped if name not in exports]
    if missing:
        raise InventoryError(f"{buildspec}: the build loop names unexported {missing}")
    return [Path(exports[name]).name.replace("_", "-") for name in looped]


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #


def _summary(inventory: Inventory) -> str:
    lines = [
        "| Template | image | zip | inline | total |",
        "|---|---|---|---|---|",
    ]
    totals = {"image": 0, "zip": 0, "inline": 0, "total": 0}
    for template, row in inventory.counts().items():
        if not row["total"]:
            continue
        lines.append(
            f"| {template} | {row['image']} | {row['zip']} | {row['inline']} | "
            f"{row['total']} |"
        )
        for column in totals:
            totals[column] += row[column]
    lines.append(
        f"| **total** | {totals['image']} | {totals['zip']} | {totals['inline']} | "
        f"{totals['total']} |"
    )
    lines.append("")
    lines.append(f"{len(inventory.images)} distinct images:")
    for image in inventory.images:
        lines.append(
            f"- {image.scope}: {image.key} ({image.form}) <- {', '.join(image.users)}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument(
        "--json", action="store_true", help="print the inventory as JSON"
    )
    args = parser.parse_args(argv)
    try:
        inventory = build_inventory()
    except InventoryError as error:
        print(f"image inventory: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(asdict(inventory), indent=2, sort_keys=True))
    else:
        print(_summary(inventory))
    return 0


if __name__ == "__main__":
    sys.exit(main())
