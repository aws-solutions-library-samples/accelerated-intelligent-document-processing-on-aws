# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Host values a host update changes, and the extensions left holding the old ones.

A host (an IDP Accelerator deployment with the Feature Platform) publishes the values
its extensions read as String parameters at ``/idp/<host>/<Name>``
(``idp_feature_sdk.host_values``). An extension installed with
``HostValueSource=ssm`` reads them through ``{{resolve:ssm:...}}`` references, which
CloudFormation resolves when it creates or updates the extension's stack and never
again. A CloudFormation export cannot change value while another stack imports it, so
a host update that changed one was refused; a parameter can change, and nothing
refuses it. The extension then keeps the old value baked into its resources until its
stack is next updated with its template submitted, and fails at run time. This module
closes that gap in three steps:

* **predict** (:func:`changes_from_change_set`, :func:`changes_from_terraform_plan`):
  which host values the update changes, from a change set of the host update
  (``IncludeNestedStacks``) or from a saved Terraform plan. A value is reported as
  ``will change``, ``may change`` or ``removed``; the new value is reported where the
  change set or plan states it, and is otherwise "unknown until deploy". A value is
  reported unchanged only when nothing in the change set or plan can change it.
* **assess** (:func:`assess`): which installed extensions read a changing value
  (their recorded ``hostValues``, plus every ``/idp/${MainStackName}/<Name>`` their
  running template names), how each reads it (``HostValueSource``), and whether each
  can be applied again after the update (:func:`rehearse`). An extension that cannot
  is a refusal, which ``--allow-stale-extensions`` overrides.
* **re-apply** (:func:`reapply`): update each affected extension stack with the
  template it runs now (``GetTemplate``, ``TemplateStage=Original``, staged in S3
  because the extension templates are over the 51,200-byte inline limit) and every
  parameter's previous value, which makes CloudFormation resolve the references
  again. Which extensions to re-apply is decided from the values the host publishes
  before and after the update (:func:`snapshot`), so a value the prediction said may
  change but did not costs nothing, and one it missed is still caught.

After an update made somewhere this code did not run (the CloudFormation console),
:func:`stale_extensions` reads each parameter's history and reports every extension
whose stack was last updated while a value it reads held something else.

A Terraform-deployed extension (``artifact.deployer == "terraform"``) is re-applied by
a function registered with :func:`register_reapplier`; with none registered it is
refused, with the command to run.
"""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from botocore.exceptions import BotoCoreError, ClientError

#: The root every host's parameters sit under (idp_feature_sdk.host_values.ROOT).
ROOT = "/idp"
CONTRACT_VERSION_NAME = "ContractVersion"
#: The extension template parameter that selects the source of its host values.
SOURCE_PARAMETER = "HostValueSource"
SOURCE_SSM = "ssm"
SOURCE_EXPORTS = "exports"
#: The SSM parameter in which a host names its InstalledFeatures table.
INSTALLED_FEATURES_PARAMETER = "/{host}/feature-platform/installed-features-table"
#: A registration made by an extension installed with Terraform: its stack id names
#: no CloudFormation stack (idp_common.cfn.custom_resource.TERRAFORM_STACK_ID_SUFFIX).
TERRAFORM_STACK_ID_SUFFIX = "/terraform"
DEPLOYER_TERRAFORM = "terraform"
#: CloudFormation's limit on a template passed inline; larger ones go through S3.
INLINE_TEMPLATE_LIMIT = 51200
CAPABILITIES = ["CAPABILITY_IAM", "CAPABILITY_NAMED_IAM", "CAPABILITY_AUTO_EXPAND"]
STABLE_STATUSES = frozenset(
    {
        "CREATE_COMPLETE",
        "UPDATE_COMPLETE",
        "UPDATE_ROLLBACK_COMPLETE",
        "IMPORT_COMPLETE",
        "IMPORT_ROLLBACK_COMPLETE",
    }
)

WILL_CHANGE = "will change"
MAY_CHANGE = "may change"
REMOVED = "removed"
_RANK = {MAY_CHANGE: 0, WILL_CHANGE: 1, REMOVED: 2}

_NAME_IN_TEMPLATE = re.compile(
    r"^/idp/\$\{(?:AWS::StackName|MainStackName)\}/(?P<name>[A-Za-z0-9]+)$"
)
_READ_BY_TEMPLATE = re.compile(r"/idp/\$\{MainStackName\}/(?P<name>[A-Za-z0-9]+)")
_SUB_VARIABLE = re.compile(r"\$\{(?P<var>[^}!][^}]*)\}")
_NO_CHANGES = ("didn't contain changes", "No updates are to be performed")


def parameter_name(host: str, name: str) -> str:
    return f"{ROOT}/{host}/{name}"


def _name_of(host: str, parameter: str) -> Optional[str]:
    prefix = f"{ROOT}/{host}/"
    if not parameter.startswith(prefix):
        return None
    name = parameter[len(prefix) :]
    if not name or "/" in name or name == CONTRACT_VERSION_NAME:
        return None
    return name


def _error_code(error: Exception) -> str:
    response = getattr(error, "response", None) or {}
    return str((response.get("Error") or {}).get("Code") or type(error).__name__)


def _error_text(error: Exception) -> str:
    response = getattr(error, "response", None) or {}
    message = (response.get("Error") or {}).get("Message")
    return f"{_error_code(error)}: {message}" if message else str(error)


# --------------------------------------------------------------------------- #
# What changes
# --------------------------------------------------------------------------- #


@dataclass
class ValueChange:
    """How one host value changes."""

    name: str
    certainty: str
    reason: str
    #: The new value, where the change set or plan states it.
    new_value: Optional[str] = None

    def text(self) -> str:
        if self.certainty == REMOVED:
            return f"{self.name}: removed ({self.reason})"
        if self.new_value is not None:
            return (
                f"{self.name}: {self.certainty} to {self.new_value!r} ({self.reason})"
            )
        return f"{self.name}: {self.certainty}, new value unknown until deploy ({self.reason})"


def _merge(changes: Dict[str, ValueChange], change: ValueChange) -> None:
    """Keep the strongest finding for a name."""
    current = changes.get(change.name)
    if current is None or _RANK[change.certainty] > _RANK[current.certainty]:
        changes[change.name] = change
    elif (
        _RANK[change.certainty] == _RANK[current.certainty]
        and current.new_value is None
        and change.new_value is not None
    ):
        changes[change.name] = change


@dataclass
class Prediction:
    """The host values an update changes, and whether that answer is complete."""

    changes: Dict[str, ValueChange] = field(default_factory=dict)
    #: Why parts of the update could not be read. Non-empty means a value not in
    #: ``changes`` may still change: the prediction is not certain.
    gaps: List[str] = field(default_factory=list)
    #: The names a gap covers, when it can be bounded; ``None`` when it cannot.
    uncertain_names: Optional[Set[str]] = field(default_factory=set)

    @property
    def complete(self) -> bool:
        return not self.gaps


def _intrinsic(node: Any) -> Optional[Tuple[str, Any]]:
    """``(function, argument)`` of a one-key intrinsic, in either spelling."""
    if not (isinstance(node, dict) and len(node) == 1):
        return None
    ((key, value),) = node.items()
    if not isinstance(key, str):
        return None
    if key.startswith("!"):
        key = key[1:]
    elif key.startswith("Fn::"):
        key = key[4:]
    elif key != "Ref":
        return None
    return key, value


def _sub_text(node: Any) -> Optional[str]:
    found = _intrinsic(node)
    if found and found[0] == "Sub" and isinstance(found[1], str):
        return found[1]
    return None


def dependencies(value: Any) -> Set[str]:
    """The parameters and resources a property value refers to (pseudo-parameters
    and condition names excluded)."""
    out: Set[str] = set()
    found = _intrinsic(value)
    if found is not None:
        function, argument = found
        if function == "Ref" and isinstance(argument, str):
            out.add(argument)
            return {d for d in out if not d.startswith("AWS::")}
        if function == "GetAtt":
            target = argument.split(".", 1)[0] if isinstance(argument, str) else None
            if isinstance(argument, list) and argument:
                target = argument[0]
            if isinstance(target, str):
                out.add(target)
            return out
        if function == "Sub":
            text, variables = (
                (argument, {}) if isinstance(argument, str) else (None, {})
            )
            if isinstance(argument, list) and argument:
                text = argument[0]
                variables = argument[1] if len(argument) > 1 else {}
            for match in _SUB_VARIABLE.finditer(text or ""):
                variable = match.group("var").split(".", 1)[0]
                if variable not in (variables or {}) and not variable.startswith(
                    "AWS::"
                ):
                    out.add(variable)
            if isinstance(variables, dict):
                for item in variables.values():
                    out |= dependencies(item)
            return out
        if function == "If" and isinstance(argument, list):
            for item in argument[1:]:
                out |= dependencies(item)
            return out
        return dependencies(argument)
    if isinstance(value, dict):
        for item in value.values():
            out |= dependencies(item)
    elif isinstance(value, list):
        for item in value:
            out |= dependencies(item)
    return out


@dataclass
class HostParameter:
    logical_id: str
    name: str
    dependencies: Set[str]
    literal: Optional[str]


def host_parameters(document: Dict[str, Any]) -> Dict[str, HostParameter]:
    """``logical id -> HostParameter`` for every host-value parameter a template
    declares (``/idp/${AWS::StackName}/<Name>`` in the root template,
    ``/idp/${MainStackName}/<Name>`` in a nested one). The contract version is not a
    host value and is left out."""
    out: Dict[str, HostParameter] = {}
    for logical_id, resource in ((document or {}).get("Resources") or {}).items():
        if (
            not isinstance(resource, dict)
            or resource.get("Type") != "AWS::SSM::Parameter"
        ):
            continue
        properties = resource.get("Properties") or {}
        text = _sub_text(properties.get("Name"))
        match = _NAME_IN_TEMPLATE.match(text or "")
        if not match or match.group("name") == CONTRACT_VERSION_NAME:
            continue
        value = properties.get("Value")
        out[str(logical_id)] = HostParameter(
            logical_id=str(logical_id),
            name=match.group("name"),
            dependencies=dependencies(value),
            literal=str(value) if isinstance(value, (str, int, float)) else None,
        )
    return out


def _load(body: Any) -> Dict[str, Any]:
    if isinstance(body, dict):
        return body
    from idp_sdk._core.cfn_yaml import load_cfn_yaml

    text = str(body or "")
    try:
        loaded = json.loads(text)
    except ValueError:
        loaded = load_cfn_yaml(text)
    return loaded if isinstance(loaded, dict) else {}


def _describe_change_set(cfn: Any, change_set: str, stack: str) -> Dict[str, Any]:
    """Every page of DescribeChangeSet, with the changes joined."""
    changes: List[Dict[str, Any]] = []
    token = None
    first: Dict[str, Any] = {}
    while True:
        params: Dict[str, Any] = {"ChangeSetName": change_set, "StackName": stack}
        if token:
            params["NextToken"] = token
        page = cfn.describe_change_set(**params)
        if not first:
            first = page
        changes.extend(page.get("Changes") or [])
        token = page.get("NextToken")
        if not token:
            break
    return {**first, "Changes": changes}


def _verdict(evaluation: Optional[str]) -> str:
    return WILL_CHANGE if evaluation == "Static" else MAY_CHANGE


def changes_from_change_set(
    cfn: Any,
    change_set_id: str,
    stack_id: str,
    host: str,
    incoming: Optional[Dict[str, str]] = None,
    _prediction: Optional[Prediction] = None,
) -> Prediction:
    """Read a change set of a host update (created with ``IncludeNestedStacks``) and
    every nested change set below it.

    For each host-value parameter of each changing stack (from the template the
    change set would deploy, ``GetTemplate(ChangeSetName=...)``) a value changes when:

    * the parameter's own change is a ``Remove``, a replacement, or a ``Modify`` whose
      details name its ``Value``; ``Static`` evaluation is ``will change`` and
      ``Dynamic`` is ``may change``;
    * a resource its value refers to is replaced (``will change``, or ``may change``
      for a conditional replacement), or modified while the value reads one of its
      attributes (``may change``);
    * a stack parameter its value refers to is changed by the parent stack's change
      set (``incoming``: parameter name -> evaluation).

    A stack the change set does not modify changes nothing, so its values are
    certain. A nested change set or template that cannot be read is recorded in
    ``gaps`` and makes the answer uncertain.
    """
    prediction = _prediction if _prediction is not None else Prediction()
    incoming = incoming or {}
    described = _describe_change_set(cfn, change_set_id, stack_id)
    try:
        template = cfn.get_template(
            StackName=stack_id, ChangeSetName=change_set_id, TemplateStage="Original"
        ).get("TemplateBody")
        parameters = host_parameters(_load(template))
    except (ClientError, BotoCoreError, ValueError) as error:
        parameters = None
        prediction.gaps.append(
            f"the template of {stack_id} in the change set cannot be read "
            f"({_error_text(error) if isinstance(error, Exception) else error}); "
            "a value that stack publishes may change without being named here"
        )
        prediction.uncertain_names = None
    by_id = {
        str(c.get("ResourceChange", {}).get("LogicalResourceId")): c.get(
            "ResourceChange"
        )
        or {}
        for c in described.get("Changes") or []
    }

    for logical_id, parameter in (parameters or {}).items():
        own = by_id.get(logical_id)
        if own:
            action = own.get("Action")
            if action == "Remove":
                _merge(
                    prediction.changes,
                    ValueChange(parameter.name, REMOVED, f"{logical_id} is removed"),
                )
                continue
            if action == "Dynamic":
                _merge(
                    prediction.changes,
                    ValueChange(
                        parameter.name,
                        MAY_CHANGE,
                        f"CloudFormation cannot tell yet what happens to {logical_id}",
                    ),
                )
            elif action == "Modify":
                if own.get("Replacement") in ("True", "Conditional"):
                    _merge(
                        prediction.changes,
                        ValueChange(
                            parameter.name,
                            WILL_CHANGE
                            if own.get("Replacement") == "True"
                            else MAY_CHANGE,
                            f"{logical_id} is replaced",
                            parameter.literal,
                        ),
                    )
                for detail in own.get("Details") or []:
                    target = detail.get("Target") or {}
                    if (
                        target.get("Attribute") == "Properties"
                        and target.get("Name") == "Value"
                    ):
                        certainty = _verdict(detail.get("Evaluation"))
                        cause = (
                            detail.get("CausingEntity")
                            or detail.get("ChangeSource")
                            or "the template"
                        )
                        _merge(
                            prediction.changes,
                            ValueChange(
                                parameter.name,
                                certainty,
                                f"{logical_id}'s Value changes ({cause})",
                                parameter.literal if certainty == WILL_CHANGE else None,
                            ),
                        )
        for dependency in sorted(parameter.dependencies):
            if dependency in incoming:
                _merge(
                    prediction.changes,
                    ValueChange(
                        parameter.name,
                        _verdict(incoming[dependency]),
                        f"the stack parameter {dependency} it mirrors changes",
                    ),
                )
                continue
            mirrored = by_id.get(dependency)
            if not mirrored:
                continue
            replacement = mirrored.get("Replacement")
            if mirrored.get("Action") == "Remove":
                certainty, why = (
                    WILL_CHANGE,
                    f"{dependency}, which it mirrors, is removed",
                )
            elif replacement == "True":
                certainty, why = (
                    WILL_CHANGE,
                    f"{dependency}, which it mirrors, is replaced",
                )
            elif replacement == "Conditional" or mirrored.get("Action") == "Dynamic":
                certainty, why = (
                    MAY_CHANGE,
                    f"{dependency}, which it mirrors, may be replaced",
                )
            elif mirrored.get("Action") == "Modify":
                certainty, why = (
                    MAY_CHANGE,
                    f"{dependency}, which it mirrors, is modified",
                )
            else:
                continue
            _merge(prediction.changes, ValueChange(parameter.name, certainty, why))

    for logical_id, change in by_id.items():
        if change.get("ResourceType") != "AWS::CloudFormation::Stack":
            continue
        nested_set = change.get("ChangeSetId")
        nested_stack = change.get("PhysicalResourceId")
        if change.get("Action") == "Remove":
            prediction.gaps.append(
                f"the nested stack {logical_id} is removed; any value it publishes is "
                "removed with it"
            )
            prediction.uncertain_names = None
            continue
        if not nested_set or not nested_stack:
            if change.get("Action") == "Modify":
                prediction.gaps.append(
                    f"the change set holds no nested change set for {logical_id}; a "
                    "value it publishes may change without being named here"
                )
                prediction.uncertain_names = None
            continue
        passed = {}
        for detail in change.get("Details") or []:
            target = detail.get("Target") or {}
            if target.get("Attribute") == "Parameters" and target.get("Name"):
                name = str(target["Name"])
                if passed.get(name) != "Static":
                    passed[name] = detail.get("Evaluation") or "Dynamic"
        try:
            changes_from_change_set(
                cfn, nested_set, nested_stack, host, passed, _prediction=prediction
            )
        except (ClientError, BotoCoreError) as error:
            prediction.gaps.append(
                f"the nested change set of {logical_id} cannot be read "
                f"({_error_text(error)}); a value it publishes may change without "
                "being named here"
            )
            prediction.uncertain_names = None
    return prediction


def change_set_name() -> str:
    return f"idp-host-values-{int(time.time())}"


def create_host_change_set(
    cfn: Any,
    stack_name: str,
    template: Dict[str, str],
    parameters: List[Dict[str, Any]],
    wait_seconds: int = 900,
) -> Tuple[Optional[str], Optional[str], str]:
    """Create a change set of the host update and wait for it.

    ``template`` is ``{"TemplateURL": ...}`` or ``{"TemplateBody": ...}``. Returns
    ``(change set id, stack id, status reason)``; the id is None when the change set
    holds no changes, which CloudFormation reports as a failed change set.
    Raises ``RuntimeError`` for any other failure.
    """
    response = cfn.create_change_set(
        StackName=stack_name,
        ChangeSetName=change_set_name(),
        ChangeSetType="UPDATE",
        Parameters=parameters,
        Capabilities=CAPABILITIES,
        IncludeNestedStacks=True,
        Description="idp-cli pre-flight: which host values this update changes",
        **template,
    )
    change_set_id = response["Id"]
    stack_id = response.get("StackId") or stack_name
    deadline = time.monotonic() + wait_seconds
    while True:
        described = cfn.describe_change_set(
            ChangeSetName=change_set_id, StackName=stack_id
        )
        status = described.get("Status")
        reason = str(described.get("StatusReason") or "")
        if status == "CREATE_COMPLETE":
            return change_set_id, stack_id, reason
        if status == "FAILED":
            if any(marker in reason for marker in _NO_CHANGES):
                delete_change_set(cfn, change_set_id, stack_id)
                return None, stack_id, reason
            delete_change_set(cfn, change_set_id, stack_id)
            raise RuntimeError(f"the change set of the update failed: {reason}")
        if time.monotonic() > deadline:
            delete_change_set(cfn, change_set_id, stack_id)
            raise RuntimeError(
                f"the change set of the update did not complete in {wait_seconds} s"
            )
        time.sleep(5)


def delete_change_set(cfn: Any, change_set_id: str, stack_id: str) -> None:
    try:
        cfn.delete_change_set(ChangeSetName=change_set_id, StackName=stack_id)
    except (ClientError, BotoCoreError):
        pass  # a leftover change set changes nothing, and expires with the stack


def update_parameters(
    current: Iterable[str], declared: Optional[Set[str]], given: Dict[str, str]
) -> List[Dict[str, Any]]:
    """The Parameters of an update: each given value, every other parameter of the
    stack at its previous value, and none the new template does not declare (the
    rule ``StackDeployer.deploy_stack`` applies)."""
    out: List[Dict[str, Any]] = []
    current = list(current)
    for key in current:
        if declared is not None and key not in declared:
            continue
        if key in given:
            out.append({"ParameterKey": key, "ParameterValue": given[key]})
        else:
            out.append({"ParameterKey": key, "UsePreviousValue": True})
    for key, value in given.items():
        if key not in current:
            out.append({"ParameterKey": key, "ParameterValue": value})
    return out


def changes_from_terraform_plan(plan: Dict[str, Any], host: str) -> Prediction:
    """Read ``terraform show -json <planfile>`` for the host-value parameters
    (``aws_ssm_parameter`` resources named ``/idp/<host>/<Name>``).

    An ``update`` or a replacement whose ``value`` is known reports the new value
    (and is no change when it equals the old one); one the plan marks unknown
    (``after_unknown``) is ``will change, new value unknown until deploy``, because
    Terraform plans an unknown value only for an attribute it will set again. A
    ``delete`` alone is ``removed``.
    """
    prediction = Prediction()
    for change in plan.get("resource_changes") or []:
        if change.get("type") != "aws_ssm_parameter":
            continue
        body = change.get("change") or {}
        actions = list(body.get("actions") or [])
        if actions in (["no-op"], ["read"]):
            continue
        before = body.get("before") or {}
        after = body.get("after") or {}
        unknown = body.get("after_unknown") or {}
        name = _name_of(host, str(before.get("name") or after.get("name") or ""))
        if name is None:
            continue
        address = str(change.get("address") or "")
        if actions == ["delete"]:
            _merge(
                prediction.changes, ValueChange(name, REMOVED, f"{address} is deleted")
            )
            continue
        if actions == ["create"]:
            continue  # a value no installed extension can have read yet
        if unknown.get("value") is True or "value" not in after:
            _merge(
                prediction.changes,
                ValueChange(
                    name, WILL_CHANGE, f"{address} is set to a value computed at apply"
                ),
            )
            continue
        new = after.get("value")
        if "delete" not in actions and new == before.get("value"):
            continue
        _merge(
            prediction.changes,
            ValueChange(
                name,
                WILL_CHANGE,
                f"{address} is {'replaced' if 'delete' in actions else 'updated'}",
                None if new is None else str(new),
            ),
        )
    return prediction


# --------------------------------------------------------------------------- #
# The installed extensions
# --------------------------------------------------------------------------- #


@dataclass
class Extension:
    feature_id: str
    stack_name: str
    stack_id: str
    region: str
    #: The names the extension reads: its recorded hostValues and every name its
    #: running template refers to. None when neither could be read.
    host_values: Optional[List[str]] = None
    recorded_host_values: Optional[List[str]] = None
    deployer: str = "cloudformation"
    #: HostValueSource of the running stack (``ssm``, ``exports``), None when the
    #: template has no such parameter (an extension before 0.7.0, which imports
    #: exports), "" when the stack could not be read.
    source: Optional[str] = ""
    status: str = ""
    #: The stack's LastUpdatedTime, or its CreationTime.
    last_applied: Optional[datetime] = None
    template_body: Optional[str] = None
    problem: Optional[str] = None

    @property
    def terraform(self) -> bool:
        return self.deployer == DEPLOYER_TERRAFORM or self.stack_id.endswith(
            TERRAFORM_STACK_ID_SUFFIX
        )


def installed_features_table(ssm: Any, host: str) -> str:
    name = INSTALLED_FEATURES_PARAMETER.format(host=host)
    return str(ssm.get_parameter(Name=name)["Parameter"]["Value"])


def registrations(ssm: Any, ddb: Any, host: str) -> List[Dict[str, Any]]:
    """Every row of the host's InstalledFeatures table."""
    table = installed_features_table(ssm, host)
    items: List[Dict[str, Any]] = []
    for page in ddb.get_paginator("scan").paginate(TableName=table):
        items.extend(page.get("Items") or [])
    return [_plain(item) for item in items]


def _plain(value: Any) -> Any:
    """A low-level DynamoDB attribute map as plain Python."""
    if isinstance(value, dict) and len(value) == 1:
        ((kind, inner),) = value.items()
        if kind == "S" or kind == "N":
            return inner
        if kind == "BOOL":
            return bool(inner)
        if kind == "NULL":
            return None
        if kind == "L":
            return [_plain(v) for v in inner]
        if kind == "M":
            return {k: _plain(v) for k, v in inner.items()}
        if kind == "SS":
            return list(inner)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


def template_body(cfn: Any, stack_id: str) -> str:
    """The template a stack runs now, as it was submitted."""
    body = cfn.get_template(StackName=stack_id, TemplateStage="Original")[
        "TemplateBody"
    ]
    return body if isinstance(body, str) else json.dumps(body)


def names_read_by_template(text: str) -> Set[str]:
    return {m.group("name") for m in _READ_BY_TEMPLATE.finditer(text or "")} - {
        CONTRACT_VERSION_NAME
    }


def load_extension(cfn: Any, row: Dict[str, Any], host_region: str) -> Extension:
    """An installed extension, with its stack read where it has one."""
    recorded = row.get("hostValues")
    recorded_list = (
        sorted(str(v) for v in recorded) if isinstance(recorded, list) else None
    )
    artifact = row.get("artifact") if isinstance(row.get("artifact"), dict) else {}
    extension = Extension(
        feature_id=str(row.get("featureId") or ""),
        stack_name=str(row.get("stackName") or ""),
        stack_id=str(row.get("stackId") or row.get("stackName") or ""),
        region=str(row.get("stackRegion") or host_region),
        recorded_host_values=recorded_list,
        host_values=list(recorded_list) if recorded_list is not None else None,
        deployer=str((artifact or {}).get("deployer") or "cloudformation"),
    )
    if extension.terraform:
        extension.source = None
        return extension
    try:
        stacks = cfn.describe_stacks(StackName=extension.stack_id).get("Stacks") or []
    except (ClientError, BotoCoreError) as error:
        extension.problem = (
            f"its stack {extension.stack_name} cannot be read ({_error_text(error)})"
        )
        return extension
    if not stacks:
        extension.problem = f"its stack {extension.stack_name} does not exist"
        return extension
    stack = stacks[0]
    extension.status = str(stack.get("StackStatus") or "")
    extension.stack_id = str(stack.get("StackId") or extension.stack_id)
    extension.last_applied = stack.get("LastUpdatedTime") or stack.get("CreationTime")
    parameters = {
        p.get("ParameterKey"): p.get("ParameterValue")
        for p in stack.get("Parameters") or []
    }
    extension.source = (
        parameters.get(SOURCE_PARAMETER) if SOURCE_PARAMETER in parameters else None
    )
    try:
        extension.template_body = template_body(cfn, extension.stack_id)
    except (ClientError, BotoCoreError) as error:
        extension.problem = (
            f"the template its stack runs cannot be read ({_error_text(error)}); "
            "cloudformation:GetTemplate is needed to apply it again"
        )
        return extension
    read = names_read_by_template(extension.template_body)
    extension.host_values = sorted(set(extension.host_values or []) | read)
    return extension


def load_extensions(
    cfn_for: Callable[[str], Any], rows: List[Dict[str, Any]], host_region: str
) -> List[Extension]:
    if not rows:
        return []
    with ThreadPoolExecutor(min(8, len(rows))) as pool:
        return list(
            pool.map(
                lambda row: load_extension(
                    cfn_for(str(row.get("stackRegion") or host_region)),
                    row,
                    host_region,
                ),
                rows,
            )
        )


# --------------------------------------------------------------------------- #
# Who is affected, and can they be applied again
# --------------------------------------------------------------------------- #

#: deployer -> fn(extension, host) -> ReapplyResult. A Terraform-deployed extension
#: is re-applied by the function registered for "terraform" (the Terraform install
#: path registers one); with none it is refused.
_REAPPLIERS: Dict[str, Callable[..., "ReapplyResult"]] = {}


def register_reapplier(deployer: str, function: Callable[..., "ReapplyResult"]) -> None:
    _REAPPLIERS[deployer] = function


def terraform_command(extension: Extension) -> str:
    return (
        f"terraform -chdir=<the root configuration of {extension.stack_name}> apply "
        "(Terraform reads the host values again at every plan)"
    )


@dataclass
class Affected:
    extension: Extension
    names: List[str]
    #: Why it cannot be applied again after the update; None when it can.
    problem: Optional[str] = None
    #: A note that does not stop it (it already holds a stale value, say).
    note: Optional[str] = None


@dataclass
class HostValuePlan:
    """The host-value part of an upgrade pre-flight."""

    host: str
    prediction: Prediction = field(default_factory=Prediction)
    extensions: List[Extension] = field(default_factory=list)
    affected: List[Affected] = field(default_factory=list)
    #: Refusals the override does not lift (CloudFormation would refuse anyway).
    hard_refusals: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    #: The values the host publishes before the update, for the re-apply.
    before: Optional[Dict[str, str]] = None
    #: Whether the pre-flight ran at all; False when it could not.
    ran: bool = True

    @property
    def blocked(self) -> List[Affected]:
        return [a for a in self.affected if a.problem]

    @property
    def refusals(self) -> List[str]:
        return self.hard_refusals + [
            f"{a.extension.feature_id} ({a.extension.stack_name}) reads "
            f"{', '.join(a.names)}, which this update changes, and cannot be applied "
            f"again after it: {a.problem}"
            for a in self.blocked
        ]

    def ok(self, allow_stale: bool = False) -> bool:
        return not self.hard_refusals and (allow_stale or not self.blocked)

    def stale_lines(self) -> List[str]:
        """What the override leaves stale, one line per extension."""
        return [
            f"{a.extension.feature_id} ({a.extension.stack_name}) keeps its current "
            f"value of {', '.join(a.names)}"
            for a in self.blocked
        ]

    def lines(self) -> List[str]:
        out: List[str] = []
        if not self.ran:
            out.extend(f"Note: {n}" for n in self.notes)
            return out
        changes = self.prediction.changes
        if changes:
            out.append("Host values this update changes:")
            out.extend(f"  {changes[n].text()}" for n in sorted(changes))
        elif self.prediction.complete:
            out.append("This update changes no host value extensions read.")
        for gap in self.prediction.gaps:
            out.append(f"Note: {gap}")
        for affected in self.affected:
            names = ", ".join(affected.names)
            if affected.problem:
                continue
            out.append(
                f"{affected.extension.feature_id} ({affected.extension.stack_name}) reads "
                f"{names}; it is applied again with its current template after the "
                "update"
            )
            if affected.note:
                out.append(f"Note: {affected.note}")
        out.extend(f"Note: {n}" for n in self.notes)
        out.extend(f"Refused: {r}" for r in self.refusals)
        return out


def _can_reapply(extension: Extension) -> Optional[str]:
    if extension.terraform:
        if DEPLOYER_TERRAFORM in _REAPPLIERS:
            return None
        return (
            "it was installed with Terraform, which this idp-cli cannot re-apply; "
            f"run {terraform_command(extension)} after the update"
        )
    if extension.problem:
        return extension.problem
    if extension.status not in STABLE_STATUSES:
        return (
            f"its stack is in {extension.status}; an update can start only from "
            f"{', '.join(sorted(STABLE_STATUSES))}"
        )
    return None


def assess(
    cfn: Any,
    host: str,
    prediction: Prediction,
    extensions: List[Extension],
) -> HostValuePlan:
    """Name every installed extension the predicted changes affect.

    * ``ssm``: affected; refused when it cannot be applied again (no stack, no
      ``GetTemplate``, a stack mid-operation, a Terraform install with no reapplier).
    * ``exports`` or no ``HostValueSource``: it imports ``<host>-<Name>``.
      CloudFormation refuses an update that changes an imported export's value, so a
      ``will change`` value it imports is a refusal the override does not lift; a
      ``may change`` one is a note. ``ListImports`` finds every importer, registered
      or not.
    * an extension whose names could not be read at all is treated as reading every
      changing value.
    """
    plan = HostValuePlan(host=host, prediction=prediction, extensions=extensions)
    changing = prediction.changes
    uncertain = prediction.uncertain_names
    for extension in extensions:
        names = extension.host_values
        if names is None:
            read = sorted(changing)
            if not extension.terraform and extension.source is not None:
                plan.notes.append(
                    f"{extension.feature_id} ({extension.stack_name}) recorded no host "
                    "values and its template could not be read, so it is treated as "
                    "reading every value this update changes"
                )
        else:
            read = sorted(set(names) & set(changing))
        if extension.source in (None, SOURCE_EXPORTS) and not extension.terraform:
            continue  # import-based; handled by ListImports below
        if not read:
            if (
                not prediction.complete
                and names
                and (uncertain is None or set(names) & uncertain)
            ):
                plan.notes.append(
                    f"{extension.feature_id} ({extension.stack_name}) reads "
                    f"{', '.join(names)}; part of the update could not be read, so "
                    "whether they change is not known until after it (the re-apply "
                    "compares the values before and after)"
                )
            continue
        plan.affected.append(Affected(extension, read, _can_reapply(extension)))

    for name in sorted(changing):
        change = changing[name]
        export = f"{host}-{name}"
        try:
            importers = _list_imports(cfn, export)
        except (ClientError, BotoCoreError) as error:
            plan.notes.append(
                f"the stacks importing {export} cannot be listed ({_error_text(error)})"
            )
            continue
        if not importers:
            continue
        if change.certainty == MAY_CHANGE:
            plan.notes.append(
                f"{', '.join(importers)} import{'s' if len(importers) == 1 else ''} "
                f"{export}, which this update may change; if it does, CloudFormation "
                "refuses the update and rolls it back. Switching an extension to "
                "HostValueSource=ssm first avoids that: "
                f"idp-cli upgrade reapply-extensions --stack-name {host} --extension "
                "<feature id> --host-value-source ssm"
            )
        else:
            plan.hard_refusals.append(
                f"{', '.join(importers)} import{'s' if len(importers) == 1 else ''} "
                f"{export}, which this update {'removes' if change.certainty == REMOVED else 'changes'}, "
                "and CloudFormation refuses an update that changes an export another "
                "stack imports. For an extension of 0.7.0 or later, switch it to "
                "Parameter Store first (replaces nothing while the values are equal): "
                f"idp-cli upgrade reapply-extensions --stack-name {host} --extension "
                "<feature id> --host-value-source ssm"
            )
    return plan


def _list_imports(cfn: Any, export: str) -> List[str]:
    names: List[str] = []
    token = None
    while True:
        params: Dict[str, Any] = {"ExportName": export}
        if token:
            params["NextToken"] = token
        try:
            response = cfn.list_imports(**params)
        except ClientError as error:
            message = str(error.response.get("Error", {}).get("Message", ""))
            if "not imported" in message or "does not exist" in message:
                return names
            raise
        names.extend(response.get("Imports") or [])
        token = response.get("NextToken")
        if not token:
            return sorted(set(names))


# --------------------------------------------------------------------------- #
# Applying an extension again
# --------------------------------------------------------------------------- #


def stage_template(
    s3: Any, bucket: str, region: str, extension: Extension, body: str
) -> Tuple[str, str]:
    """Put the template in S3; return its key and the HTTPS URL CloudFormation reads."""
    stamp = time.strftime("%Y%m%d%H%M%S", time.gmtime())
    key = f"idp-cli/host-value-reapply/{extension.stack_name}/{stamp}-{int(time.time() * 1000) % 1000:03d}.template"
    s3.put_object(
        Bucket=bucket, Key=key, Body=body.encode("utf-8"), ServerSideEncryption="AES256"
    )
    return key, f"https://s3.{region}.amazonaws.com/{bucket}/{key}"


def _template_argument(
    s3: Any, bucket: Optional[str], region: str, extension: Extension, body: str
) -> Tuple[Dict[str, str], Optional[str]]:
    if len(body.encode("utf-8")) <= INLINE_TEMPLATE_LIMIT or not bucket:
        return {"TemplateBody": body}, None
    key, url = stage_template(s3, bucket, region, extension, body)
    return {"TemplateURL": url}, key


def _parameters_for(
    cfn: Any, extension: Extension, source: Optional[str]
) -> List[Dict[str, Any]]:
    stack = cfn.describe_stacks(StackName=extension.stack_id)["Stacks"][0]
    out: List[Dict[str, Any]] = []
    for parameter in stack.get("Parameters") or []:
        key = parameter["ParameterKey"]
        if key == SOURCE_PARAMETER and source:
            out.append({"ParameterKey": key, "ParameterValue": source})
        else:
            out.append({"ParameterKey": key, "UsePreviousValue": True})
    return out


@dataclass
class ReapplyResult:
    feature_id: str
    stack_name: str
    #: ``updated``, ``unchanged`` (CloudFormation had nothing to update), ``failed``,
    #: ``refused`` (not attempted), ``skipped`` (no value it reads changed).
    outcome: str
    detail: str = ""
    names: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.outcome in ("updated", "unchanged", "skipped")

    def text(self) -> str:
        what = f" ({', '.join(self.names)})" if self.names else ""
        return f"{self.feature_id} ({self.stack_name}){what}: {self.outcome}" + (
            f" - {self.detail}" if self.detail else ""
        )


def rehearse(
    cfn: Any, s3: Any, bucket: Optional[str], region: str, extension: Extension
) -> Optional[str]:
    """Check that the extension can be applied again, without changing it: stage its
    running template and create (then delete) a change set of the update the re-apply
    would make. That exercises ``GetTemplate``, the staging bucket, the template's
    validity and ``CreateChangeSet`` with the stack's role, and CloudFormation
    resolving the host values with the caller's credentials. Returns why it cannot,
    or None."""
    body = extension.template_body or ""
    key = None
    try:
        template, key = _template_argument(s3, bucket, region, extension, body)
        response = cfn.create_change_set(
            StackName=extension.stack_id,
            ChangeSetName=f"idp-reapply-rehearsal-{int(time.time())}",
            ChangeSetType="UPDATE",
            Parameters=_parameters_for(cfn, extension, None),
            Capabilities=CAPABILITIES,
            Description="idp-cli pre-flight: rehearsal of the host-value re-apply",
            **template,
        )
    except (ClientError, BotoCoreError) as error:
        return f"the rehearsal of its update was refused ({_error_text(error)})"
    finally:
        if key and bucket:
            _delete_object(s3, bucket, key)
    change_set_id = response["Id"]
    try:
        deadline = time.monotonic() + 300
        while True:
            described = cfn.describe_change_set(
                ChangeSetName=change_set_id, StackName=extension.stack_id
            )
            status = described.get("Status")
            reason = str(described.get("StatusReason") or "")
            if status == "CREATE_COMPLETE":
                return None
            if status == "FAILED":
                if any(marker in reason for marker in _NO_CHANGES):
                    return None
                return f"the rehearsal of its update failed ({reason})"
            if time.monotonic() > deadline:
                return "the rehearsal of its update did not complete in 300 s"
            time.sleep(3)
    finally:
        delete_change_set(cfn, change_set_id, extension.stack_id)


def _delete_object(s3: Any, bucket: str, key: str) -> None:
    try:
        s3.delete_object(Bucket=bucket, Key=key)
    except (ClientError, BotoCoreError):
        pass  # a staged copy of a template holds nothing secret and changes nothing


def reapply(
    cfn: Any,
    s3: Any,
    bucket: Optional[str],
    region: str,
    extension: Extension,
    names: Optional[List[str]] = None,
    source: Optional[str] = None,
    wait_seconds: int = 3600,
) -> ReapplyResult:
    """Update the extension's stack with the template it runs now and every
    parameter at its previous value (``source`` sets ``HostValueSource`` instead),
    and wait for it. The template is read again here, so a change made since the
    pre-flight is kept, never reverted."""
    result = ReapplyResult(
        extension.feature_id, extension.stack_name, "failed", names=list(names or [])
    )
    if extension.terraform:
        reapplier = _REAPPLIERS.get(DEPLOYER_TERRAFORM)
        if reapplier is None:
            result.outcome = "refused"
            result.detail = (
                "installed with Terraform, which this idp-cli cannot re-apply; run "
                + terraform_command(extension)
            )
            return result
        return reapplier(extension, names=names, source=source)
    key = None
    try:
        body = template_body(cfn, extension.stack_id)
        template, key = _template_argument(s3, bucket, region, extension, body)
        cfn.update_stack(
            StackName=extension.stack_id,
            Parameters=_parameters_for(cfn, extension, source),
            Capabilities=CAPABILITIES,
            **template,
        )
    except ClientError as error:
        if "No updates are to be performed" in str(error):
            result.outcome = "unchanged"
            result.detail = "CloudFormation found nothing to update"
        else:
            result.detail = _error_text(error)
        if key and bucket:
            _delete_object(s3, bucket, key)
        return result
    except BotoCoreError as error:
        result.detail = str(error)
        if key and bucket:
            _delete_object(s3, bucket, key)
        return result
    try:
        status, reason = _wait(cfn, extension.stack_id, wait_seconds)
    finally:
        if key and bucket:
            _delete_object(s3, bucket, key)
    if status == "UPDATE_COMPLETE":
        result.outcome = "updated"
        result.detail = "UPDATE_COMPLETE"
    else:
        result.detail = f"{status}: {reason}" if reason else status
    return result


def _wait(cfn: Any, stack_id: str, wait_seconds: int) -> Tuple[str, str]:
    deadline = time.monotonic() + wait_seconds
    while True:
        stack = cfn.describe_stacks(StackName=stack_id)["Stacks"][0]
        status = str(stack.get("StackStatus") or "")
        if not status.endswith("_IN_PROGRESS"):
            reason = str(stack.get("StackStatusReason") or "")
            if status != "UPDATE_COMPLETE" and not reason:
                reason = _first_failure(cfn, stack_id)
            return status, reason
        if time.monotonic() > deadline:
            return status, f"still in progress after {wait_seconds} s"
        time.sleep(10)


def _first_failure(cfn: Any, stack_id: str) -> str:
    try:
        events = cfn.describe_stack_events(StackName=stack_id).get("StackEvents") or []
    except (ClientError, BotoCoreError):
        return ""
    for event in reversed(events[:100]):
        if str(event.get("ResourceStatus", "")).endswith("_FAILED"):
            return f"{event.get('LogicalResourceId')}: {event.get('ResourceStatusReason', '')}"
    return ""


# --------------------------------------------------------------------------- #
# The values before and after
# --------------------------------------------------------------------------- #


def snapshot(ssm: Any, host: str) -> Dict[str, str]:
    """``name -> value`` of every host value the host publishes now."""
    out: Dict[str, str] = {}
    for page in ssm.get_paginator("get_parameters_by_path").paginate(
        Path=f"{ROOT}/{host}/", Recursive=False
    ):
        for parameter in page.get("Parameters") or []:
            name = _name_of(host, str(parameter.get("Name") or ""))
            if name is not None:
                out[name] = str(parameter.get("Value") or "")
    return out


def changed_names(before: Dict[str, str], after: Dict[str, str]) -> Set[str]:
    return {n for n in set(before) | set(after) if before.get(n) != after.get(n)}


def value_at(ssm: Any, name: str, when: datetime) -> Tuple[bool, Optional[str]]:
    """``(known, value)`` of a parameter at a moment, from its history."""
    history: List[Dict[str, Any]] = []
    for page in ssm.get_paginator("get_parameter_history").paginate(Name=name):
        history.extend(page.get("Parameters") or [])
    history.sort(key=lambda entry: entry.get("LastModifiedDate") or when)
    value: Optional[str] = None
    known = False
    for entry in history:
        modified = entry.get("LastModifiedDate")
        if modified is not None and modified <= when:
            value = str(entry.get("Value") or "")
            known = True
    return known, value


def stale_extensions(
    ssm: Any, host: str, extensions: List[Extension]
) -> List[Tuple[Extension, List[str], List[str]]]:
    """``(extension, stale names, unknown names)`` for every extension reading
    Parameter Store whose stack was last applied while a value it reads held
    something other than what the host publishes now.

    A name is unknown when its history holds no version from before that moment
    (SSM keeps the last 100 versions). An update that reused the stack's stored
    template moved ``last_applied`` without resolving anything again, which this
    cannot see."""
    current = snapshot(ssm, host)
    out = []
    for extension in extensions:
        if extension.source != SOURCE_SSM or not extension.host_values:
            continue
        if extension.last_applied is None:
            continue
        stale, unknown = [], []
        for name in extension.host_values:
            if name not in current:
                stale.append(name)
                continue
            known, value = value_at(
                ssm, parameter_name(host, name), extension.last_applied
            )
            if not known:
                unknown.append(name)
            elif value != current[name]:
                stale.append(name)
        if stale or unknown:
            out.append((extension, stale, unknown))
    return out
