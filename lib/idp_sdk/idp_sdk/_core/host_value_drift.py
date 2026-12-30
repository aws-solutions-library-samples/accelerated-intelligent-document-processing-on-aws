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

A Terraform-deployed extension (``idp-feature-cli deploy --terraform``) is recognised
by its registration's ``artifact.deployer``, which every registration records
(``idp_common.cfn.registration.artifact``), or by its stack id, which ends
``/terraform`` under the Terraform bridge. It reads its host values through
``aws_ssm_parameter`` data sources, which Terraform reads again at every plan, so
``terraform apply`` in its own root configuration re-applies it with the module it
runs now. That configuration is on the machine that installed it, so this module
does not run it: the extension is refused, with that command, unless a function has
been registered with :func:`register_reapplier`.
"""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple, Union

from botocore.exceptions import BotoCoreError, ClientError

from idp_sdk._core.stack_info import (
    CLIENT_VALUE_NAMES,
    CONTRACT_REVISION_NAME,
    DEPLOYMENT_TOOL_NAME,
)

#: The root every host's parameters sit under (idp_feature_sdk.host_values.ROOT).
ROOT = "/idp"
CONTRACT_VERSION_NAME = "ContractVersion"
#: The retired extension Terraform runner's state bucket and permissions boundary, and the
#: marketplace simulator's control endpoint: contract values the host publishes
#: under ``/idp/<host>/`` (``idp_feature_sdk.host_values``, which this package does
#: not import).
RUNNER_STATE_BUCKET_NAME = "ExtensionTerraformStateBucketName"
RUNNER_PERMISSIONS_BOUNDARY_NAME = "ExtensionTerraformPermissionsBoundaryArn"
SIMULATOR_CONTROL_ENDPOINT_NAME = "FeaturePlatformSimulatorControlEndpoint"
#: Names under ``/idp/<host>/`` that are not host values, so a change to one
#: cannot leave an extension on a stale value: the contract values
#: (``idp_feature_sdk.host_values.CONTRACT_NAMES``) and the client values idp-cli
#: reads (issue #2880).
NOT_HOST_VALUES = frozenset(
    (
        CONTRACT_VERSION_NAME,
        DEPLOYMENT_TOOL_NAME,
        CONTRACT_REVISION_NAME,
        *CLIENT_VALUE_NAMES,
        RUNNER_STATE_BUCKET_NAME,
        RUNNER_PERMISSIONS_BOUNDARY_NAME,
        SIMULATOR_CONTROL_ENDPOINT_NAME,
    )
)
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
    if not name or "/" in name or name in NOT_HOST_VALUES:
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


def references(value: Any) -> Dict[str, Set[str]]:
    """``name -> kinds``: what a property value refers to, and how. ``ref`` is a
    parameter's or resource's ``Ref``, ``attr`` an attribute of a resource
    (``GetAtt``, ``${Name.Attribute}``), ``condition`` the condition an ``Fn::If``
    (or ``Condition``) chooses by, and ``mapping`` a map ``Fn::FindInMap`` reads.
    Pseudo-parameters are left out; both branches of an ``Fn::If`` are read."""
    out: Dict[str, Set[str]] = {}

    def add(name: Any, kind: str) -> None:
        if isinstance(name, str) and name and not name.startswith("AWS::"):
            out.setdefault(name, set()).add(kind)

    def merge(other: Dict[str, Set[str]]) -> None:
        for name, kinds in other.items():
            out.setdefault(name, set()).update(kinds)

    found = _intrinsic(value)
    if found is not None:
        function, argument = found
        if function == "Ref":
            add(argument, "ref")
        elif function == "GetAtt":
            if isinstance(argument, str):
                add(argument.split(".", 1)[0], "attr")
            elif isinstance(argument, list) and argument:
                add(argument[0], "attr")
        elif function == "Sub":
            text: Any = argument
            variables: Any = {}
            if isinstance(argument, list) and argument:
                text = argument[0]
                variables = argument[1] if len(argument) > 1 else {}
            for match in _SUB_VARIABLE.finditer(text if isinstance(text, str) else ""):
                variable = match.group("var")
                head = variable.split(".", 1)[0]
                if isinstance(variables, dict) and head in variables:
                    continue
                add(head, "attr" if "." in variable else "ref")
            if isinstance(variables, dict):
                for item in variables.values():
                    merge(references(item))
        elif function == "If" and isinstance(argument, list):
            if argument:
                add(argument[0], "condition")
            for item in argument[1:]:
                merge(references(item))
        elif function == "Condition":
            add(argument, "condition")
        elif function == "FindInMap" and isinstance(argument, list):
            if argument:
                add(argument[0], "mapping")
            for item in argument[1:]:
                merge(references(item))
        else:
            merge(references(argument))
        return out
    if isinstance(value, dict) and len(value) == 1 and "Condition" in value:
        add(value["Condition"], "condition")
        return out
    if isinstance(value, dict):
        for item in value.values():
            merge(references(item))
    elif isinstance(value, list):
        for item in value:
            merge(references(item))
    return out


def dependencies(value: Any) -> Set[str]:
    """The parameters and resources a property value refers to."""
    return set(references(value))


@dataclass
class HostParameter:
    logical_id: str
    name: str
    dependencies: Set[str]
    literal: Optional[str]


def host_parameters(document: Dict[str, Any]) -> Dict[str, HostParameter]:
    """``logical id -> HostParameter`` for every host-value parameter a template
    declares (``/idp/${AWS::StackName}/<Name>`` in the root template,
    ``/idp/${MainStackName}/<Name>`` in a nested one). The contract version and
    revision and the client values (:data:`NOT_HOST_VALUES`) are not host values and
    are left out."""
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
        if not match or match.group("name") in NOT_HOST_VALUES:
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


#: ``(certainty, why)`` of one thing a value refers to.
Cause = Tuple[str, str]


def _strongest(causes: Iterable[Cause]) -> Optional[Cause]:
    best: Optional[Cause] = None
    for cause in causes:
        if best is None or _RANK[cause[0]] > _RANK[best[0]]:
            best = cause
    return best


@dataclass
class _Context:
    """What one stack's change set says, for working out what a value refers to."""

    by_id: Dict[str, Dict[str, Any]]
    incoming: Dict[str, Cause]
    #: The Conditions of the template the change set would deploy.
    conditions: Dict[str, Any] = field(default_factory=dict)
    #: The Mappings whose content differs between the running and the new template.
    changed_mappings: Set[str] = field(default_factory=set)
    #: The Conditions whose expression differs between the two templates.
    changed_conditions: Set[str] = field(default_factory=set)


def _cause(
    name: str, kinds: Set[str], context: _Context, seen: Set[str]
) -> Optional[Cause]:
    """How a value referring to ``name`` (``kinds``, see :func:`references`) is
    affected by the update, or None when it is not.

    A ``Ref`` of a resource modified in place keeps its physical id, so it is no
    change; an attribute of one may change; a removed, added or replaced resource
    gives a new value. A condition may choose another branch when anything it is
    built from changes, and a mapping read may return another value when its content
    changes."""
    causes: List[Cause] = []
    if "condition" in kinds and name in context.changed_conditions:
        causes.append(
            (MAY_CHANGE, f"the condition {name}, which chooses it, is changed")
        )
    if "condition" in kinds and name not in seen:
        inner = _value_cause(context.conditions.get(name), context, seen | {name})
        if inner is not None:
            causes.append(
                (
                    MAY_CHANGE,
                    f"the condition {name}, which chooses it, reads {inner[1]}",
                )
            )
    if "mapping" in kinds and name in context.changed_mappings:
        causes.append((MAY_CHANGE, f"the mapping {name}, which it reads, changes"))
    if kinds & {"ref", "attr"}:
        if name in context.incoming:
            causes.append(context.incoming[name])
        change = context.by_id.get(name)
        if change:
            action = change.get("Action")
            replacement = change.get("Replacement")
            if action == "Remove":
                causes.append((WILL_CHANGE, f"{name}, which it refers to, is removed"))
            elif action == "Add":
                causes.append(
                    (
                        WILL_CHANGE,
                        f"{name}, which it refers to, is created by the update",
                    )
                )
            elif replacement == "True":
                causes.append((WILL_CHANGE, f"{name}, which it refers to, is replaced"))
            elif replacement == "Conditional" or action == "Dynamic":
                causes.append(
                    (MAY_CHANGE, f"{name}, which it refers to, may be replaced")
                )
            elif action == "Modify" and "attr" in kinds:
                causes.append(
                    (MAY_CHANGE, f"{name}, an attribute of which it reads, is modified")
                )
    return _strongest(causes)


def _value_cause(
    value: Any, context: _Context, seen: Optional[Set[str]] = None
) -> Optional[Cause]:
    return _strongest(
        c
        for c in (
            _cause(name, kinds, context, seen or set())
            for name, kinds in sorted(references(value).items())
        )
        if c is not None
    )


def _changed_sections(
    old: Dict[str, Any], new: Dict[str, Any], section: str
) -> Set[str]:
    """The names in a template section (Mappings, Conditions) whose content
    differs between the running template and the one the update deploys."""
    old_items = (old or {}).get(section) or {}
    new_items = (new or {}).get(section) or {}
    return {
        n
        for n in set(old_items) | set(new_items)
        if old_items.get(n) != new_items.get(n)
    }


def changes_from_change_set(
    cfn: Any,
    change_set_id: str,
    stack_id: str,
    host: str,
    incoming: Optional[Dict[str, Cause]] = None,
    _prediction: Optional[Prediction] = None,
) -> Prediction:
    """Read a change set of a host update (created with ``IncludeNestedStacks``) and
    every nested change set below it.

    The answer is worked out from what each host-value parameter's value refers to,
    in the template the change set would deploy (``GetTemplate(ChangeSetName=...)``)
    compared with the template the stack runs now, and from the change set's entries
    for those things, because the entry of the parameter itself is not reliable:
    measured on a host update that changed one nested-stack parameter, every
    host-value parameter of that nested stack carried a ``Static``
    ``ParameterReference`` detail on its ``Value``, and most an ``Action`` of
    ``Dynamic``, whether its value changed or not; the ``DirectModification``
    detail's evaluation differed between change sets of the same update; and the
    parent's entry for the nested stack named the cause (``CausingEntity``) but not
    which parameter it fed. So a value:

    * is ``removed`` when its parameter is removed, or is in the running template
      and not in the new one;
    * ``will change`` when its literal changes (the new value is then known), when a
      resource it refers to is removed, added or replaced, or when a stack parameter
      it refers to is given a new value;
    * ``may change`` when its expression changes, when such a resource may be
      replaced or is modified in place while the value reads one of its attributes,
      when a condition that chooses it reads something that changes, or when a
      mapping it reads changes.

    A nested stack's parameters are worked out the same way from the values the
    parent passes them (``incoming``: parameter -> cause), and one whose expression
    in the parent changes may change; the root's come from ``incoming`` as the caller
    gives it (the stack parameters the update changes). A stack the change set does
    not modify changes nothing. A template or nested change set that cannot be read
    is recorded in ``gaps`` and makes the answer uncertain.
    """
    prediction = _prediction if _prediction is not None else Prediction()
    described = _describe_change_set(cfn, change_set_id, stack_id)
    document: Optional[Dict[str, Any]]
    try:
        template = cfn.get_template(
            StackName=stack_id, ChangeSetName=change_set_id, TemplateStage="Original"
        ).get("TemplateBody")
        document = _load(template)
    except (ClientError, BotoCoreError, ValueError) as error:
        document = None
        prediction.gaps.append(
            f"the template of {stack_id} in the change set cannot be read "
            f"({_error_text(error)}); a value that stack publishes, or passes to a "
            "nested stack, may change without being named here"
        )
    # The template the stack runs now, to tell a changed expression from an
    # unchanged one: CloudFormation's own detail for it is not stable.
    current: Optional[Dict[str, Any]] = None
    if document is not None:
        try:
            current = _load(
                cfn.get_template(StackName=stack_id, TemplateStage="Original").get(
                    "TemplateBody"
                )
            )
        except (ClientError, BotoCoreError, ValueError) as error:
            prediction.gaps.append(
                f"the template {stack_id} runs now cannot be read "
                f"({_error_text(error)}); a value whose expression the update changes "
                "may change without being named here"
            )
    context = _Context(
        by_id={
            str(c.get("ResourceChange", {}).get("LogicalResourceId")): c.get(
                "ResourceChange"
            )
            or {}
            for c in described.get("Changes") or []
        },
        incoming=dict(incoming or {}),
        conditions=dict((document or {}).get("Conditions") or {}),
        changed_mappings=_changed_sections(current or {}, document or {}, "Mappings")
        if current is not None
        else set(),
        changed_conditions=_changed_sections(
            current or {}, document or {}, "Conditions"
        )
        if current is not None
        else set(),
    )
    by_id = context.by_id
    resources = (document or {}).get("Resources") or {}
    current_resources = (current or {}).get("Resources") or {}

    new_parameters = host_parameters(document or {})
    if current is not None and document is not None:
        for logical_id, parameter in host_parameters(current).items():
            if logical_id not in new_parameters:
                _merge(
                    prediction.changes,
                    ValueChange(
                        parameter.name,
                        REMOVED,
                        f"{logical_id} is not in the template the update deploys",
                    ),
                )

    for logical_id, parameter in new_parameters.items():
        own = by_id.get(logical_id) or {}
        if own.get("Action") == "Remove":
            _merge(
                prediction.changes,
                ValueChange(parameter.name, REMOVED, f"{logical_id} is removed"),
            )
            continue
        if own.get("Replacement") == "True":
            _merge(
                prediction.changes,
                ValueChange(
                    parameter.name,
                    WILL_CHANGE,
                    f"{logical_id} is replaced",
                    parameter.literal,
                ),
            )
        value = ((resources.get(logical_id) or {}).get("Properties") or {}).get("Value")
        before = current_resources.get(logical_id)
        if current is not None and isinstance(before, dict):
            old = (before.get("Properties") or {}).get("Value")
            if old != value:
                literal = parameter.literal is not None
                _merge(
                    prediction.changes,
                    ValueChange(
                        parameter.name,
                        WILL_CHANGE if literal else MAY_CHANGE,
                        f"the update changes {logical_id}'s Value "
                        + ("literal" if literal else "expression"),
                        parameter.literal,
                    ),
                )
        cause = _value_cause(value, context)
        if cause is not None:
            _merge(prediction.changes, ValueChange(parameter.name, *cause))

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
            continue
        if change.get("Action") == "Add":
            continue  # a new nested stack publishes no value an extension has read
        if not nested_set or not nested_stack:
            prediction.gaps.append(
                f"the change set holds no nested change set for {logical_id}; a "
                "value it publishes may change without being named here"
            )
            continue
        passed: Dict[str, Cause] = {}
        if document is not None:
            given = ((resources.get(logical_id) or {}).get("Properties") or {}).get(
                "Parameters"
            ) or {}
            was = (
                (current_resources.get(logical_id) or {}).get("Properties") or {}
            ).get("Parameters") or {}
            if not isinstance(given, dict):
                given = {}
            if not isinstance(was, dict):
                was = {}
            for name in sorted(set(given) | set(was)):
                causes: List[Cause] = []
                cause = _value_cause(given.get(name), context)
                if cause is not None:
                    causes.append(
                        (cause[0], f"the parent passes {name} from {cause[1]}")
                    )
                if current is not None and given.get(name) != was.get(name):
                    causes.append(
                        (
                            MAY_CHANGE,
                            f"the parent passes {name} a different expression",
                        )
                    )
                strongest = _strongest(causes)
                if strongest is not None:
                    passed[str(name)] = strongest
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
    names = {m.group("name") for m in _READ_BY_TEMPLATE.finditer(text or "")}
    return names - NOT_HOST_VALUES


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

#: deployer -> fn(extension, names=..., source=...) -> ReapplyResult. Nothing in this
#: release registers one, so a Terraform-deployed extension is always refused with
#: the command to run; register_reapplier("terraform", ...) is the hook a Terraform
#: install path can supply one through.
_REAPPLIERS: Dict[str, Callable[..., "ReapplyResult"]] = {}


def register_reapplier(deployer: str, function: Callable[..., "ReapplyResult"]) -> None:
    _REAPPLIERS[deployer] = function


def terraform_command(extension: Extension) -> str:
    """The command that applies a Terraform-deployed extension again with the module
    it runs now: ``terraform apply`` in its root configuration, which
    ``idp-feature-cli deploy --terraform`` writes to
    ``./idp-feature-terraform/<stack name>`` unless given ``--terraform-dir``, and
    ``deploy-pack --terraform`` to ``<its --terraform-dir>/extension``. Re-running
    ``idp-feature-cli deploy --terraform`` would install the release its template URL
    names, which may be newer."""
    return (
        f"terraform -chdir=./idp-feature-terraform/{extension.stack_name} apply (tofu "
        "for an OpenTofu install) in the directory it was installed from, or in the "
        "--terraform-dir it was installed with, <dir>/extension for one installed by "
        "deploy-pack; Terraform reads the host values again at every plan"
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

    def lines(self, allow_stale: bool = False) -> List[str]:
        """The printable report. With ``allow_stale`` an extension that cannot be
        applied again is a ``Left stale:`` line rather than a refusal."""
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
        out.extend(f"Refused: {r}" for r in self.hard_refusals)
        blocked = self.refusals[len(self.hard_refusals) :]
        prefix = "Left stale: " if allow_stale else "Refused: "
        out.extend(f"{prefix}{r}" for r in blocked)
        return out


def _can_reapply(extension: Extension) -> Optional[str]:
    if extension.terraform:
        if DEPLOYER_TERRAFORM in _REAPPLIERS:
            return None
        return (
            "it was installed with Terraform, which this idp-cli cannot re-apply; "
            f"after the update, run {terraform_command(extension)}"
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
            if not prediction.complete and names:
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


#: The staging bucket, or a function that returns it (called only when a template is
#: too large to pass inline, so a run that stages nothing needs no bucket).
BucketArg = Union[None, str, Callable[[], str]]


class StagingError(RuntimeError):
    """A template too large to pass inline could not be staged in S3."""


def _s3_url(s3: Any, region: str, bucket: str, key: str) -> str:
    """The HTTPS URL CloudFormation reads the staged object from, from the S3
    client's own endpoint so that it is right in every partition."""
    endpoint = str(getattr(getattr(s3, "meta", None), "endpoint_url", "") or "")
    if not endpoint.startswith("https://"):
        suffix = "amazonaws.com.cn" if region.startswith("cn-") else "amazonaws.com"
        endpoint = f"https://s3.{region}.{suffix}"
    return f"{endpoint.rstrip('/')}/{bucket}/{key}"


def stage_template(
    s3: Any, bucket: str, region: str, extension: Extension, body: str
) -> Tuple[str, str]:
    """Put the template in S3; return its key and the HTTPS URL CloudFormation reads."""
    stamp = time.strftime("%Y%m%d%H%M%S", time.gmtime())
    key = (
        f"idp-cli/host-value-reapply/{extension.stack_name}/{stamp}-"
        f"{int(time.time() * 1000) % 1000:03d}.template"
    )
    s3.put_object(
        Bucket=bucket, Key=key, Body=body.encode("utf-8"), ServerSideEncryption="AES256"
    )
    return key, _s3_url(s3, region, bucket, key)


def _template_argument(
    s3: Any, bucket: BucketArg, region: str, extension: Extension, body: str
) -> Tuple[Dict[str, str], Optional[Tuple[str, str]]]:
    """``({"TemplateBody": ...} or {"TemplateURL": ...}, (bucket, key) staged)``."""
    if len(body.encode("utf-8")) <= INLINE_TEMPLATE_LIMIT:
        return {"TemplateBody": body}, None
    try:
        name = bucket() if callable(bucket) else bucket
        if not name:
            raise StagingError("no staging bucket was given")
        key, url = stage_template(s3, name, region, extension, body)
    except StagingError:
        raise
    except Exception as error:  # noqa: BLE001 - any failure to stage is reported as one
        raise StagingError(
            f"its template ({len(body.encode('utf-8'))} bytes) is over CloudFormation's "
            f"{INLINE_TEMPLATE_LIMIT}-byte inline limit and could not be staged in S3 "
            f"({_error_text(error)}); the idp-cli configuration bucket needs "
            "s3:PutObject, and s3:ListAllMyBuckets to be found (or s3:CreateBucket "
            "to be created)"
        ) from error
    return {"TemplateURL": url}, (name, key)


class SourceNotDeclared(ValueError):
    """The extension's template has no HostValueSource parameter to set."""


def _parameters_for(
    cfn: Any, extension: Extension, source: Optional[str], template: Dict[str, str]
) -> List[Dict[str, Any]]:
    """Every parameter of the stack at its previous value (``source`` sets
    ``HostValueSource`` instead), limited to the ones the template declares, which
    ``validate_template`` reads; the template is the one the stack runs, so that
    drops nothing unless the stack and its template disagree."""
    declared = {
        p.get("ParameterKey")
        for p in cfn.validate_template(**template).get("Parameters") or []
    }
    if source and SOURCE_PARAMETER not in declared:
        raise SourceNotDeclared(
            f"the template {extension.stack_name} runs declares no "
            f"{SOURCE_PARAMETER} parameter, so it reads host values through exports "
            "only; update it to a release of the extension that declares it first"
        )
    stack = cfn.describe_stacks(StackName=extension.stack_id)["Stacks"][0]
    out: List[Dict[str, Any]] = []
    for parameter in stack.get("Parameters") or []:
        key = parameter["ParameterKey"]
        if key not in declared:
            continue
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
    #: ``refused`` (not attempted), or ``skipped``: not attempted because the
    #: pre-flight found it cannot be applied again and the update went ahead
    #: anyway, so it is left holding the old value. ``ok`` is True for ``skipped``
    #: (nothing failed), so a caller that must know which extensions stay stale
    #: reads ``outcome``.
    outcome: str
    detail: str = ""
    names: List[str] = field(default_factory=list)
    #: The host-value references pinned to their current version in the template
    #: submitted (see pin_versions).
    pinned: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.outcome in ("updated", "unchanged", "skipped")

    def text(self) -> str:
        what = f" ({', '.join(self.names)})" if self.names else ""
        return f"{self.feature_id} ({self.stack_name}){what}: {self.outcome}" + (
            f" - {self.detail}" if self.detail else ""
        )


def rehearse(
    cfn: Any,
    s3: Any,
    bucket: "BucketArg",
    region: str,
    extension: Extension,
    pins: Optional[Dict[str, int]] = None,
) -> Optional[str]:
    """Check that the extension can be applied again, without changing it: stage its
    running template, with its host-value references pinned to ``pins`` as the
    re-apply will pin them, and create (then delete) a change set of that update.
    That exercises ``GetTemplate``, the staging bucket, the template's validity,
    ``CreateChangeSet`` with the stack's role, and CloudFormation resolving the pinned
    references with the caller's credentials. Returns why it cannot, or None."""
    body = extension.template_body or ""
    if pins:
        body, _ = pin_versions(body, pins)
    staged: Optional[Tuple[str, str]] = None
    try:
        template, staged = _template_argument(s3, bucket, region, extension, body)
        response = cfn.create_change_set(
            StackName=extension.stack_id,
            ChangeSetName=f"idp-reapply-rehearsal-{int(time.time())}",
            ChangeSetType="UPDATE",
            Parameters=_parameters_for(cfn, extension, None, template),
            Capabilities=CAPABILITIES,
            Description="idp-cli pre-flight: rehearsal of the host-value re-apply",
            **template,
        )
    except StagingError as error:
        return str(error)
    except (ClientError, BotoCoreError) as error:
        _delete_staged(s3, staged)
        return f"the rehearsal of its update was refused ({_error_text(error)})"
    change_set_id = response["Id"]
    # The staged copy is kept until the change set has finished, as the re-apply
    # keeps its own until the update has: CloudFormation may read it after
    # CreateChangeSet returns.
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
        _delete_staged(s3, staged)


def _delete_staged(s3: Any, staged: Optional[Tuple[str, str]]) -> None:
    if not staged:
        return
    try:
        s3.delete_object(Bucket=staged[0], Key=staged[1])
    except (ClientError, BotoCoreError):
        pass  # a staged copy of a template holds nothing secret and changes nothing


def reapply(
    cfn: Any,
    s3: Any,
    bucket: "BucketArg",
    region: str,
    extension: Extension,
    names: Optional[List[str]] = None,
    source: Optional[str] = None,
    wait_seconds: int = 3600,
    pins: Optional[Dict[str, int]] = None,
) -> ReapplyResult:
    """Update the extension's stack with the template it runs now, its host-value
    references pinned to ``pins`` (each parameter's current version, see
    :func:`pin_versions`), and every parameter at its previous value (``source`` sets
    ``HostValueSource`` instead), and wait for it. Without the pins CloudFormation
    would not resolve a ``!Sub`` reference again. The template is read again here,
    so a change made since the pre-flight is kept, never reverted.

    A name in ``names`` the host no longer publishes (it is not in ``pins``) fails
    the re-apply without submitting anything: the extension reads a value that is
    gone, and an update could only report that nothing changed."""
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
    if pins is not None:
        gone = sorted(n for n in names or [] if n not in pins)
        if gone:
            result.detail = (
                f"the host no longer publishes {', '.join(gone)}, which the extension "
                "reads; update the extension to a release that does not read it"
            )
            return result
    staged: Optional[Tuple[str, str]] = None
    try:
        body = template_body(cfn, extension.stack_id)
        if pins:
            body, pinned = pin_versions(body, pins)
            if pinned:
                result.pinned = pinned
        template, staged = _template_argument(s3, bucket, region, extension, body)
        cfn.update_stack(
            StackName=extension.stack_id,
            Parameters=_parameters_for(cfn, extension, source, template),
            Capabilities=CAPABILITIES,
            **template,
        )
    except SourceNotDeclared as error:
        result.outcome = "refused"
        result.detail = str(error)
        _delete_staged(s3, staged)
        return result
    except StagingError as error:
        result.detail = str(error)
        return result
    except ClientError as error:
        if "No updates are to be performed" in str(error):
            result.outcome = "unchanged"
            result.detail = "CloudFormation found nothing to update"
        else:
            result.detail = _error_text(error)
        _delete_staged(s3, staged)
        return result
    except BotoCoreError as error:
        result.detail = str(error)
        _delete_staged(s3, staged)
        return result
    try:
        status, reason = _wait(cfn, extension.stack_id, wait_seconds)
    finally:
        _delete_staged(s3, staged)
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


def versions(ssm: Any, host: str) -> Dict[str, int]:
    """``name -> version`` of every host value the host publishes now."""
    out: Dict[str, int] = {}
    for page in ssm.get_paginator("get_parameters_by_path").paginate(
        Path=f"{ROOT}/{host}/", Recursive=False
    ):
        for parameter in page.get("Parameters") or []:
            name = _name_of(host, str(parameter.get("Name") or ""))
            if name is not None and parameter.get("Version") is not None:
                out[name] = int(parameter["Version"])
    return out


def publishes_contract(ssm: Any, host: str) -> bool:
    """Whether the host publishes the Parameter Store contract
    (``/idp/<host>/ContractVersion``), so an extension can read its host values
    from Parameter Store. Any error other than the parameter's absence is raised."""
    try:
        ssm.get_parameter(Name=parameter_name(host, CONTRACT_VERSION_NAME))
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") == "ParameterNotFound":
            return False
        raise
    return True


def exports_extensions(extensions: List[Extension]) -> List[Extension]:
    """The CloudFormation-installed extensions that declare ``HostValueSource`` and
    run with ``exports``, which a host publishing the contract switches to ``ssm``
    (issue #2883). An extension whose template has no such parameter (``source`` is
    None, a release before 0.7.0) cannot be switched and is not one of them."""
    return [e for e in extensions if e.source == SOURCE_EXPORTS and not e.terraform]


def as_switch_result(result: "ReapplyResult", host: str) -> "ReapplyResult":
    """The result of a switch to ``ssm``, labelled as one. A switch that did not
    happen is a warning (``skipped``) rather than a failure: the extension keeps
    reading the host's exports, which still works, so a host update is not reported
    as failed because of it."""
    # "unchanged" means CloudFormation found nothing to update, so the parameter
    # did not change either.
    if result.ok and result.outcome != "unchanged":
        result.detail = f"switched to {SOURCE_PARAMETER}={SOURCE_SSM}" + (
            f"; {result.detail}" if result.detail else ""
        )
        return result
    result.detail = (
        f"not switched to {SOURCE_PARAMETER}={SOURCE_SSM} ({result.outcome}: "
        f"{result.detail}); it keeps reading the host's exports, which works until "
        "a host release changes one it imports. Switch it with `idp-cli upgrade "
        f"reapply-extensions --stack-name {host} --extension {result.feature_id} "
        f"--host-value-source {SOURCE_SSM}` once the cause is fixed"
    )
    result.outcome = "skipped"
    return result


_PINNABLE = re.compile(
    r"(\{\{resolve:ssm:/idp/\$\{MainStackName\}/)(?P<name>[A-Za-z0-9]+)(?::(?P<version>\d+))?(\}\})"
)


def pin_versions(body: str, current: Dict[str, int]) -> Tuple[str, List[str]]:
    """Pin every host-value reference in a template to its parameter's current
    version: ``{{resolve:ssm:/idp/${MainStackName}/<Name>}}`` (or an earlier pin)
    becomes ``...<Name>:<version>}}``. Returns the text and the names pinned.

    This is what makes the re-apply resolve a changed value. CloudFormation resolves
    a reference again on an update only when the text of the resource carrying it
    changes, and every extension template builds its references with ``!Sub``:
    measured, resubmitting the same template left a ``!Sub`` reference at its old
    value, under the SAM transform and without it, while the same template with the
    reference pinned to the new version updated it, and pinned to the version it
    already held changed nothing. A name the host does not publish is left as it is.
    """
    pinned: Set[str] = set()

    def pin(match: "re.Match[str]") -> str:
        name = match.group("name")
        if name not in current:
            return match.group(0)
        pinned.add(name)
        return f"{match.group(1)}{name}:{current[name]}{match.group(4)}"

    return _PINNABLE.sub(pin, body), sorted(pinned)


def pinned_versions(body: str) -> Dict[str, int]:
    """``name -> version`` of every host-value reference a template pins. A name
    pinned to different versions in two places takes the lowest, the stalest."""
    out: Dict[str, int] = {}
    for match in _PINNABLE.finditer(body or ""):
        if match.group("version") is None:
            continue
        name, version = match.group("name"), int(match.group("version"))
        out[name] = min(version, out.get(name, version))
    return out


def changed_names(before: Dict[str, str], after: Dict[str, str]) -> Set[str]:
    return {n for n in set(before) | set(after) if before.get(n) != after.get(n)}


def parameter_history(ssm: Any, name: str) -> List[Dict[str, Any]]:
    """Every version of a parameter Parameter Store still holds (the last 100)."""
    history: List[Dict[str, Any]] = []
    for page in ssm.get_paginator("get_parameter_history").paginate(Name=name):
        history.extend(page.get("Parameters") or [])
    return history


def value_at(
    ssm: Any,
    name: str,
    when: datetime,
    history: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[bool, Optional[str]]:
    """``(known, value)`` of a parameter at a moment, from its history."""
    entries = sorted(
        parameter_history(ssm, name) if history is None else history,
        key=lambda entry: entry.get("LastModifiedDate") or when,
    )
    value: Optional[str] = None
    known = False
    for entry in entries:
        modified = entry.get("LastModifiedDate")
        if modified is not None and modified <= when:
            value = str(entry.get("Value") or "")
            known = True
    return known, value


def value_of_version(
    ssm: Any,
    name: str,
    version: int,
    history: Optional[List[Dict[str, Any]]] = None,
) -> Optional[str]:
    """The value a parameter held at a version, from its history; None when the
    history no longer holds that version (SSM keeps the last 100)."""
    for entry in parameter_history(ssm, name) if history is None else history:
        if entry.get("Version") == version:
            return str(entry.get("Value") or "")
    return None


def stale_extensions(
    ssm: Any, host: str, extensions: List[Extension]
) -> List[Tuple[Extension, List[str], List[str]]]:
    """``(extension, stale names, unknown names)`` for every extension reading
    Parameter Store that holds a value other than the one the host publishes now.

    A reference the running template pins to a version (every re-apply pins them,
    :func:`pin_versions`) is stale when the value that version holds differs from
    the current value, and unknown when the history no longer holds that version; a
    newer version can hold the same value (a rolled-back update, or an edit to the
    description, adds one). For one that is not pinned, the value the parameter held
    when the stack was last updated is read from its history and compared; that is
    unknown when the history holds no version from before that moment (SSM keeps the
    last 100) or the last update rolled back, and it is wrong after an update that
    did not resolve the reference again (one that reused the stored template, or
    resubmitted it unchanged), which moves that moment without changing the value
    the stack holds. A Terraform-deployed extension is not checked: it reads its
    values again at every ``terraform apply``. Each parameter's history is read at
    most once per call."""
    current = snapshot(ssm, host)
    current_versions = versions(ssm, host)
    histories: Dict[str, List[Dict[str, Any]]] = {}

    def history_of(name: str) -> List[Dict[str, Any]]:
        if name not in histories:
            histories[name] = parameter_history(ssm, parameter_name(host, name))
        return histories[name]

    def value_of(name: str, version: int) -> Optional[str]:
        return value_of_version(
            ssm, parameter_name(host, name), version, history_of(name)
        )

    out = []
    for extension in extensions:
        if extension.source != SOURCE_SSM or not extension.host_values:
            continue
        pinned = pinned_versions(extension.template_body or "")
        stale, unknown = [], []
        for name in extension.host_values:
            if name not in current:
                stale.append(name)
                continue
            if name in pinned:
                if pinned[name] != current_versions.get(name):
                    # A new version need not hold a new value (a rolled-back
                    # update, or a change to the description, adds one).
                    held = value_of(name, pinned[name])
                    if held is None:
                        unknown.append(name)
                    elif held != current[name]:
                        stale.append(name)
                continue
            # A last update that rolled back moved the moment the history is read at
            # without changing the value the stack holds.
            if extension.last_applied is None or "ROLLBACK" in extension.status:
                unknown.append(name)
                continue
            known, value = value_at(
                ssm,
                parameter_name(host, name),
                extension.last_applied,
                history_of(name),
            )
            if not known:
                unknown.append(name)
            elif value != current[name]:
                stale.append(name)
        if stale or unknown:
            out.append((extension, stale, unknown))
    return out
