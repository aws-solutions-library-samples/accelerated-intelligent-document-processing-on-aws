# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Dependency cycles in a SAM template, found on the template SAM expands it into.

A cycle CloudFormation refuses ("Circular dependency between resources") can be
invisible in the source template: an ``HttpApi`` event of a function makes SAM write
the route's integration into the API's own definition, so the API comes to depend on
the function although nothing in the source says so. This expands the template
offline through the public API of ``aws-sam-translator`` (see
:func:`expanded_resources`), and walks every ``Ref``, ``Fn::GetAtt``, ``Fn::Sub``
and ``DependsOn`` between resources.

It does not use cfn-lint. An extension repository outside this checkout runs the
host contract test with its own installed packages, and cfn-lint's SAM transform is
a private module (``cfnlint.template.transforms._sam``) that later cfn-lint releases
do not have, so importing it tied every such repository to one cfn-lint version and
failed with a bare ``ModuleNotFoundError`` on any other (#2822).
``test_extension_template_cycles.py`` runs the expansion with cfn-lint made
unimportable to keep it that way.

``terraform/translator/idp_tf/expand.py`` also expands SAM offline with the same
library, but it is not reused here: it expands the packaged template, whose code
locations are already S3 URIs, and it is part of the translator rather than a module
an extension repository runs against its own source template.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Set

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import image_inventory  # noqa: E402

_SUB_NAME = re.compile(r"\$\{([A-Za-z0-9]+)(?:\.[A-Za-z0-9.]+)?\}")

#: What to install when the translator is missing. It is declared by the SDK's
#: ``terraform`` extra (``lib/idp_sdk/pyproject.toml``), which ``make setup`` installs.
MISSING_TRANSLATOR = (
    "the dependency-cycle check needs aws-sam-translator, which is not installed; "
    "install the SDK with its terraform extra (the checkout's lib/idp_sdk[terraform], "
    "as make setup does) or 'aws-sam-translator>=1.109.0,<2'"
)

#: A placeholder for a local code or definition location, which the translator
#: refuses: it accepts only an S3 location. The value is never read.
_S3_PLACEHOLDER = "s3://bucket/value"


def long_form_intrinsics(loader: Any, tag_suffix: str, node: yaml.Node) -> Any:
    """A short-form intrinsic (``!Ref``, ``!GetAtt``, ``!Sub``) in its long form.

    The translator reads intrinsics only in their JSON form (``{"Ref": ...}``,
    ``{"Fn::GetAtt": [...]}``), as CloudFormation hands them to a transform. A
    scalar ``!GetAtt A.B`` becomes ``["A", "B"]``, split at the first dot.
    """
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    if tag_suffix in ("Ref", "Condition"):
        return {tag_suffix: value}
    if tag_suffix == "GetAtt" and isinstance(value, str):
        value = value.split(".", 1)
    return {f"Fn::{tag_suffix}": value}


def load_sam_template(path: Path) -> Dict[str, Any]:
    """``path`` parsed with every intrinsic in long form, as the translator reads it.

    A value YAML would read as a date (an unquoted policy ``Version: 2012-10-17``)
    stays a string, as CloudFormation reads it.
    """
    cfn_yaml = image_inventory._cfn_yaml()
    loader = cfn_yaml.make_cfn_loader(long_form_intrinsics)
    loader.add_constructor(
        "tag:yaml.org,2002:timestamp", yaml.SafeLoader.construct_yaml_str
    )
    document = cfn_yaml.load_cfn_yaml(Path(path).read_text(encoding="utf-8"), loader)
    if not isinstance(document, dict):
        raise ValueError(f"{path}: is not a template")
    return document


LANGUAGE_EXTENSIONS = "AWS::LanguageExtensions"


def _replace_refs(value: Any, defaults: Dict[str, Any]) -> Any:
    if isinstance(value, dict):
        if len(value) == 1 and "Ref" in value and value["Ref"] in defaults:
            return defaults[value["Ref"]]
        return {k: _replace_refs(v, defaults) for k, v in value.items()}
    if isinstance(value, list):
        return [_replace_refs(v, defaults) for v in value]
    return value


def resolve_language_extension_parameters(template: Dict[str, Any]) -> None:
    """Under ``AWS::LanguageExtensions``, replace a parameter's ``Ref`` with its default.

    CloudFormation runs that transform before SAM's, so SAM sees resolved values;
    cfn-lint approximates it the same way, with each parameter's default (not an
    SSM parameter's). Unlike cfn-lint, a declared but empty default (``""``, the
    usual shape of an optional parameter) is resolved too, as CloudFormation
    resolves it.
    """
    transforms = template.get("Transform") or []
    transforms = transforms if isinstance(transforms, list) else [transforms]
    if LANGUAGE_EXTENSIONS not in transforms:
        return
    defaults: Dict[str, Any] = {}
    for name, parameter in (template.get("Parameters") or {}).items():
        if not isinstance(parameter, dict) or "Default" not in parameter:
            continue
        kind = str(parameter.get("Type") or "")
        if kind.startswith("AWS::SSM::Parameter::"):
            continue
        default = parameter["Default"]
        if kind == "CommaDelimitedList" and isinstance(default, str):
            default = default.split(",")
        defaults[name] = default
    template["Resources"] = _replace_refs(template.get("Resources") or {}, defaults)


def _to_s3(properties: Dict[str, Any], key: str) -> None:
    """Point ``properties[key]`` at S3 unless it already does.

    An intrinsic (a ``{"Fn::...": ...}`` value) is replaced too, as cfn-lint
    replaces it, and a mapping that is not one (a ``{"Bucket": ..., "Key": ...}``
    location) is kept: the translator accepts it.
    """
    value = properties.get(key, ".")
    if isinstance(value, dict):
        if len(value) == 1 and (
            next(iter(value)) in ("Ref", "Condition")
            or next(iter(value)).startswith("Fn::")
        ):
            properties[key] = _S3_PLACEHOLDER
        return
    if isinstance(value, str) and value.startswith("s3://"):
        return
    properties[key] = _S3_PLACEHOLDER


def replace_local_locations(template: Dict[str, Any]) -> Dict[str, str]:
    """Replace each local code or definition location with an S3 placeholder.

    Returns the parameter values the translator needs (a parameter an
    ``AutoPublishAlias`` names gets the value ``Alias``). This follows cfn-lint's
    own preparation for the translator with one difference. cfn-lint also replaces
    the definition of every ``AWS::Serverless::Api`` that names no definition file
    with a placeholder, so the integration an ``Api`` event writes into a REST API,
    and the REST API's dependency on the function that comes with it, never appears,
    and its ``E3004`` cannot see a cycle through a REST API. Here such an API keeps
    the definition it was written with (none, or its own ``DefinitionBody``), which
    SAM then fills in.

    An API (``Api`` or ``HttpApi``) that names a definition *file* does not have the
    file read: its location becomes a placeholder, so an integration written only in
    that file adds no edge and a cycle through it is not seen. Every bundled
    extension writes its API definition inline. Two differences from cfn-lint here:
    a local ``HttpApi`` file location gets the placeholder too, so that template
    expands rather than failing; and an ``Api`` that has a definition file *and* an
    inline body, ``Auth``, ``Cors`` or ``DisableExecuteApiEndpoint`` keeps them as
    written. SAM refuses that combination when the stack deploys as well, so the
    translator's own reason ("Cors works only with inline Swagger ...") is what the
    check reports, where cfn-lint's empty-string body produced "'DefinitionBody'
    should be a map".
    """
    parameters: Dict[str, str] = {}
    declared = template.get("Parameters") or {}

    def alias_parameter(value: Any) -> None:
        if isinstance(value, dict) and len(value) == 1 and "Ref" in value:
            if value["Ref"] in declared:
                parameters[value["Ref"]] = "Alias"

    alias_parameter(
        ((template.get("Globals") or {}).get("Function") or {}).get("AutoPublishAlias")
    )
    for body in (template.get("Resources") or {}).values():
        if not isinstance(body, dict) or not isinstance(body.get("Properties"), dict):
            continue
        kind, properties = body.get("Type"), body["Properties"]
        if kind == "AWS::Serverless::Function":
            _to_s3(
                properties,
                "ImageUri" if properties.get("PackageType") == "Image" else "CodeUri",
            )
            alias_parameter(properties.get("AutoPublishAlias"))
            if isinstance(properties.get("AutoPublishCodeSha256"), dict):
                properties["AutoPublishCodeSha256"] = "fakesha"
        elif kind == "AWS::Serverless::LayerVersion" and properties.get("ContentUri"):
            _to_s3(properties, "ContentUri")
        elif kind == "AWS::Serverless::Application" and isinstance(
            properties.get("Location"), dict
        ):
            properties["Location"] = _S3_PLACEHOLDER
        elif kind == "AWS::Serverless::Api" and "DefinitionUri" in properties:
            _to_s3(properties, "DefinitionUri")
        elif kind in (
            "AWS::Serverless::StateMachine",
            "AWS::Serverless::HttpApi",
        ) and properties.get("DefinitionUri"):
            _to_s3(properties, "DefinitionUri")
    return parameters


def expanded_resources(path: Path, region: str = "us-east-1") -> Dict[str, Any]:
    """The resources of ``path`` after the SAM transform, expanded offline.

    Only ``samtranslator.public`` is used, the translator's stated public API.
    A managed policy named by its short name resolves from the translator's own
    bundled list, so nothing calls AWS.
    """
    try:
        from samtranslator.public.exceptions import (  # noqa: PLC0415
            InvalidDocumentException,
        )
        from samtranslator.public.parser import Parser  # noqa: PLC0415
        from samtranslator.public.translator import Translator  # noqa: PLC0415
    except ImportError as error:
        raise RuntimeError(MISSING_TRANSLATOR) from error

    template = load_sam_template(path)
    resolve_language_extension_parameters(template)
    parameters = replace_local_locations(template)
    # The translator takes the Region (and from it the partition) from the default
    # boto3 session; set it for the call and put the environment back.
    before = os.environ.get("AWS_DEFAULT_REGION")
    os.environ["AWS_DEFAULT_REGION"] = region
    try:
        expanded = Translator(managed_policy_map=None, sam_parser=Parser()).translate(
            sam_template=template,
            parameter_values=parameters,
            passthrough_metadata=True,
        )
    except InvalidDocumentException as error:
        causes = [cause.message for cause in error.causes]
        raise ValueError(f"{path}: the SAM transform failed: {causes}") from error
    finally:
        if before is None:
            os.environ.pop("AWS_DEFAULT_REGION", None)
        else:
            os.environ["AWS_DEFAULT_REGION"] = before
    return dict(expanded.get("Resources") or {})


def _references(value: Any, names: Set[str]) -> Set[str]:
    found: Set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "Ref" and isinstance(item, str):
                found.add(item)
            elif key == "Fn::GetAtt":
                target = item.split(".")[0] if isinstance(item, str) else item[0]
                found.add(str(target))
            elif key == "Fn::Sub":
                text = item if isinstance(item, str) else item[0]
                if isinstance(text, str):
                    found.update(_SUB_NAME.findall(text))
                if isinstance(item, list) and len(item) > 1:
                    found |= _references(item[1], names)
            else:
                found |= _references(item, names)
    elif isinstance(value, list):
        for item in value:
            found |= _references(item, names)
    return found & names


def dependencies(resources: Dict[str, Any]) -> Dict[str, Set[str]]:
    """``{resource: the resources it depends on}``, references and ``DependsOn``."""
    names = set(resources)
    edges: Dict[str, Set[str]] = {}
    for name, body in resources.items():
        body = body if isinstance(body, dict) else {}
        depends = body.get("DependsOn") or []
        depends = [depends] if isinstance(depends, str) else list(depends)
        edges[name] = (_references(body, names) | (set(depends) & names)) - {name}
    return edges


def cycles(edges: Dict[str, Set[str]]) -> List[List[str]]:
    """Every strongly connected set of more than one resource, sorted (Tarjan)."""
    index: Dict[str, int] = {}
    low: Dict[str, int] = {}
    stack: List[str] = []
    on_stack: Set[str] = set()
    found: List[List[str]] = []
    counter = [0]

    def visit(node: str) -> None:
        # Iterative, so a long chain cannot exhaust the recursion limit.
        work = [(node, iter(sorted(edges.get(node, ()))))]
        index[node] = low[node] = counter[0]
        counter[0] += 1
        stack.append(node)
        on_stack.add(node)
        while work:
            current, children = work[-1]
            advanced = False
            for child in children:
                if child not in index:
                    index[child] = low[child] = counter[0]
                    counter[0] += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(sorted(edges.get(child, ())))))
                    advanced = True
                    break
                if child in on_stack:
                    low[current] = min(low[current], index[child])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[current])
            if low[current] == index[current]:
                component = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == current:
                        break
                if len(component) > 1:
                    found.append(sorted(component))

    for node in sorted(edges):
        if node not in index:
            visit(node)
    return sorted(found)


def template_cycles(path: Path) -> List[List[str]]:
    """The dependency cycles of ``path`` after the SAM transform."""
    return cycles(dependencies(expanded_resources(path)))
