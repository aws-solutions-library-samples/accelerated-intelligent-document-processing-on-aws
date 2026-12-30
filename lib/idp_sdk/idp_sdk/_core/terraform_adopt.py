# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Adopt a deployment's ``awscc_*`` resources as the ``hashicorp/aws`` ones a
newer module writes, without recreating anything.

Releases of the Terraform module before the ``aws`` translation mode created
some resource types through the ``hashicorp/awscc`` provider, which works
through the Cloud Control API (actions in the ``cloudformation:`` IAM
namespace). A newer module writes every type with ``hashicorp/aws``. Terraform
cannot move a resource from one type to another, so an upgrade adopts each one:

1. The deployment's raw state is read with ``terraform state pull``, which needs
   neither the ``awscc`` provider nor Cloud Control.
2. For every entry of the new module's ``adoptions`` (``idp-terraform.json``)
   whose old ``awscc`` address is in that state, the import id each new address
   needs is filled in from the old resource's state attributes, and an
   ``import`` block is written for it into :data:`ADOPTION_FILE` in the root
   configuration. ``import`` blocks are allowed only in the root module, which is
   why the module cannot carry them itself.
3. The old addresses are removed from state (``terraform state rm``): the
   resources stay in AWS, managed by neither address for the moment.
4. The plan then imports each one at its new address. The deploy's guard
   (:func:`adoption_findings`) refuses a plan that leaves an expected import out
   or that deletes or replaces an adopted resource.

A deploy whose plan fails, or whose plan a guard refuses, puts the state and
this file back as they were before it (``terraform_deploy.StateBeforePlan``), so
the old addresses are in state again and a delete destroys them; the next deploy
adopts them again. A deploy killed between step 3 and its apply cannot put
anything back, so the adoption file stays until an apply succeeds: the next
deploy is picked up from it, since the old addresses are gone from state but the
file still names every import.

Nothing here calls AWS.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from idp_sdk.exceptions import IDPConfigurationError

#: Written into the root configuration by the deploy, removed after a successful
#: apply. Users with their own root configuration get the same file from
#: ``idp-cli terraform adopt-awscc``.
ADOPTION_FILE = "idp-adopt-awscc.tf"
ADOPTION_MARKER = "# Written by idp-cli: adopts awscc resources as hashicorp/aws ones."
#: Written beside it while the state still holds awscc resources the new module
#: does not adopt (a resource a later release removed or renamed, or an API
#: Gateway deployment, whose logical id carries a hash of the API): the plan
#: destroys those through awscc, as CloudFormation would delete them, which needs
#: the provider configured. Removed at the end of the deploy whose apply leaves
#: none in state (terraform_deploy.finish_leftovers).
LEFTOVER_PROVIDER_FILE = "idp-awscc-leftovers.tf"
LEFTOVER_MARKER = (
    "# Written by idp-cli: destroys awscc resources the module no longer has."
)

_PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)*)\}")
_KEY = re.compile(r"\[[^\]]*\]")


@dataclass
class Import:
    to: str
    id: str


@dataclass
class Adoption:
    """One old ``awscc`` instance and what it becomes."""

    old: str
    imports: List[Import] = field(default_factory=list)


def _strip_keys(address: str) -> str:
    return _KEY.sub("", address)


def _key_suffix(index_key: Any) -> str:
    if index_key is None:
        return ""
    return f"[{json.dumps(index_key)}]"


def _lookup(attributes: Dict[str, Any], path: str) -> Any:
    value: Any = attributes
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def fill_import_id(template: str, attributes: Dict[str, Any], where: str) -> str:
    """The template with each ``{attr}`` replaced from the old resource's state."""

    def repl(m: re.Match) -> str:
        value = _lookup(attributes, m.group(1))
        if value is None or isinstance(value, (dict, list)) or value == "":
            raise IDPConfigurationError(
                f"cannot adopt {where}: its state has no usable "
                f"{m.group(1)!r} for the import id {template!r}"
            )
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)

    return _PLACEHOLDER.sub(repl, template)


def _state_resources(state: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    """Managed resources of a raw (``state pull``, format 4) state."""
    for res in state.get("resources") or []:
        if res.get("mode", "managed") == "managed":
            yield res


def _split(address: str) -> Tuple[str, str, str]:
    """``(module path, type, name)`` of an address without instance keys."""
    parts = address.split(".")
    if len(parts) < 2:
        raise IDPConfigurationError(f"not a resource address: {address!r}")
    return ".".join(parts[:-2]), parts[-2], parts[-1]


def target_key_suffix(target: Dict[str, Any], index_key: Any, old: str) -> str:
    """The instance key an import of ``old`` (whose key is ``index_key``) uses
    at ``target``, from how the new module keys it (``instanceKind``).

    The old key is an earlier release's, and a resource may have gained ``count``
    since (the stack KMS key and its alias in 0.7.0 have ``count =
    local.c_create_stack_kms_key ? 1 : 0``; 0.6.15's awscc ones had none) or lost
    it, so the old key is not carried over: a ``count`` target is imported at
    ``[0]`` (a CloudFormation condition renders as ``count = <cond> ? 1 : 0``,
    so it has no other instance) and a ``single`` one at no key. When the
    deployment's settings leave a ``count`` target out, ``[0]`` names an instance
    the configuration does not have and Terraform refuses the plan, which the
    deploy turns into an explanation and undoes; the old resource is never left
    out of state (:data:`ADOPTION_TARGET_ABSENT_MARKER`). A ``for_each`` target
    keeps the old key only when it is a string, the only key ``for_each`` has.

    No published module has ``adoptions`` without ``instanceKind``: the two
    first ship in the same release. A target without it can come only from a
    module built from an unreleased development commit, and for that one the
    old key is carried over, which is wrong wherever the keying changed.
    """
    kind = target.get("instanceKind")
    if kind is None:
        return _key_suffix(index_key)
    if kind == "single":
        return ""
    if kind == "count":
        if index_key not in (None, 0):
            raise IDPConfigurationError(
                f"cannot adopt {old} as {target['address']}: a counted resource "
                "of this module has only the instance [0]"
            )
        return "[0]"
    if kind == "for_each":
        if not isinstance(index_key, str):
            raise IDPConfigurationError(
                f"cannot adopt {old} as {target['address']}: that resource is "
                "keyed with for_each, and the old instance has no string key to "
                "import it at"
            )
        return _key_suffix(index_key)
    raise IDPConfigurationError(
        f"cannot adopt {old}: the module names instance kind {kind!r} for "
        f"{target['address']}, which this version of idp-cli does not know"
    )


#: Terraform's error for an ``import`` block whose ``to`` instance the
#: configuration does not have: here, a ``count`` target the deployment's
#: settings leave out (:func:`target_key_suffix`).
ADOPTION_TARGET_ABSENT_MARKER = "Configuration for import target does not exist"


def counted_imports(imports: Iterable[Import]) -> List[str]:
    """The import addresses with a ``[0]`` (a counted resource, or one in a counted
    module): the ones a setting can leave out."""
    return sorted(i.to for i in imports if "[0]" in i.to)


def absent_target_message(imports: Iterable[Import]) -> str:
    """Why a plan that hit :data:`ADOPTION_TARGET_ABSENT_MARKER` was refused."""
    counted = counted_imports(imports)
    return (
        "The plan was refused: an import in "
        f"{ADOPTION_FILE} names an instance this module's configuration does not "
        f"have (Terraform: {ADOPTION_TARGET_ABSENT_MARKER!r}). That happens when "
        "an earlier release's awscc resource is adopted at an address this module "
        "creates only under some settings, and this deployment's settings leave "
        "it out. The deploy does not drop the old "
        "resource out of state or destroy it, because it may hold data (a KMS "
        "key, for example, encrypts the deployment's data). The deploy puts "
        "the state back as it was, and logs whether it could. Deploy with the "
        "settings the earlier release had. For the stack KMS key that means "
        "CustomerManagedKmsKeyArn empty: it is a creation-time choice no update "
        "can change. For another resource, change the setting in a later deploy, "
        "or decide the old resource's fate yourself and remove it from state with "
        "`terraform state rm` before deploying again; see docs/terraform.md, "
        "'Upgrading from a module that used awscc'. Imports a setting can "
        "leave out: " + (", ".join(counted) if counted else "none")
    )


#: Terraform's error for an ``import`` whose object no longer exists: deleted
#: outside Terraform since the earlier release created it (an email subscription
#: SNS expired unconfirmed, measured on an upgrade from 0.6.15).
MISSING_IMPORT_MARKER = "Cannot import non-existent remote object"
_MISSING_IMPORT = re.compile(
    re.escape(MISSING_IMPORT_MARKER)
    + r'\s+While attempting to import an existing object to\s+"([^"]+)"'
)
_DIAGNOSTIC_FRAME = re.compile(r"[\u2502\u2577\u2575]")


def missing_import_addresses(output: str) -> List[str]:
    """The ``to`` addresses a plan's output reports as
    :data:`MISSING_IMPORT_MARKER`, read through Terraform's diagnostic frame and
    line wrapping (ANSI escapes already removed)."""
    text = _DIAGNOSTIC_FRAME.sub(" ", output)
    return sorted(set(_MISSING_IMPORT.findall(text)))


class MissingImportObjects(IDPConfigurationError):
    """A plan refused because adopted objects no longer exist."""

    def __init__(self, addresses: List[str], message: str):
        super().__init__(message)
        self.addresses = addresses


def keeps_data(address: str, manifest: Dict[str, Any], module_address: str) -> bool:
    """Whether the module lists the resource at ``address`` (a root address with
    instance keys) as stateful or retained, the two lists the deploy's plan
    guard already protects (``statefulAddresses``, ``retainedAddresses``)."""
    rel = _strip_keys(address)
    if module_address and rel.startswith(module_address + "."):
        rel = rel[len(module_address) + 1 :]
    kept = set(manifest.get("statefulAddresses") or []) | set(
        manifest.get("retainedAddresses") or []
    )
    return rel in kept


#: Resource types AWS deletes by itself, and why. An import of one of these whose
#: object is gone is left out and the resource created anew; every other type's
#: missing object is refused, since a wrong import id looks the same. Add a type
#: only when it has been seen to vanish this way.
VANISHING_TYPES: Dict[str, str] = {
    "aws_sns_topic_subscription": (
        "SNS deletes an email subscription that is not confirmed within 48 hours "
        "(measured on an upgrade from 0.6.15)"
    ),
}


def vanishes_on_its_own(address: str) -> bool:
    return _split(_strip_keys(address))[1] in VANISHING_TYPES


def drop_imports(directory: Path, addresses: Iterable[str]) -> None:
    """Remove the ``import`` blocks for ``addresses`` from :data:`ADOPTION_FILE`."""
    path = Path(directory) / ADOPTION_FILE
    gone = set(addresses)
    text = path.read_text()
    for block in re.finditer(
        r'import \{\n  to = (\S+)\n  id = ("(?:[^"\\]|\\.)*")\n\}\n\n?', text
    ):
        if block.group(1) in gone:
            text = text.replace(block.group(0), "", 1)
    path.write_text(text)


def _adopt_instances(
    res: Dict[str, Any], targets: List[Dict[str, Any]], from_module_rel: str, where: str
) -> List[Adoption]:
    state_module = res.get("module") or ""
    out = []
    for inst in res.get("instances") or []:
        index_key = inst.get("index_key")
        suffix = _key_suffix(index_key)
        old = f"{state_module}.{res['type']}.{res['name']}{suffix}"
        attributes = inst.get("attributes") or {}
        adoption = Adoption(old=old)
        for target in targets:
            to_module_rel, to_type, to_name = _split(target["address"])
            if to_module_rel != from_module_rel:
                raise IDPConfigurationError(
                    f"adoption of {where} names {target['address']} in another "
                    "module, which this version of idp-cli cannot adopt"
                )
            to_suffix = target_key_suffix(target, index_key, old)
            adoption.imports.append(
                Import(
                    to=f"{state_module}.{to_type}.{to_name}{to_suffix}",
                    id=fill_import_id(target["importId"], attributes, old),
                )
            )
        out.append(adoption)
    return out


def plan_adoptions(
    state: Dict[str, Any], manifest: Dict[str, Any], module_address: str = "module.idp"
) -> List[Adoption]:
    """The adoptions this state needs, from the module's ``adoptions`` list.

    ``module_address`` is where the root configuration calls the IDP module
    (``module.idp`` for an idp-cli directory). Manifest addresses are relative to
    it and carry no instance keys. A counted nested module's key is carried over
    from the state; a resource's own key comes from how the new module keys the
    target (:func:`target_key_suffix`), not from the state.

    An entry with ``fromPattern`` instead of ``from`` is a fallback for the entry
    whose ``from`` is its ``fallbackFor``: used only when that address is not in
    state, and only when exactly one resource of the module matches the pattern
    (a regular expression over the module-relative ``<type>.<name>``). The matched
    resource is removed from state; only the fallback's targets are imported.
    """
    entries = manifest.get("adoptions") or []
    exact: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    fallbacks: List[Dict[str, Any]] = []
    for entry in entries:
        if "fromPattern" in entry:
            fallbacks.append(entry)
            continue
        module, rtype, name = _split(entry["from"])
        prefix = module_address + ("." + module if module else "")
        exact[(prefix, rtype, name)] = entry
    resources = list(_state_resources(state))
    out: List[Adoption] = []
    matched: set = set()
    consumed: set = set()
    for i, res in enumerate(resources):
        key = (_strip_keys(res.get("module") or ""), res.get("type"), res.get("name"))
        entry = exact.get(key)  # type: ignore[arg-type]
        if entry is None:
            continue
        matched.add(entry["from"])
        consumed.add(i)
        out += _adopt_instances(
            res, entry.get("to") or [], _split(entry["from"])[0], entry["from"]
        )
    for entry in fallbacks:
        if entry["fallbackFor"] in matched:
            continue
        pattern = re.compile(entry["fromPattern"])
        hits = []
        for i, res in enumerate(resources):
            module = _strip_keys(res.get("module") or "")
            if i in consumed or not (
                module == module_address or module.startswith(module_address + ".")
            ):
                continue
            rel_module = module[len(module_address) + 1 :]
            rel = f"{rel_module + '.' if rel_module else ''}{res.get('type')}.{res.get('name')}"
            if pattern.fullmatch(rel):
                hits.append(i)
        if len(hits) > 1:
            raise IDPConfigurationError(
                f"cannot adopt for {entry['fallbackFor']}: the state holds "
                f"{len(hits)} resources matching {entry['fromPattern']!r}, and only "
                "one can be adopted"
            )
        if hits:
            consumed.add(hits[0])
            out += _adopt_instances(
                resources[hits[0]],
                entry.get("to") or [],
                _split(entry["fallbackFor"])[0],
                entry["fallbackFor"],
            )
    return sorted(out, key=lambda a: a.old)


#: awscc types whose leftovers (in state, adopted by nothing) an upgrade removes
#: from state instead of destroying, and why.
FORGET_LEFTOVER_TYPES: Dict[str, str] = {
    "awscc_apigateway_deployment": (
        "an API Gateway deployment is an immutable snapshot of its API; a stage may "
        "still point at it until the plan moves the stage to the new deployment, "
        "and API Gateway refuses to delete a deployment a stage uses. It stays in "
        "the API, unused, and goes when the API is deleted"
    ),
}


def forgettable_leftovers(leftovers: Iterable[str]) -> List[str]:
    return [a for a in leftovers if _split(_strip_keys(a))[1] in FORGET_LEFTOVER_TYPES]


def render_adoption_file(adoptions: List[Adoption]) -> str:
    lines = [
        ADOPTION_MARKER,
        "# Each awscc resource of an earlier release was removed from state and is",
        "# imported here at its hashicorp/aws address; nothing is recreated.",
        "# idp-cli deletes this file after the apply that performs the imports.",
        "",
    ]
    for adoption in adoptions:
        lines.append(f"# {adoption.old}")
        for imp in adoption.imports:
            lines += [
                "import {",
                f"  to = {imp.to}",
                f"  id = {json.dumps(imp.id)}",
                "}",
                "",
            ]
    return "\n".join(lines)


def read_adoption_file(directory: Path) -> List[Import]:
    """The imports an earlier, unfinished deploy wrote, or none."""
    path = Path(directory) / ADOPTION_FILE
    if not path.exists():
        return []
    text = path.read_text()
    if ADOPTION_MARKER not in text:
        raise IDPConfigurationError(
            f"{path} was not written by idp-cli; move it out of the way"
        )
    out = []
    for block in re.finditer(
        r'import \{\n  to = (\S+)\n  id = ("(?:[^"\\]|\\.)*")\n\}', text
    ):
        out.append(Import(to=block.group(1), id=json.loads(block.group(2))))
    return out


def write_adoption_file(directory: Path, adoptions: List[Adoption]) -> None:
    """Write the import blocks, keeping those of an unfinished earlier deploy."""
    path = Path(directory) / ADOPTION_FILE
    earlier = {i.to: i for i in read_adoption_file(directory)}
    fresh = {i.to for a in adoptions for i in a.imports}
    carried = [i for to, i in sorted(earlier.items()) if to not in fresh]
    if carried:
        adoptions = adoptions + [Adoption(old="(an earlier deploy)", imports=carried)]
    path.write_text(render_adoption_file(adoptions))


def remove_adoption_file(directory: Path) -> None:
    path = Path(directory) / ADOPTION_FILE
    if path.exists() and ADOPTION_MARKER in path.read_text():
        path.unlink()


#: The one argument whose change, alone, lets an adopted resource be replaced: the
#: function a function-scoped resource is attached to. It changes only when that
#: function is replaced under a new name.
FUNCTION_SCOPED_REPLACE_PATH = ["function_name"]


def _plan_state_resources(values: Any) -> Iterable[Dict[str, Any]]:
    """Every resource of a ``terraform show -json`` state ``values`` object."""
    if not isinstance(values, dict):
        return
    stack = [values.get("root_module") or {}]
    while stack:
        module = stack.pop()
        yield from module.get("resources") or []
        stack.extend(module.get("child_modules") or [])


#: The resource types that are a function's own configuration: Lambda deletes them
#: with the function, so they hold nothing a replaced function does not lose anyway.
#: An alias is one too: the workflows stack's DMN engine alias, adopted from awscc,
#: is replaced with its function on the upgrade from 0.6.17 (measured).
FUNCTION_SCOPED_TYPES = frozenset(
    (
        "aws_lambda_function_url",
        "aws_lambda_function_event_invoke_config",
        "aws_lambda_alias",
    )
)


def same_object(state_id: Any, import_id: str) -> bool:
    """Whether the object in state is the one an import id names.

    The provider does not always store the import id as the resource's id: a
    user pool client stores ``<client>`` for the import id ``<pool>/<client>``,
    an API Gateway method ``agm-<api>-<resource>-<METHOD>`` for
    ``<api>/<resource>/<METHOD>``. So the two are the same object when they are
    equal, when the import id ends in ``/<state id>``, or when every ``/``- or
    ``:``-separated part of the import id is one of the state id's
    ``-``-separated parts. Measured over every import of a 0.6.18 deployment's
    adoption, all of which match, where plain equality misses 15.
    """
    if not isinstance(state_id, str) or not state_id:
        return False
    if state_id == import_id or import_id.endswith("/" + state_id):
        return True
    parts = [p for p in re.split(r"[/:]", import_id) if p]
    tokens = state_id.split("-")
    return bool(parts) and all(p in tokens for p in parts)


def replaced_function_names(plan: Dict[str, Any]) -> set:
    """The names of the functions the plan deletes, replaced or removed."""
    out = set()
    for change in plan.get("resource_changes") or []:
        body = change.get("change") or {}
        if change.get("type") != "aws_lambda_function":
            continue
        if "delete" not in (body.get("actions") or []):
            continue
        name = (body.get("before") or {}).get("function_name")
        if name:
            out.add(name)
    return out


def follows_a_replaced_function(
    change: Dict[str, Any], replaced_functions: Iterable[str]
) -> bool:
    """Whether a planned replacement is that of a function's own configuration
    whose function the same plan deletes, forced by nothing but ``function_name``.

    The module gives a replaced function a new name, so its URL, its
    asynchronous-invoke configuration and its aliases (:data:`FUNCTION_SCOPED_TYPES`)
    are replaced with it. ``replace_paths`` lists the arguments that force the
    replacement; any other one, or none recorded, another type, or a function
    the plan keeps, is not this case.
    """
    if change.get("type") not in FUNCTION_SCOPED_TYPES:
        return False
    body = change.get("change") or {}
    paths = body.get("replace_paths") or []
    if not paths or any(p != FUNCTION_SCOPED_REPLACE_PATH for p in paths):
        return False
    function = (body.get("before") or {}).get("function_name")
    return bool(function) and function in set(replaced_functions)


def adoption_findings(plan: Dict[str, Any], imports: List[Import]) -> List[str]:
    """Why a plan does not perform the adoption exactly, or nothing.

    Every expected import must be planned as an import, and no adopted address
    may be deleted or replaced (an import followed by a replacement destroys the
    resource it was meant to keep), except a function-scoped resource whose
    function the same plan deletes (:func:`follows_a_replaced_function`). An
    import an earlier, failed apply made is in state as the object the import
    names (:func:`same_object`), and counts as done. In-place
    updates after an import are allowed: they bring the adopted resource to the
    module's configuration.
    """
    expected = {i.to: i.id for i in imports}
    # An apply that failed part-way may already have imported some of them: the
    # adoption file is removed only after a successful apply, so the next deploy
    # plans those as in state rather than as imports.
    # An object counts only when it is the one the import names (same_object).
    in_state = {
        str(r.get("address") or ""): (r.get("values") or {}).get("id")
        for r in _plan_state_resources((plan.get("prior_state") or {}).get("values"))
    }
    replaced_functions = replaced_function_names(plan)
    seen: Dict[str, Dict[str, Any]] = {}
    for change in plan.get("resource_changes") or []:
        address = change.get("address") or ""
        if address in expected:
            seen[address] = change
    findings = []
    for address, import_id in sorted(expected.items()):
        change = seen.get(address)
        if change is None:
            findings.append(
                f"{address}: the plan does not import it (import id {import_id!r})"
            )
            continue
        body = change.get("change") or {}
        importing = body.get("importing")
        actions = body.get("actions") or []
        if not importing and not (
            address in in_state and same_object(in_state[address], import_id)
        ):
            if address in in_state:
                findings.append(
                    f"{address}: in state as {in_state[address]!r}, not as the "
                    f"object the import names ({import_id!r})"
                )
            else:
                findings.append(f"{address}: planned as {actions}, not as an import")
        if "delete" in actions and follows_a_replaced_function(
            change, replaced_functions
        ):
            # A function's own configuration (its asynchronous-invoke settings,
            # its URL) belongs to that function, and the function is replaced in
            # the same plan: Lambda deletes the configuration with the earlier
            # function, so there is nothing to keep, and CloudFormation, which
            # names a replaced function anew, replaces it too.
            continue
        if "delete" in actions:
            findings.append(
                f"{address}: the plan imports it and then replaces it "
                f"({actions}); adopting it must not recreate it"
            )
    return findings


def leftover_awscc_addresses(
    state: Optional[Dict[str, Any]], removed: Iterable[str]
) -> List[str]:
    """awscc resources the state still holds once ``removed`` are gone from it."""
    gone = set(removed)
    out = []
    for res in _state_resources(state or {}):
        if not str(res.get("type", "")).startswith("awscc_"):
            continue
        module = res.get("module") or ""
        for inst in res.get("instances") or []:
            address = (
                f"{module + '.' if module else ''}{res['type']}.{res['name']}"
                f"{_key_suffix(inst.get('index_key'))}"
            )
            if address not in gone:
                out.append(address)
    return sorted(out)


def write_leftover_provider(directory: Path, provider_block: Optional[str]) -> None:
    """Write (``provider_block``) or remove (None) :data:`LEFTOVER_PROVIDER_FILE`."""
    path = Path(directory) / LEFTOVER_PROVIDER_FILE
    if provider_block is None:
        if path.exists() and LEFTOVER_MARKER in path.read_text():
            path.unlink()
        return
    if path.exists() and LEFTOVER_MARKER not in path.read_text():
        raise IDPConfigurationError(
            f"{path} was not written by idp-cli; move it out of the way"
        )
    path.write_text(
        "\n".join(
            [
                LEFTOVER_MARKER,
                "# The state still holds awscc resources this module no longer has;",
                "# the plan destroys them through this provider. idp-cli deletes this",
                "# file once none is left.",
                "",
                provider_block,
            ]
        )
    )


def raw_state(text: str) -> Optional[Dict[str, Any]]:
    """``terraform state pull`` output, or None for an empty or absent state."""
    if not text.strip():
        return None
    return json.loads(text)
