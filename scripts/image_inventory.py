# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The canonical image inventory, derived from the templates.

Every Lambda function in the root stack, its nested stacks and the feature stacks
(including the feature scaffold, so a new feature starts from the same rule) is read here and classified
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
* **The legacy tag form**, which releases before 0.7.0 used when each stack built
  its own images: ``!Sub "${ECRRepository.RepositoryUri}:<key>-${ImageVersion}"``.
  The key is the literal text before the first substitution, and a tag computed
  entirely has no literal key, so the function's logical id stands in for it. No
  template in this tree uses the form; the reader and its test cases remain and
  can be removed.

An ``ImageUri`` in neither form is refused with an :class:`InventoryError` rather than
skipped, because an image the inventory cannot read is an image nothing would build.

A resource that is not a function can pull an image too: the Test Set Generator's
AgentCore Runtime custom resource names its container in ``ContainerUri``. Such a
resource carries ``Metadata.IdpImage`` like a function, must use the digest form, and
is recorded in ``Inventory.containers`` and as a user of its image, so the build
produces that image and the gate sees it. An ``AWS::ECS::TaskDefinition`` is read the
same way through ``ContainerDefinitions[*].Image``: exactly one of its container
definitions may carry a digest token (the one the build produces), and the others
pull images the build does not touch.

The template universe is the root ``template.yaml``, every stack it deploys as an
``AWS::CloudFormation::Stack`` (followed transitively), and every tracked
``feature-platform/*/template.yaml`` (tracked, or new and not ignored). Templates
outside that universe (customer samples,
notebook examples, test infrastructure) are not packaged by the publisher;
``scripts/tests/test_image_inventory.py`` holds the list of them and checks it is
closed.

Usage::

    python3 scripts/image_inventory.py            # per-template counts and the images
    python3 scripts/image_inventory.py --json     # the machine-readable inventory

This module imports only the standard library, plus PyYAML through the loader. The CloudFormation YAML
loader is loaded from ``lib/idp_sdk/idp_sdk/_core/cfn_yaml.py`` by path, so the
SDK package itself is not imported.
"""

from __future__ import annotations

import argparse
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
#: How an extension project outside the checkout names a source in the checkout.
PLATFORM_CHECKOUT_PREFIX = "${IDP_PLATFORM_CHECKOUT}/"

FUNCTION_TYPES = ("AWS::Serverless::Function", "AWS::Lambda::Function")
STACK_TYPE = "AWS::CloudFormation::Stack"

_CFN_YAML = REPO_ROOT / "lib" / "idp_sdk" / "idp_sdk" / "_core" / "cfn_yaml.py"
#: The whole target form: the stack's repository URI, ``@``, and one digest token.
#: The root stack and its nested stacks receive the root repository's URI as the
#: ``ImageRepositoryUri`` parameter; a feature stack references the one
#: ``AWS::ECR::Repository`` it declares (``ImageRepository``, or ``ECRRepository`` in
#: the two features that had a repository before their images were built at
#: publish), which :func:`group_images` checks.
_DIGEST_URI = re.compile(
    r"^\$\{(?P<repo>ImageRepositoryUri|[A-Za-z][A-Za-z0-9]*\.RepositoryUri)\}"
    r"@<IMAGE_DIGEST:(?P<key>[a-z0-9][a-z0-9._-]*)>$"
)
REPOSITORY_TYPE = "AWS::ECR::Repository"
#: The property through which a resource other than a function pulls an image: the
#: AgentCore Runtime custom resource's container. Such a resource carries
#: ``Metadata.IdpImage`` like a function and is a user of the image it names.
CONTAINER_URI_PROPERTIES = ("ContainerUri",)
#: A resource type that pulls an image through one of a list of container
#: definitions, each naming its image in ``Image``: the ECS task definition. No
#: template builds one now (the extension Terraform runner's was the last, removed
#: in 0.7.1); the reader stays for a container a template adds later.
TASK_DEFINITION_TYPE = "AWS::ECS::TaskDefinition"
_LEGACY_URI = re.compile(r"^\$\{[A-Za-z0-9_]+\.RepositoryUri\}:(?P<tag>.+)$")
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
    image_repository: str | None = None  # the digest form's repository variable
    source: str | None = None
    recipe: str | None = None
    command: tuple[str, ...] | None = None
    condition: str | None = None
    #: ``Metadata.IdpImage.addFiles``: ``((to, context), ...)``, in order.
    add_files: tuple[tuple[str, str], ...] = ()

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
    add_files: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Inventory:
    templates: tuple[str, ...]
    functions: tuple[FunctionRecord, ...]
    images: tuple[ImageRecord, ...]
    #: Resources other than functions that pull an image through a
    #: ``CONTAINER_URI_PROPERTIES`` property or a task definition's container
    #: definition, recorded as image users.
    containers: tuple[FunctionRecord, ...] = ()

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


def _tracked(pathspec: str, root: Path) -> list[str]:
    """Files git tracks, or would track (untracked and not ignored), matching it."""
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


#: The one variable map a root-template ``ImageUri`` may carry. The root stack owns
#: ``ImageRepository`` only when no ``ExternalImageRepositoryUri`` is given, so it has
#: no single name for "the repository the functions pull from"; this binding is that
#: switch, spelled exactly as ``ImageBootstrap`` and the ``ImageRepositoryUri`` output
#: spell it. The nested stacks receive the same value as their ``ImageRepositoryUri``
#: parameter.
ROOT_REPOSITORY_BINDING = {
    "ImageRepositoryUri": {
        "!If": [
            "UseExternalImageRepository",
            {"!Ref": "ExternalImageRepositoryUri"},
            {"!GetAtt": "ImageRepository.RepositoryUri"},
        ]
    }
}


def _uri_text(value: Any, template: str = "") -> str | None:
    """The ``ImageUri`` text, or None when it is computed or binds its own variables.

    A list-form ``!Sub`` with a variable map can rebind ``ImageRepositoryUri`` (or
    anything else) to any value, so its text does not say what it pulls. The one
    exception is the root template's :data:`ROOT_REPOSITORY_BINDING`, which binds it
    to the stack's own repository switch and nothing else.
    """
    if isinstance(value, str):
        return value
    sub = _intrinsic(value, "Sub")
    if isinstance(sub, list):
        bound = len(sub) == 2 and sub[1] == ROOT_REPOSITORY_BINDING
        if bound and template != ROOT_TEMPLATE:
            return None
        if len(sub) != 1 and not (len(sub) == 2 and not sub[1]) and not bound:
            return None
        sub = sub[0]
    return sub if isinstance(sub, str) else None


def read_image(
    template: str,
    logical_id: str,
    resource: dict,
    globals_fn: dict,
    uri_property: str | None = None,
    uri_value: Any = None,
) -> tuple[str, str, str | None, str | None, str | None]:
    """``(key, form, source, recipe, repository)`` for one image function.

    ``repository`` is the substituted repository variable of the digest form. Raises
    InventoryError for anything it cannot read. ``uri_property`` reads the image
    reference from that property instead of a function's ``ImageUri`` (for a
    container resource, which must use the digest form); ``uri_value``, when given,
    is that reference already read, and ``uri_property`` then only names where it
    was found (``ContainerDefinitions[0].Image``).
    """
    properties = resource.get("Properties") or {}
    resource_type = resource.get("Type", "")
    where = f"{template}: {logical_id}"
    if uri_property is None:
        text = _uri_text(_image_uri(resource_type, properties, globals_fn), template)
    else:
        value = properties.get(uri_property) if uri_value is None else uri_value
        text = _uri_text(value, template)
        if text is None or not _DIGEST_URI.match(text.strip()):
            raise InventoryError(
                f"{where} carries Metadata.IdpImage, so its {uri_property} must be "
                "exactly '${<the stack's repository>}@<IMAGE_DIGEST:<key>>', and it is "
                f"{value!r}"
            )
    if text is None:
        raise InventoryError(
            f"{where} is PackageType Image, but its ImageUri is not a string or a !Sub "
            "of one without a variable map, so the inventory cannot tell which image it "
            "pulls"
        )
    metadata = (resource.get("Metadata") or {}).get("IdpImage")
    if "<IMAGE_DIGEST:" in text and not _DIGEST_URI.match(text.strip()):
        raise InventoryError(
            f"{where} has ImageUri {text!r}, which carries a digest token but is not "
            "exactly '${ImageRepositoryUri}@<IMAGE_DIGEST:<key>>' (or "
            "'${<its repository>.RepositoryUri}@...' in a feature stack)"
        )
    digest = _DIGEST_URI.match(text.strip())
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
        source = source.strip().removeprefix("./").rstrip("/")
        return digest.group("key"), "digest", source, recipe, digest.group("repo")
    legacy = _LEGACY_URI.match(text.strip())
    if legacy:
        tag = legacy.group("tag")
        literal = tag.split("${", 1)[0].rstrip("-")
        if literal and not re.fullmatch(r"[A-Za-z0-9._-]+", literal):
            raise InventoryError(f"{where}: image tag prefix {literal!r} is not a name")
        if not literal and not re.fullmatch(r"\$\{[A-Za-z0-9_.]+\}", tag):
            raise InventoryError(
                f"{where}: image tag {tag!r} starts with a substitution and is not one "
                "computed value, so it has no key; put the image name first"
            )
        if literal and "${" not in tag:
            raise InventoryError(
                f"{where}: image tag {tag!r} carries no version, so it does not say "
                "which build it pulls"
            )
        return literal or logical_id, "legacy-tag", None, None, None
    raise InventoryError(
        f"{where} has ImageUri {text!r}, which is neither "
        "'${<repository uri>}@<IMAGE_DIGEST:<key>>' nor the legacy "
        "'${<repository uri>}:<key>-${<version>}', so the inventory cannot read it"
    )


def function_code_dir(
    template: str, resource: Mapping[str, Any], root: Path = REPO_ROOT
) -> Path | None:
    """The resolved directory holding one function's code, or None when it has none.

    For guards that read a function's source beside its template. A zip function
    names its directory in ``CodeUri``, relative to the template; a digest-form image
    names it in ``Metadata.IdpImage.source``, relative to the repository root. A guard
    that reads only ``CodeUri`` sees no code for an image and, unless it checks that
    it found something, passes while reading nothing, so this reads both. Inline
    code, an S3 or intrinsic ``CodeUri``, and a legacy tag-form image answer None.
    Shape-agnostic: both values are plain strings in every loader this repository
    uses, so any parsed form of the resource can be passed.
    """
    properties = resource.get("Properties") or {}
    if properties.get("PackageType") == "Image":
        metadata = (resource.get("Metadata") or {}).get("IdpImage")
        source = metadata.get("source") if isinstance(metadata, dict) else None
        if not isinstance(source, str) or not source.strip():
            return None
        return (root / source.strip().removeprefix("./").rstrip("/")).resolve()
    code_uri = properties.get("CodeUri")
    if not isinstance(code_uri, str) or not code_uri.strip():
        return None
    if code_uri.startswith("s3://") or "${" in code_uri:
        return None
    return (root / template).parent.joinpath(code_uri.strip()).resolve()


def where_of(template: str, logical_id: str) -> str:
    return f"{template}#{logical_id}"


def read_add_files(
    where: str, resource: Mapping[str, Any]
) -> tuple[tuple[str, str], ...]:
    """``Metadata.IdpImage.addFiles`` of a python-recipe image, validated in shape.

    Each entry is ``{to: /absolute/path, context: <path>}``: a file or a directory
    (its tracked files) put into the image at ``to``, after its code. ``context``
    is resolved by the build (``idp_sdk/_core/images/roots.py``): relative to the
    source root, or spelled ``${IDP_PLATFORM_CHECKOUT}/`` or
    ``${IDP_EXTENSION_ROOT}/`` by an extension project outside the checkout.
    """
    metadata = (resource.get("Metadata") or {}).get("IdpImage")
    entries = metadata.get("addFiles") if isinstance(metadata, dict) else None
    if entries is None:
        return ()
    if not isinstance(entries, list):
        raise InventoryError(f"{where}: Metadata.IdpImage.addFiles is not a list")
    if metadata.get("recipe") not in ("python", "python-lwa"):
        raise InventoryError(
            f"{where}: Metadata.IdpImage.addFiles is for the python recipes; a "
            "dockerfile image lists its added files in its image.json"
        )
    found: list[tuple[str, str]] = []
    for entry in entries:
        to = entry.get("to") if isinstance(entry, dict) else None
        context = entry.get("context") if isinstance(entry, dict) else None
        if not (
            isinstance(entry, dict)
            and set(entry) == {"to", "context"}
            and isinstance(to, str)
            and to.startswith("/")
            and not to.endswith("/")
            and ".." not in to.split("/")
            and isinstance(context, str)
            and context.strip()
        ):
            raise InventoryError(
                f"{where}: each Metadata.IdpImage.addFiles entry is "
                "{to: <absolute path without ..>, context: <path>}, and one is "
                f"{entry!r}"
            )
        if to in {t for t, _ in found}:
            raise InventoryError(f"{where}: addFiles puts two entries at {to}")
        found.append((to, context.strip()))
    return tuple(found)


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
        key, form, source, recipe, repository = read_image(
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
                add_files=read_add_files(where_of(template, logical_id), resource),
                image_repository=repository,
                command=_command(resource),
                condition=condition if isinstance(condition, str) else None,
            )
        )
    return records


def containers_in(template: str, document: Mapping[str, Any]) -> list[FunctionRecord]:
    """Resources other than functions that pull an image: users of that image.

    A resource is one when it carries ``Metadata.IdpImage``, or when one of its
    ``CONTAINER_URI_PROPERTIES`` holds a digest token; either way the property must
    be the digest form, so an image the build would not produce cannot be named.
    An ``AWS::ECS::TaskDefinition`` is read through its container definitions
    (:func:`_task_definition_image`).
    """
    records: list[FunctionRecord] = []
    for logical_id, resource in (document.get("Resources") or {}).items():
        if not isinstance(resource, dict):
            continue
        if resource.get("Type") in FUNCTION_TYPES:
            continue
        properties = resource.get("Properties") or {}
        metadata = (resource.get("Metadata") or {}).get("IdpImage")
        if resource.get("Type") == TASK_DEFINITION_TYPE:
            found = _task_definition_image(
                template, logical_id, properties, metadata is not None
            )
            if found is None:
                continue
            label, value = found
        else:
            named = [
                p
                for p in CONTAINER_URI_PROPERTIES
                if p in properties and _has_digest_token(properties[p])
            ]
            if metadata is None and not named:
                continue
            present = [p for p in CONTAINER_URI_PROPERTIES if p in properties]
            if len(present) != 1:
                raise InventoryError(
                    f"{template}: {logical_id} carries Metadata.IdpImage, so it must "
                    "pull its image through exactly one of "
                    f"{list(CONTAINER_URI_PROPERTIES)}, and it has {present}"
                )
            label, value = present[0], properties[present[0]]
        key, form, source, recipe, repository = read_image(
            template, logical_id, resource, {}, uri_property=label, uri_value=value
        )
        condition = resource.get("Condition")
        records.append(
            FunctionRecord(
                template,
                logical_id,
                str(resource.get("Type", "")),
                "image",
                image_key=key,
                image_form=form,
                source=source,
                recipe=recipe,
                add_files=read_add_files(where_of(template, logical_id), resource),
                image_repository=repository,
                condition=condition if isinstance(condition, str) else None,
            )
        )
    return records


def _has_digest_token(value: Any) -> bool:
    return "<IMAGE_DIGEST:" in json.dumps(value, default=str)


def _task_definition_image(
    template: str, logical_id: str, properties: Mapping[str, Any], declared: bool
) -> tuple[str, Any] | None:
    """``(where, Image value)`` of the one built container of a task definition.

    None when the task definition neither carries ``Metadata.IdpImage``
    (``declared``) nor names a digest token in any container's ``Image``: it pulls
    only images the build does not produce. Otherwise exactly one container
    definition's ``Image`` must carry a token, because ``Metadata.IdpImage``
    describes one image; a second would be an image nothing says how to build.
    """
    where = f"{template}: {logical_id}"
    definitions = properties.get("ContainerDefinitions")
    if not isinstance(definitions, list):
        if declared or _has_digest_token(definitions):
            raise InventoryError(
                f"{where} carries Metadata.IdpImage, so its ContainerDefinitions must "
                "be a list the inventory can read, and it is "
                f"{type(definitions).__name__}"
            )
        return None
    tokened = [
        (index, definition.get("Image"))
        for index, definition in enumerate(definitions)
        if isinstance(definition, dict) and _has_digest_token(definition.get("Image"))
    ]
    if not declared and not tokened:
        return None
    if len(tokened) != 1:
        raise InventoryError(
            f"{where}: exactly one container definition's Image may name the image "
            "Metadata.IdpImage describes, by digest token, and "
            f"{len(tokened)} do"
            + (f" (ContainerDefinitions {[i for i, _ in tokened]})" if tokened else "")
        )
    index, value = tokened[0]
    return f"ContainerDefinitions[{index}].Image", value


def repositories_in(document: Mapping[str, Any]) -> list[str]:
    """Logical ids of the ``AWS::ECR::Repository`` resources a template declares."""
    return sorted(
        logical_id
        for logical_id, resource in (document.get("Resources") or {}).items()
        if isinstance(resource, dict) and resource.get("Type") == REPOSITORY_TYPE
    )


def group_images(
    functions: Iterable[FunctionRecord],
    root_templates: Iterable[str],
    repositories: Mapping[str, list[str]] | None = None,
) -> list[ImageRecord]:
    """One record per distinct image.

    A legacy image lives in its own stack's repository, so its scope is its template.
    A digest image of the root stack or one of its nested stacks lives in the root's
    one repository, so its scope is ``root``; a feature stack keeps its own, which is
    the one ``AWS::ECR::Repository`` it declares (``repositories``, by template; a
    template the caller gives no entry for is held to ``ImageRepository``). Users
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
        if record.image_form == "digest":
            if record.template in in_root:
                expected = "ImageRepositoryUri"
            elif repositories is None or record.template not in repositories:
                expected = "ImageRepository.RepositoryUri"
            else:
                declared = repositories[record.template]
                if len(declared) != 1:
                    raise InventoryError(
                        f"{record.member} pulls from ${{{record.image_repository}}}, "
                        "and a feature stack's images live in the one "
                        f"{REPOSITORY_TYPE} it declares; this one declares "
                        f"{declared or 'none'}"
                    )
                expected = f"{declared[0]}.RepositoryUri"
            if record.image_repository != expected:
                raise InventoryError(
                    f"{record.member} pulls from ${{{record.image_repository}}}, and a "
                    f"function in {'the root stack or a nested stack' if scope == 'root' else 'a feature stack'} "
                    f"pulls from ${{{expected}}}"
                )
        grouped.setdefault((scope, record.image_key), []).append(record)
    images: list[ImageRecord] = []
    for (scope, key), users in sorted(grouped.items()):
        shapes = {(u.image_form, u.source, u.recipe, u.add_files) for u in users}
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
        ((form, source, recipe, add_files),) = shapes
        images.append(
            ImageRecord(
                scope=scope,
                key=key,
                form=form or "",
                source=source,
                recipe=recipe,
                users=tuple(sorted(u.member for u in users)),
                add_files=add_files,
            )
        )
    return images


def source_directory(
    source: str, root: Path, platform_root: Path | None = None
) -> tuple[Path, Path]:
    """``(directory, the root it must stay inside)`` for one ``Metadata.IdpImage.source``.

    A source is relative to ``root``. For an extension project outside the checkout
    (``platform_root`` given) a source spelled ``${IDP_PLATFORM_CHECKOUT}/<path>``
    (:data:`PLATFORM_CHECKOUT_PREFIX`) is relative to the checkout instead, which is
    how such a project names a function whose code is the checkout's (the upgrade
    neutraliser's ``src/lambda/upgrade_neutraliser``).
    """
    if platform_root is not None and source.startswith(PLATFORM_CHECKOUT_PREFIX):
        base = Path(platform_root)
        return base / source[len(PLATFORM_CHECKOUT_PREFIX) :], base
    return Path(root) / source, Path(root)


def build_inventory(
    root: Path = REPO_ROOT,
    templates: Iterable[str] | None = None,
    root_templates: Iterable[str] | None = None,
    platform_root: Path | None = None,
) -> Inventory:
    """The inventory of ``templates`` (every template by default) under ``root``.

    ``root_templates`` is the root stack's closure, whose digest images share the
    root repository. By default it is read from ``root``'s ``template.yaml`` when
    there is one. An extension project published from outside a checkout passes
    ``()``: its own ``template.yaml`` sits at the root it is read from, and is an
    extension stack, not the main stack. It also passes ``platform_root``, the
    checkout, against which a ``${IDP_PLATFORM_CHECKOUT}/`` source resolves
    (:func:`source_directory`).
    """
    chosen = list(templates) if templates is not None else inventory_templates(root)
    functions: list[FunctionRecord] = []
    containers: list[FunctionRecord] = []
    repositories: dict[str, list[str]] = {}
    for template in chosen:
        document = load_template(template, root)
        functions.extend(functions_in(template, document))
        containers.extend(containers_in(template, document))
        repositories[template] = repositories_in(document)

    def outside(source: str) -> bool:
        directory, base = source_directory(source, root, platform_root)
        return not directory.is_dir() or not directory.resolve().is_relative_to(
            base.resolve()
        )

    missing = sorted(
        f"{f.member} -> {f.source}"
        for f in [*functions, *containers]
        if f.image_form == "digest" and f.source and outside(f.source)
    )
    if missing:
        raise InventoryError(
            f"Metadata.IdpImage.source names a directory that does not exist inside the checkout: {missing}"
        )
    if root_templates is not None:
        root_closure = list(root_templates)
    else:
        root_closure = (
            root_stack_templates(root) if (root / ROOT_TEMPLATE).is_file() else []
        )
    return Inventory(
        templates=tuple(chosen),
        functions=tuple(functions),
        images=tuple(
            group_images([*functions, *containers], root_closure, repositories)
        ),
        containers=tuple(containers),
    )


@functools.lru_cache(maxsize=1)
def repository_inventory() -> Inventory:
    """The inventory of this checkout, computed once per process."""
    return build_inventory()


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
    text = "\n".join(
        line
        for line in (root / buildspec).read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )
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
