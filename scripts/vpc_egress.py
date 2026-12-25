#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Which deployed resources the ``EgressSubnetIds`` option attaches, from the inventory.

``scripts/vpc_endpoint_inventory.yaml`` lists, per service or host with no usable VPC
endpoint (a ``needs_egress`` entry), the code that calls it. This module resolves that
list to the Lambda functions and CodeBuild projects the deployed templates declare, so
the set of resources placed on the egress subnets is derived from the inventory rather
than kept as a second list.

A ``used_by`` item resolves to a resource when it names

* the resource's code directory (``CodeUri``; for an image function the
  repository-relative ``Metadata.IdpImage.source`` the publish builds it from, or
  the ``<template dir>/src/<tag>`` directory its image tag names), or a file
  inside it;
* ``<template>#<LogicalId>``, for a function written inline or any other resource
  (a CodeBuild project, for example).

An item that resolves to nothing is either shared library code or a build file, whose
callers are the functions or builds that use it (``unattached_items`` returns them),
or a function directory no deployed template deploys, which :func:`check` reports.

The templates are the parent ``template.yaml`` and every nested stack it declares
through a ``TemplateURL`` of the form ``./<dir>/.aws-sam/packaged.yaml``.

Every template that holds a resource this module attaches, and that places it in the
VPC, declares the ``EgressSubnetIds`` parameter and the ``UseEgressSubnets`` condition;
``scripts/tests/test_vpc_egress_subnets.py`` holds the templates to that.

``python3 scripts/vpc_endpoint_inventory.py --egress-attachments`` prints the result
as JSON. This module does not import the inventory module; its callers pass the loaded
entries in.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol, Sequence

import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

REPO_ROOT = Path(__file__).resolve().parents[1]

PARENT_TEMPLATE = "template.yaml"
PARAMETER = "EgressSubnetIds"
CONDITION = "UseEgressSubnets"
#: The optional security group for the same resources, and its condition.
SG_PARAMETER = "EgressSecurityGroupId"
SG_CONDITION = "UseEgressSecurityGroup"

#: Resource types the option can attach, and the VpcConfig key holding the subnets.
SUBNET_KEYS = {
    "AWS::Serverless::Function": "SubnetIds",
    "AWS::Lambda::Function": "SubnetIds",
    "AWS::CodeBuild::Project": "Subnets",
}
FUNCTION_TYPES = ("AWS::Serverless::Function", "AWS::Lambda::Function")

#: Directories that hold one function's code each (the same roots the inventory's
#: boto3 scan reads). A ``used_by`` item naming one of these that no template deploys
#: is an error, not library code.
FUNCTION_DIR = re.compile(
    r"^(?:src/lambda/[^/]+"
    r"|(?:nested|patterns)/[^/]+/src/lambda/[^/]+"
    r"|(?:nested|patterns)/[^/]+/src/[^/]+"
    r"|feature-platform/main-stack-extensions/lambdas/[^/]+)$"
)
_IMAGE_TAG = re.compile(r":([a-z0-9][a-z0-9-]*?)-\$\{[^}]+\}$")


class _CfnLoader(_YamlLoaderBase):
    """SafeLoader that reads CloudFormation short-form tags as ``{"Fn::X": ...}``."""


def _tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> Any:
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)  # type: ignore[arg-type]
    if suffix == "Ref":
        return {"Ref": value}
    if suffix == "Condition":
        return {"Condition": value}
    if suffix == "GetAtt" and isinstance(value, str):
        value = value.split(".", 1)
    return {f"Fn::{suffix}": value}


_CfnLoader.add_multi_constructor("!", _tag)


@lru_cache(maxsize=None)
def load_template(rel_path: str) -> dict[str, Any]:
    text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
    doc = yaml.load(text, Loader=_CfnLoader)  # noqa: S506 - safe-loader subclass
    return doc if isinstance(doc, dict) else {}


def nested_templates(parent: str = PARENT_TEMPLATE) -> dict[str, str]:
    """Nested-stack logical id -> source template, for every nested stack of ``parent``."""
    found = {}
    for logical_id, res in (load_template(parent).get("Resources") or {}).items():
        if not isinstance(res, dict) or res.get("Type") != "AWS::CloudFormation::Stack":
            continue
        url = (res.get("Properties") or {}).get("TemplateURL")
        m = re.match(r"^\./(.+?)/\.aws-sam/packaged\.ya?ml$", str(url or "").strip())
        if m and (REPO_ROOT / m.group(1) / "template.yaml").is_file():
            found[logical_id] = f"{m.group(1)}/template.yaml"
    return found


def deployed_templates() -> list[str]:
    return [PARENT_TEMPLATE, *sorted(set(nested_templates().values()))]


@dataclass(frozen=True)
class Resource:
    template: str
    logical_id: str
    type: str
    units: tuple[str, ...]
    properties: dict[str, Any]

    @property
    def ref(self) -> str:
        return f"{self.template}#{self.logical_id}"


def _code_units(
    template: str,
    logical_id: str,
    props: dict[str, Any],
    metadata: dict[str, Any] | None = None,
) -> list[str]:
    base = Path(template).parent
    units = [f"{template}#{logical_id}"]
    idp_image = (metadata or {}).get("IdpImage")
    if isinstance(idp_image, dict) and isinstance(idp_image.get("source"), str):
        units.append(os.path.normpath(idp_image["source"]))
    code_uri = props.get("CodeUri")
    if isinstance(code_uri, str):
        units.append(os.path.normpath(base / code_uri))
    image = props.get("ImageUri")
    if isinstance(image, dict):
        image = image.get("Fn::Sub")
    if isinstance(image, str):
        m = _IMAGE_TAG.search(image)
        # The tag names the source directory, spelt with underscores or hyphens.
        # A tag with no such directory (one image serving several functions) adds
        # no unit: its functions are named by ``<template>#<LogicalId>`` only.
        for name in (m.group(1).replace("-", "_"), m.group(1)) if m else ():
            if (REPO_ROOT / base / "src" / name).is_dir():
                units.append(os.path.normpath(base / "src" / name))
                break
    return units


def resources(templates: list[str] | None = None) -> list[Resource]:
    """Every function and CodeBuild project the deployed templates declare."""
    found = []
    for template in templates or deployed_templates():
        for logical_id, res in (load_template(template).get("Resources") or {}).items():
            if not isinstance(res, dict) or res.get("Type") not in SUBNET_KEYS:
                continue
            props = res.get("Properties") or {}
            found.append(
                Resource(
                    template,
                    logical_id,
                    res["Type"],
                    tuple(
                        _code_units(
                            template, logical_id, props, res.get("Metadata") or {}
                        )
                    ),
                    props,
                )
            )
    return found


def _names(item: str, res: Resource) -> bool:
    return any(item == u or item.startswith(u + "/") for u in res.units)


class EgressEntry(Protocol):
    """The fields of a ``vpc_endpoint_inventory.Entry`` this module reads."""

    @property
    def name(self) -> str: ...

    @property
    def used_by(self) -> tuple[str, ...]: ...

    @property
    def needs_egress(self) -> str | None: ...


@dataclass(frozen=True)
class Attachment:
    resource: Resource
    services: tuple[str, ...]


def _egress(entries: Sequence[EgressEntry]) -> list[EgressEntry]:
    return [e for e in entries if e.needs_egress]


def attachments(
    entries: Sequence[EgressEntry],
    all_resources: list[Resource] | None = None,
) -> list[Attachment]:
    """The resources ``EgressSubnetIds`` attaches, each with the services it needs.

    ``entries`` is the inventory (``vpc_endpoint_inventory.load()``); only its
    ``needs_egress`` entries are read.
    """
    egress = _egress(entries)
    found = []
    for res in all_resources if all_resources is not None else resources():
        services = tuple(
            e.name for e in egress if any(_names(item, res) for item in e.used_by)
        )
        if services:
            found.append(Attachment(res, services))
    return found


def unattached_items(
    entries: Sequence[EgressEntry],
    all_resources: list[Resource] | None = None,
) -> dict[str, list[str]]:
    """Needs-egress entry name -> ``used_by`` items that resolve to no resource."""
    pool = all_resources if all_resources is not None else resources()
    out: dict[str, list[str]] = {}
    for e in _egress(entries):
        items = [i for i in e.used_by if not any(_names(i, r) for r in pool)]
        if items:
            out[e.name] = items
    return out


def check(
    entries: Sequence[EgressEntry],
    all_resources: list[Resource] | None = None,
) -> list[str]:
    """Problems with resolving the inventory, as messages (empty when it resolves)."""
    problems = []
    for name, items in unattached_items(entries, all_resources).items():
        for item in items:
            if "#" in item:
                problems.append(
                    f"{name}: {item} is not a resource of a deployed template"
                )
            elif FUNCTION_DIR.match(item):
                problems.append(
                    f"{name}: {item} is a function directory no deployed template "
                    "deploys; remove it from used_by, or deploy it"
                )
    return problems


def attachments_json(entries: Sequence[EgressEntry]) -> list[dict[str, Any]]:
    return [
        {
            "template": a.resource.template,
            "logicalId": a.resource.logical_id,
            "type": a.resource.type,
            "services": list(a.services),
            "inVpc": "VpcConfig" in a.resource.properties,
        }
        for a in attachments(entries)
    ]
