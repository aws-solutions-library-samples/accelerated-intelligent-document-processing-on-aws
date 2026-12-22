# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Dependency cycles in a SAM template, found on the template SAM expands it into.

A cycle CloudFormation refuses ("Circular dependency between resources") can be
invisible in the source template: an ``HttpApi`` event of a function makes SAM write
the route's integration into the API's own definition, so the API comes to depend on
the function although nothing in the source says so. This expands the template
with ``aws-sam-translator`` offline, as cfn-lint does (see :func:`expanded_resources`
for the one difference), and walks every ``Ref``, ``Fn::GetAtt``, ``Fn::Sub``
and ``DependsOn`` between resources.
"""

from __future__ import annotations

import copy
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Set

_SUB_NAME = re.compile(r"\$\{([A-Za-z0-9]+)(?:\.[A-Za-z0-9.]+)?\}")


def expanded_resources(path: Path, region: str = "us-east-1") -> Dict[str, Any]:
    """The resources of ``path`` after the SAM transform.

    This is cfn-lint's transform (``cfnlint.template.transforms._sam``) with one
    difference. Before expanding, cfn-lint replaces the definition of every
    ``AWS::Serverless::Api`` with a placeholder, so the integration an ``Api`` event
    writes into a REST API, and the REST API's dependency on the function that comes
    with it, never appears, and ``E3004`` cannot see a cycle through a REST API.
    Here an API that names no definition file keeps the definition it was written
    with (none, or its own ``DefinitionBody``), which SAM then fills in.
    """
    from cfnlint.decode import decode  # noqa: PLC0415
    from cfnlint.template.transforms._sam import Transform  # noqa: PLC0415

    if not callable(getattr(Transform, "_replace_local_codeuri", None)):
        raise RuntimeError(
            "cfnlint.template.transforms._sam.Transform has no _replace_local_codeuri: "
            "the pinned cfn-lint (CFN_LINT_VERSION in the Makefile) changed the private "
            "method this check overrides to keep REST API definitions; update it"
        )

    class _KeepRestApiDefinitions(Transform):
        def _replace_local_codeuri(self) -> None:
            resources = self._template.get("Resources", {})
            kept = {
                name: copy.deepcopy(body["Properties"])
                for name, body in resources.items()
                if isinstance(body, dict)
                and body.get("Type") == "AWS::Serverless::Api"
                and isinstance(body.get("Properties"), dict)
                and "DefinitionUri" not in body["Properties"]
            }
            super()._replace_local_codeuri()
            for name, properties in kept.items():
                resources[name]["Properties"] = properties

    template, matches = decode(str(path))
    if template is None:
        raise ValueError(f"{path}: cannot be read: {matches}")
    # The transform sets AWS_DEFAULT_REGION for the translator; put it back.
    before = os.environ.get("AWS_DEFAULT_REGION")
    try:
        transform = _KeepRestApiDefinitions(str(path), template, region)
        problems = transform.transform_template()
        expanded = transform.template()
    except AttributeError as error:
        raise RuntimeError(
            f"cfn-lint's SAM transform no longer has the private surface this check "
            f"uses ({error}); the pinned cfn-lint (CFN_LINT_VERSION in the Makefile) "
            "changed, so update expanded_resources"
        ) from error
    finally:
        if before is None:
            os.environ.pop("AWS_DEFAULT_REGION", None)
        else:
            os.environ["AWS_DEFAULT_REGION"] = before
    if problems:
        raise ValueError(f"{path}: the SAM transform failed: {problems}")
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
