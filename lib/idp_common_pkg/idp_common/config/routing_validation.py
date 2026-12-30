# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What the ``routing`` section of a profile may hold, checked when it is saved.

The routing models accept anything that parses, so a revision a document is pinned
to always loads. :func:`validate_routing` is the other half: it runs at the write
boundary (``ConfigurationManager.handle_update_custom_configuration``) and refuses
a table that could not be evaluated as its author means it. It never runs on a
read.

:data:`ROUTING_INPUTS` is the catalogue of routing inputs as data. The runtime that
computes the inputs (``review_queues.routing_inputs``) and the web UI's rule
editor read the same catalogue. Each input names the stages it has a value at
(``stages``): a table at ``post_ocr`` has no extracted values to read.
:data:`HOOK_ROUTING_INPUTS` holds the inputs of hook stages only, which the rule
editor does not offer yet, so the generated catalogue leaves them out.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, List, NamedTuple, NoReturn, Optional, Sequence

from idp_common.config.flags import blueprint_mode_value, flag_is_true
from idp_common.config.routing_models import (
    ACTION_OVERRIDE,
    ACTION_REVIEW_QUEUE,
    ACTION_RUN_FROM,
    ACTION_TYPES,
    HIT_POLICY_FIRST,
    HOOK_POINT_OF_STAGE,
    HOOK_STAGES,
    RUN_FROM_STARTS,
    STAGE_AFTER_POLICY_RULE_VALIDATION,
    STAGE_POST_CLASSIFICATION,
    STAGE_POST_EXTRACTION,
    STAGE_POST_OCR,
    STAGE_POST_RULE_VALIDATION,
    STAGES,
    RoutingAction,
    RoutingCondition,
    RoutingRule,
    RoutingTable,
    review_queue_of,
    tables_at,
)
from idp_common.config.routing_reason import (
    KIND_CONDITION_VALUE,
    KIND_INPUT,
    Placeholder,
    ReasonSyntaxError,
    parse_reason,
)
from idp_common.run_plan.steps import (
    CLASSIFICATION,
    EXTRACTION,
    POLICY_RULE_VALIDATION,
    SUMMARIZATION,
)

logger = logging.getLogger(__name__)

MAX_TABLES = 20
MAX_RULES = 100
MAX_CONDITIONS = 8
MAX_LABEL_BYTES = 200
MAX_PATH_BYTES = 128
MAX_TEST_BYTES = 256
MAX_SECTION_BYTES = 64 * 1024
#: A reason as written, and how many placeholders it may hold.
MAX_REASON_BYTES = 500
MAX_REASON_PLACEHOLDERS = 10

#: Table and rule ids.
ID_PATTERN = r"^[a-z0-9][a-z0-9_.-]{0,63}$"
_ID_RE = re.compile(ID_PATTERN)

#: A ``hook_result`` path: the hook's ``featureId``, then the key of its result,
#: with dots for a key inside an object (``ocr-scorer.ocr_quality``).
HOOK_RESULT_PATH_PATTERN = (
    r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}(\.[A-Za-z0-9_][A-Za-z0-9_-]{0,63}){1,4}$"
)
_HOOK_RESULT_PATH_RE = re.compile(HOOK_RESULT_PATH_PATTERN)
#: A ``hook_result`` text longer than this reads as no value: a routing rule
#: compares a short value, such as a quality grade.
MAX_HOOK_RESULT_BYTES = 1024

AGGREGATES = ("any", "all", "count")

#: Input value types, as the catalogue and the checks below name them.
TYPE_STRING = "string"
TYPE_NUMBER = "number"
TYPE_BOOLEAN = "boolean"
#: The type depends on the field the path names.
TYPE_FIELD = "field"
#: Text, a number or true/false: what the hook returned.
TYPE_SCALAR = "scalar"

#: What an input's ``path`` names.
PATH_NONE = ""
PATH_FIELD = "field"
PATH_POLICY_RULE = "policy_rule"
PATH_POLICY_TYPE = "policy_type"
PATH_CLASS = "class"
PATH_HOOK_RESULT = "hook_result"

#: The stages an input has a value at, in pipeline order. The stage names of
#: ``routing_models.STAGES``, written out because the catalogue generator reads
#: this module's literals (a test holds the two equal).
ALL_STAGES = (
    "post_ocr",
    "post_classification",
    "post_extraction",
    "post_rule_validation",
    "after_policy_rule_validation",
)
#: Once the document has sections and classes.
FROM_CLASSIFICATION = (
    "post_classification",
    "post_extraction",
    "post_rule_validation",
    "after_policy_rule_validation",
)
#: Once the sections are extracted and assessed.
FROM_EXTRACTION = (
    "post_extraction",
    "post_rule_validation",
    "after_policy_rule_validation",
)
#: Once policy rule validation has run.
FROM_RULE_VALIDATION = ("post_rule_validation", "after_policy_rule_validation")
#: The Review Routing step only.
REVIEW_ROUTING_STEP_ONLY = ("after_policy_rule_validation",)
#: Hook stages only.
HOOK_STAGES_ONLY = (
    "post_ocr",
    "post_classification",
    "post_extraction",
    "post_rule_validation",
)

#: The values the rule editor offers for an input that has a fixed set of them.
#: The verdicts are those of ``rule_validation.orchestrator.VERDICTS``, restated
#: here because importing ``rule_validation`` loads the solver.
VERDICT_CHOICES = ("pass", "fail", "not_found", "unknown")
MODE_CHOICES = ("pipeline", "bda")

#: The review results a routing rule can test (``review_result``): the two that
#: reach table evaluation, on the run after a completed review. A rejected or
#: skipped review returns before the table is read. Kept equal to those two
#: ``review_queues.statuses.ReviewResult`` values by a test (this module stays
#: free of review_queues imports).
REVIEW_RESULT_CHOICES = ("accepted", "rerouted")

#: Unary-test literal kinds (``decision_tables.sfeel``) each value type accepts.
_LITERALS_FOR_TYPE = {
    TYPE_STRING: frozenset({"string"}),
    TYPE_NUMBER: frozenset({"number"}),
    TYPE_BOOLEAN: frozenset({"boolean"}),
}
#: JSON Schema ``type`` to the literal kinds a test on such a field may use. A
#: string field may hold a date, so a date literal fits it.
_LITERALS_FOR_SCHEMA_TYPE = {
    "string": frozenset({"string", "date"}),
    "number": frozenset({"number"}),
    "integer": frozenset({"number"}),
    "boolean": frozenset({"boolean"}),
}


@dataclass(frozen=True)
class RoutingInput:
    """One routing input: what a condition can test."""

    name: str
    label: str
    #: ``string``, ``number``, ``boolean`` or ``field`` (the field's own type).
    type: str
    #: The condition must carry a ``path``.
    needs_path: bool
    #: The value is a list, so ``aggregate`` applies.
    is_list: bool
    #: What the path names: a field, a policy rule id, a policy type or a class.
    path_kind: str = PATH_NONE
    #: The path may be left empty (``failed_policy_rule_count`` over all policies).
    path_optional: bool = False
    #: The values a guided control offers; empty when the value is free.
    choices: tuple[str, ...] = ()
    #: The stages a table can read the input at.
    stages: tuple[str, ...] = ALL_STAGES


#: Every routing input, in the order the rule editor offers them.
ROUTING_INPUTS: tuple[RoutingInput, ...] = (
    RoutingInput(
        "document_class",
        "Document class",
        TYPE_STRING,
        False,
        False,
        stages=FROM_CLASSIFICATION,
    ),
    RoutingInput(
        "section_classes",
        "Section classes",
        TYPE_STRING,
        False,
        True,
        stages=FROM_CLASSIFICATION,
    ),
    RoutingInput(
        "class_present",
        "Class is present",
        TYPE_BOOLEAN,
        True,
        False,
        PATH_CLASS,
        stages=FROM_CLASSIFICATION,
    ),
    RoutingInput("page_count", "Page count", TYPE_NUMBER, False, False),
    RoutingInput(
        "section_count",
        "Section count",
        TYPE_NUMBER,
        False,
        False,
        stages=FROM_CLASSIFICATION,
    ),
    RoutingInput(
        "confidence_alert_count",
        "Confidence alert count",
        TYPE_NUMBER,
        False,
        False,
        stages=FROM_EXTRACTION,
    ),
    RoutingInput(
        "missing_required_field_count",
        "Missing required field count",
        TYPE_NUMBER,
        False,
        False,
        stages=FROM_EXTRACTION,
    ),
    RoutingInput(
        "extraction_failed_count",
        "Failed extraction count",
        TYPE_NUMBER,
        False,
        False,
        stages=FROM_EXTRACTION,
    ),
    RoutingInput(
        "route_missing_required_fields",
        "Route missing required fields (setting)",
        TYPE_BOOLEAN,
        False,
        False,
    ),
    RoutingInput(
        "field_value",
        "Field value",
        TYPE_FIELD,
        True,
        True,
        PATH_FIELD,
        stages=FROM_EXTRACTION,
    ),
    RoutingInput(
        "policy_rule_verdict",
        "Policy rule verdict",
        TYPE_STRING,
        True,
        False,
        PATH_POLICY_RULE,
        choices=VERDICT_CHOICES,
        stages=FROM_RULE_VALIDATION,
    ),
    RoutingInput(
        "failed_policy_rule_count",
        "Failed policy rule count",
        TYPE_NUMBER,
        False,
        False,
        PATH_POLICY_TYPE,
        True,
        stages=FROM_RULE_VALIDATION,
    ),
    # A section is reviewed once its extracted result is confirmed, so the
    # stages before extraction always read false.
    RoutingInput(
        "reviewed",
        "Reviewed",
        TYPE_BOOLEAN,
        False,
        False,
        stages=FROM_EXTRACTION,
    ),
    RoutingInput(
        "review_result",
        "Review result",
        TYPE_STRING,
        False,
        False,
        choices=REVIEW_RESULT_CHOICES,
        stages=REVIEW_ROUTING_STEP_ONLY,
    ),
    RoutingInput(
        "review_reason",
        "Review reason",
        TYPE_STRING,
        False,
        False,
        stages=REVIEW_ROUTING_STEP_ONLY,
    ),
    RoutingInput(
        "processing_mode",
        "Processing mode",
        TYPE_STRING,
        False,
        False,
        choices=MODE_CHOICES,
    ),
)

#: Inputs of the hook stages only. The rule editor does not offer them yet, so
#: the catalogue it reads leaves them out.
HOOK_ROUTING_INPUTS: tuple[RoutingInput, ...] = (
    RoutingInput(
        "hook_result",
        "Hook result",
        TYPE_SCALAR,
        True,
        False,
        PATH_HOOK_RESULT,
        stages=HOOK_STAGES_ONLY,
    ),
)

_INPUTS_BY_NAME = {
    routing_input.name: routing_input
    for routing_input in ROUTING_INPUTS + HOOK_ROUTING_INPUTS
}


def routing_input(name: str) -> Optional[RoutingInput]:
    """The catalogue entry for ``name``, or ``None`` when there is none."""
    return _INPUTS_BY_NAME.get(name)


def policy_input(name: str) -> bool:
    """True when the input reads a result of policy rule validation."""
    entry = routing_input(name)
    return entry is not None and entry.path_kind in (
        PATH_POLICY_RULE,
        PATH_POLICY_TYPE,
    )


class QueueInfo(NamedTuple):
    """What validation needs to know about a production review queue."""

    id: str
    name: str
    enabled: bool


#: Returns the production queue with that id, or ``None`` when there is none
#: (the queue does not exist, or it is a Test Studio queue).
QueueLookup = Callable[[str], Optional[QueueInfo]]


class ProfileInfo(NamedTuple):
    """What validation needs to know about the profile a run_from action names."""

    name: str
    #: The mode the profile's documents run in, decided as a run decides it
    #: (``run_plan.mode.runs_in_blueprint_mode``): True for Blueprint mode, False
    #: for Pipeline mode, ``None`` when it could not be read. A profile that
    #: selects Blueprint mode with no blueprint project linked runs in Pipeline
    #: mode.
    blueprint_mode: Optional[bool]
    #: The profile runs an enabled preprocessing hook, which a later start skips.
    has_preprocessing_hook: bool
    #: A blueprint project is linked to the profile. With ``use_aws_blueprints``
    #: in the configuration being saved, it decides that profile's own mode.
    project_linked: bool = False
    #: The profile's configuration, which overrides are checked against.
    config: Any = None


#: Returns the profile with that name, or ``None`` when the saving caller cannot
#: use it (it does not exist, or it is outside the caller's configuration scope).
ProfileLookup = Callable[[str], Optional[ProfileInfo]]

#: Returns the model ids the stack offers for an override's model setting, or
#: ``None`` when it cannot say (``run_overrides.ModelChoices``).
ModelChoices = Callable[[str], Optional[Sequence[str]]]

#: A profile name, as the configuration API accepts one.
PROFILE_NAME_PATTERN = r"^[A-Za-z0-9._-]{1,50}$"
_PROFILE_NAME_RE = re.compile(PROFILE_NAME_PATTERN)


def _refuse(
    table_id: str,
    problem: str,
    *,
    rule: str = "",
    where: str = "",
    column: Optional[int] = None,
) -> NoReturn:
    """Raise, naming the table and, when given, the rule and what in it.

    ``column`` (1-based, in a condition's test) is set on the exception as
    ``exc.column``; it is ``None`` when the problem has no position.
    """
    from idp_common.config.configuration_manager import ConfigurationValidationError

    parts = [f"Routing table '{table_id}'"]
    if rule:
        parts.append(f"rule '{rule}'")
    if where:
        parts.append(where)
    error = ConfigurationValidationError(f"{', '.join(parts)}: {problem}")
    error.column = column  # type: ignore[attr-defined]
    raise error


def _input_part(condition: RoutingCondition) -> str:
    path = f" {condition.path}" if condition.path else ""
    return f"input '{condition.input}{path}'"


def _size(value: str) -> int:
    return len(value.encode("utf-8"))


def split_field_path(path: str) -> tuple[str, str]:
    """``"Invoice:Total"`` as ``("Invoice", "Total")``; no class gives ``""``."""
    if ":" in path:
        class_name, _, field_path = path.partition(":")
        return class_name.strip(), field_path.strip()
    return "", path.strip()


def class_names(classes: Any) -> List[str]:
    """The document class names of a configuration's ``classes`` list."""
    from idp_common.config.schema_constants import X_AWS_IDP_DOCUMENT_TYPE

    names = []
    for schema in classes or []:
        declared = (
            schema.get(X_AWS_IDP_DOCUMENT_TYPE) if isinstance(schema, dict) else None
        )
        if isinstance(declared, str) and declared:
            names.append(declared)
    return names


def _class_problem(config: Any, name: str) -> str:
    """Why ``name`` is not a class of the configuration; empty when it is one.

    Matched without regard to case, as a section's class is at run time.
    """
    names = class_names(getattr(config, "classes", None))
    if name.strip().lower() in {known.lower() for known in names}:
        return ""
    known = ", ".join(sorted(names)) or "none"
    return f"'{name}' is not a class of this profile (classes: {known})"


def _field_schema(class_schema: Any, field_path: str) -> tuple[Optional[dict], str]:
    """The schema of the field at ``field_path``, or ``(None, problem)``.

    Walks ``properties`` and ``items``, resolving ``$ref``. A segment that names
    a list must carry an index to go further (``Lines[0].Amount``): a path with
    no index stops at the list and reads nothing below it at run time.
    """
    from idp_common.config.schema_constants import SCHEMA_ITEMS, SCHEMA_PROPERTIES
    from idp_common.config.schema_utils import deref_schema
    from idp_common.field_paths import FieldPathError, parse_path
    from idp_common.schema.multi_instance import effective_class_schema

    try:
        components = parse_path(field_path)
    except FieldPathError as error:
        return None, str(error)
    root = effective_class_schema(class_schema)
    node = deref_schema(root, root)
    walked: List[str] = []
    for position, component in enumerate(components):
        properties = node.get(SCHEMA_PROPERTIES)
        child = properties.get(component.key) if isinstance(properties, dict) else None
        if not isinstance(child, dict):
            at = ".".join(walked) or "the class"
            return None, f"'{component.key}' is not a field of {at}"
        node = deref_schema(child, root)
        walked.append(component.text)
        for _ in component.indices:
            items = node.get(SCHEMA_ITEMS)
            if not isinstance(items, dict):
                return None, f"'{component.key}' is not a list, so it has no row index"
            node = deref_schema(items, root)
        is_last = position == len(components) - 1
        if (
            not is_last
            and not component.indices
            and isinstance(node.get(SCHEMA_ITEMS), dict)
        ):
            return None, (
                f"'{component.key}' is a list; name a row to read a field in it, "
                f"for example {component.key}[0].{components[position + 1].key}"
            )
    return node, ""


def _field_literals(config: Any, path: str) -> tuple[Optional[frozenset], str]:
    """The literal kinds a test on the field may use, or ``(None, problem)``.

    An empty set means the field's schema states no scalar type, so any literal
    is accepted.
    """
    from idp_common.config.schema_constants import SCHEMA_TYPE
    from idp_common.config.schema_utils import find_class_schema

    classes = getattr(config, "classes", None) or []
    class_name, field_path = split_field_path(path)
    if not field_path:
        return None, "the path names no field; write Class:field or field"
    if class_name:
        class_schema = find_class_schema(class_name, classes)
        if class_schema is None:
            known = ", ".join(sorted(class_names(classes))) or "none"
            return (
                None,
                f"'{class_name}' is not a class of this profile (classes: {known})",
            )
        candidates = [class_schema]
    else:
        candidates = [schema for schema in classes if isinstance(schema, dict)]
        if not candidates:
            return None, "this profile has no classes, so the field cannot be checked"
    found: List[dict] = []
    problem = ""
    for class_schema in candidates:
        node, why = _field_schema(class_schema, field_path)
        if node is not None:
            found.append(node)
        elif not problem:
            problem = why
    if not found:
        if class_name:
            return None, problem
        return None, f"no class of this profile has the field '{field_path}'"
    kinds = set()
    for node in found:
        schema_type = node.get(SCHEMA_TYPE)
        if isinstance(schema_type, str):
            kinds.add(_LITERALS_FOR_SCHEMA_TYPE.get(schema_type, frozenset()))
    # One type across every class that has the field; otherwise accept any.
    return (next(iter(kinds)) if len(kinds) == 1 else frozenset()), ""


def _policy_type_of(policy_class: Any) -> Optional[str]:
    """A policy class's type, tolerating the legacy discriminator.

    The two-key lookup of ``rule_validation.service._policy_type_of``, restated
    here because importing ``rule_validation`` loads the solver.
    """
    from idp_common.config.schema_constants import (
        X_AWS_IDP_POLICY_TYPE,
        X_AWS_IDP_RULE_TYPE,
    )

    if not isinstance(policy_class, dict):
        return None
    return policy_class.get(X_AWS_IDP_POLICY_TYPE) or policy_class.get(
        X_AWS_IDP_RULE_TYPE
    )


def policy_rule_ids(config: Any) -> List[str]:
    """Every policy rule id of a configuration: ``<policy type>.<rule key>``."""
    ids = []
    for policy_class in getattr(config, "policy_classes", None) or []:
        policy_type = _policy_type_of(policy_class)
        rule_properties = (
            policy_class.get("rule_properties")
            if isinstance(policy_class, dict)
            else None
        )
        if policy_type and isinstance(rule_properties, dict):
            ids.extend(f"{policy_type}.{key}" for key in rule_properties)
    return ids


def policy_types(config: Any) -> List[str]:
    """Every policy type of a configuration."""
    return [
        policy_type
        for policy_type in (
            _policy_type_of(policy_class)
            for policy_class in getattr(config, "policy_classes", None) or []
        )
        if policy_type
    ]


#: What a save says about an outcome written as one ``outcome``: the form to write.
_ACTIONS_FORM = (
    "the outcome is a list of actions: write actions: [{type: review_queue, "
    "queue: <id>}], or actions: [] for no review"
)


def refuse_single_outcome_shape(raw: Any) -> None:
    """Refuse a ``routing`` section that writes an outcome as one ``outcome``.

    ``raw`` is the section as the write carries it, before the models read it. A
    routing rule that holds ``outcome``, and a ``default_outcome`` that holds
    ``kind`` or ``queue``, name a single outcome where the models hold a list of
    ``actions``. No release reads or writes that shape: it reaches a save only
    in a section written by hand, or in one a development build saved. The
    models drop those keys, so the routing rule would be saved as "not reviewed"
    without a word; the write is refused instead. Anything that is not that shape
    is left to :func:`validate_routing`.

    Raises:
        ConfigurationValidationError: naming the table and the routing rule.
    """
    tables = raw.get("tables") if isinstance(raw, dict) else None
    if not isinstance(tables, list):
        return
    for index, table in enumerate(tables, start=1):
        if not isinstance(table, dict):
            continue
        table_id = table.get("id")
        named = table_id if isinstance(table_id, str) and table_id else f"#{index}"
        rules = table.get("rules")
        for position, rule in enumerate(
            rules if isinstance(rules, list) else [], start=1
        ):
            if isinstance(rule, dict) and "outcome" in rule:
                rule_id = rule.get("id")
                _refuse(
                    named,
                    _ACTIONS_FORM,
                    rule=rule_id
                    if isinstance(rule_id, str) and rule_id
                    else f"#{position}",
                )
        default = table.get("default_outcome")
        if isinstance(default, dict) and ("kind" in default or "queue" in default):
            _refuse(named, _ACTIONS_FORM, where="default outcome")


def _check_actions(
    config: Any,
    table: RoutingTable,
    actions: Sequence[RoutingAction],
    *,
    rule: str,
    queue_lookup: Optional[QueueLookup],
    profile: Optional[str] = None,
    profile_lookup: Optional[ProfileLookup] = None,
    model_choices: Optional[ModelChoices] = None,
) -> None:
    """Refuse actions a run could not carry out. ``rule`` is empty for the
    default outcome.

    At a hook stage an outcome runs the document again, overrides settings of the
    steps still to run, or does nothing: the document is not held in a review
    queue in the middle of the pipeline. At the Review Routing step it holds the
    document, runs it again or does nothing: the step after it is summarization,
    which a table at ``post_rule_validation`` can override.
    """
    scope = "" if rule else "default outcome"
    for number, action in enumerate(actions, start=1):
        where = ", ".join(part for part in (scope, f"action {number}") if part)
        if action.type not in ACTION_TYPES:
            _refuse(
                table.id,
                f"the action type '{action.type}' is not supported; the action "
                f"types are {', '.join(repr(kind) for kind in ACTION_TYPES)}",
                rule=rule,
                where=where,
            )
        if action.type == ACTION_REVIEW_QUEUE and table.stage in HOOK_STAGES:
            _refuse(
                table.id,
                f"a {ACTION_REVIEW_QUEUE} action holds the document for review, "
                f"which only a table at the Review Routing step "
                f"({STAGE_AFTER_POLICY_RULE_VALIDATION}) does; at {table.stage} "
                f"use {ACTION_RUN_FROM}, {ACTION_OVERRIDE}, or no action",
                rule=rule,
                where=where,
            )
        if action.type == ACTION_OVERRIDE and table.stage not in HOOK_STAGES:
            _refuse(
                table.id,
                f"an {ACTION_OVERRIDE} action changes settings of the steps still "
                f"to run, which a table at a hook stage does; to override "
                f"summarization, put the table at {STAGE_POST_RULE_VALIDATION}, "
                f"which runs just before the Review Routing step",
                rule=rule,
                where=where,
            )
    if len(actions) > 1:
        _refuse(
            table.id,
            f"an outcome holds one action; this outcome has {len(actions)}",
            rule=rule,
            where=scope,
        )
    if not actions:
        return
    if actions[0].type == ACTION_OVERRIDE:
        _check_override(
            table, actions[0], rule=rule, scope=scope, model_choices=model_choices
        )
        return
    if actions[0].type == ACTION_RUN_FROM:
        _check_run_from(
            config,
            table,
            actions[0],
            rule=rule,
            scope=scope,
            profile=profile,
            profile_lookup=profile_lookup,
            model_choices=model_choices,
        )
        return
    if actions[0].start_at or actions[0].profile or actions[0].overrides:
        _refuse(
            table.id,
            f"start_at, profile and overrides belong to a {ACTION_RUN_FROM} "
            f"or {ACTION_OVERRIDE} action; a {ACTION_REVIEW_QUEUE} action takes a "
            f"queue only",
            rule=rule,
            where=scope,
        )
    from idp_common.review_queues.queue_defs import QUEUE_ID_PATTERN

    queue = actions[0].queue
    if not queue:
        _refuse(
            table.id,
            f"the {ACTION_REVIEW_QUEUE} action names no queue",
            rule=rule,
            where=scope,
        )
    if not re.match(QUEUE_ID_PATTERN, queue):
        _refuse(
            table.id,
            f"'{queue}' is not a review queue id",
            rule=rule,
            where=scope,
        )
    if queue_lookup is not None and queue_lookup(queue) is None:
        _refuse(
            table.id,
            f"the review queue '{queue}' does not exist, or it is not a "
            f"production queue",
            rule=rule,
            where=scope,
        )


def _mode_name(blueprint_mode: bool) -> str:
    return "Blueprint" if blueprint_mode else "Pipeline"


def _check_run_from(
    config: Any,
    table: RoutingTable,
    action: RoutingAction,
    *,
    rule: str,
    scope: str,
    profile: Optional[str],
    profile_lookup: Optional[ProfileLookup],
    model_choices: Optional[ModelChoices] = None,
) -> None:
    """Refuse a run_from action a run could not carry out.

    Checked: no queue; a profile, overrides or both; a profile named in the form
    the configuration API accepts, that is not the profile being saved; a start
    step a run can start again at, in this profile's processing mode; overrides
    as ``run_overrides.override_problem`` checks them, with ``model_choices``; and,
    with ``profile_lookup``, that the saving caller can use the profile, that it
    has this profile's processing mode and that it runs no preprocessing hook,
    which a later start would skip, and that the overrides do not make a hook-only
    profile call a model without its hook. Overrides that apply to this same
    profile are held to that by ``hook_only.hook_only_violations``.

    Both modes are decided as a run decides them
    (``run_plan.mode.runs_in_blueprint_mode``): a profile that selects Blueprint
    mode runs in it only with a blueprint project linked. Without
    ``profile_lookup`` this profile's mode is its ``use_aws_blueprints`` flag.
    """
    from idp_common.run_plan.steps import (
        BDA,
        PIPELINE,
        POLICY_RULE_VALIDATION,
        RunPlanError,
        resolve_start,
    )

    def refuse(problem: str) -> NoReturn:
        _refuse(table.id, problem, rule=rule, where=scope)

    if action.queue:
        refuse(f"a {ACTION_RUN_FROM} action takes no queue")
    if not action.profile and not action.overrides:
        refuse(
            f"the {ACTION_RUN_FROM} action names neither a profile nor overrides; "
            f"name a profile, overrides or both"
        )
    if action.profile and not _PROFILE_NAME_RE.match(action.profile):
        refuse(f"'{action.profile}' is not a configuration profile name")
    if profile and action.profile == profile:
        refuse(
            f"the {ACTION_RUN_FROM} action names the profile it is saved in; "
            f"name another profile, or leave the profile out to run under this one"
        )
    if action.start_at not in RUN_FROM_STARTS:
        refuse(
            f"'{action.start_at}' is not a step a document can run again from; "
            f"use one of {', '.join(RUN_FROM_STARTS)}"
        )
    starts = run_from_starts(table.stage)
    if action.start_at not in starts:
        # The document has no output yet for the steps between: at post_ocr it
        # has no classes, so it cannot start at extraction.
        refuse(
            f"'{action.start_at}' needs the output of a step that has not run at "
            f"{table.stage}; a table there can run the document again from "
            f"{', '.join(starts)}"
        )
    blueprint_mode = flag_is_true(blueprint_mode_value(config))
    if blueprint_mode and profile_lookup is not None and profile:
        # This configuration selects Blueprint mode; its documents run in it
        # only with a project linked to the profile, as at run time.
        own = profile_lookup(profile)
        blueprint_mode = own is not None and own.project_linked
    try:
        resolved = resolve_start(action.start_at, BDA if blueprint_mode else PIPELINE)
    except RunPlanError:
        resolved = ""
    if resolved != action.start_at:
        # In Blueprint mode one call does OCR, classification and extraction, so
        # those starts mean the beginning, and there is no assessment step.
        refuse(
            f"this profile processes in Blueprint mode, which has no "
            f"'{action.start_at}' step to start again at; use "
            f"{POLICY_RULE_VALIDATION}"
        )
    if action.overrides:
        from idp_common.config.run_overrides import override_problem

        problem = override_problem(
            action.overrides, action.start_at, model_choices=model_choices
        )
        if problem:
            refuse(problem)
    if profile_lookup is None or not action.profile:
        return
    target = profile_lookup(action.profile)
    if target is None:
        refuse(f"the profile '{action.profile}' does not exist, or you cannot use it")
    if target.blueprint_mode is not None and target.blueprint_mode != blueprint_mode:
        refuse(
            f"the profile '{action.profile}' processes in "
            f"{_mode_name(target.blueprint_mode)} mode and this profile in "
            f"{_mode_name(blueprint_mode)} mode; a document runs again under a "
            f"profile of the same mode"
        )
    if target.has_preprocessing_hook:
        refuse(
            f"the profile '{action.profile}' has a preprocessing hook, which a "
            f"run starting at {action.start_at} would skip"
        )
    if action.overrides:
        from idp_common.config.run_overrides import hook_only_problem

        problem = hook_only_problem(target.config, action.overrides)
        if problem:
            refuse(problem)


def _check_override(
    table: RoutingTable,
    action: RoutingAction,
    *,
    rule: str,
    scope: str,
    model_choices: Optional[ModelChoices] = None,
) -> None:
    """Refuse an override action a run could not carry out.

    Checked: no queue, start step or profile; at least one setting; and the
    settings as ``run_overrides.override_problem`` checks them, from the first
    step still to run after the table's stage (:func:`override_start`), with
    ``model_choices``.
    """
    from idp_common.config.run_overrides import override_problem

    def refuse(problem: str) -> NoReturn:
        _refuse(table.id, problem, rule=rule, where=scope)

    if action.queue or action.start_at or action.profile:
        refuse(
            f"an {ACTION_OVERRIDE} action takes overrides only; a queue belongs to "
            f"a {ACTION_REVIEW_QUEUE} action, and start_at and profile to a "
            f"{ACTION_RUN_FROM} action"
        )
    if not action.overrides:
        refuse(f"the {ACTION_OVERRIDE} action names no setting to change")
    problem = override_problem(
        action.overrides,
        override_start(table.stage),
        model_choices=model_choices,
        stage=table.stage,
    )
    if problem:
        refuse(problem)


#: The first step still to run after each hook stage. Extraction and assessment
#: are done by ``post_extraction``, and policy rule validation has no setting an
#: override changes, so from there on only summarization is left.
_OVERRIDE_STARTS = {
    STAGE_POST_OCR: CLASSIFICATION,
    STAGE_POST_CLASSIFICATION: EXTRACTION,
    STAGE_POST_EXTRACTION: POLICY_RULE_VALIDATION,
    STAGE_POST_RULE_VALIDATION: SUMMARIZATION,
}


def override_start(stage: str) -> str:
    """The first step still to run after a hook stage: an override action there
    changes settings of that step and later ones.

    ``""`` for a stage that is not a hook stage, where an override is refused.
    """
    return _OVERRIDE_STARTS.get(stage, "")


def run_from_starts(stage: str) -> tuple[str, ...]:
    """The steps a ``run_from`` action at ``stage`` can start the document at.

    The steps whose inputs the document has by then: after OCR it has no
    classes, so only classification; after classification, classification or
    extraction; from the end of the section map on, any of them.
    """
    if stage == STAGE_POST_OCR:
        return RUN_FROM_STARTS[:1]
    if stage == STAGE_POST_CLASSIFICATION:
        return RUN_FROM_STARTS[:2]
    return RUN_FROM_STARTS


def inputs_at(stage: str) -> List[RoutingInput]:
    """The routing inputs a table at ``stage`` can read, in catalogue order."""
    return [
        entry for entry in ROUTING_INPUTS + HOOK_ROUTING_INPUTS if stage in entry.stages
    ]


def _known_inputs(stage: str = STAGE_AFTER_POLICY_RULE_VALIDATION) -> str:
    return ", ".join(entry.name for entry in inputs_at(stage))


def _stage_problem(entry: RoutingInput, stage: str) -> str:
    """Why a table at ``stage`` cannot read ``entry``; empty when it can."""
    if stage in entry.stages:
        return ""
    return (
        f"'{entry.name}' has no value at {stage}, so a table there cannot read "
        f"it (inputs at {stage}: {_known_inputs(stage)})"
    )


def _hook_result_problem(path: str) -> str:
    """Why ``path`` does not name a hook's result value; empty when it does."""
    if _HOOK_RESULT_PATH_RE.match(path):
        return ""
    return (
        "the path names a hook and a key of its result: <featureId>.<key>, such "
        "as ocr-scorer.ocr_quality"
    )


def _input_placeholder_problem(
    config: Any,
    placeholder: Placeholder,
    stage: str = STAGE_AFTER_POLICY_RULE_VALIDATION,
) -> str:
    """Why an input placeholder cannot be filled; empty when it can."""
    entry = routing_input(placeholder.input)
    if entry is None:
        return (
            f"'{placeholder.input}' is not a routing input (inputs: "
            f"{_known_inputs(stage)})"
        )
    unavailable = _stage_problem(entry, stage)
    if unavailable:
        return unavailable
    path = placeholder.path
    if entry.needs_path and not path:
        return "this input needs a path, for example {field_value:Invoice:Total}"
    if path and entry.path_kind == PATH_NONE:
        return "this input takes no path"
    if entry.path_kind == PATH_FIELD:
        literals, problem = _field_literals(config, path)
        return problem if literals is None else ""
    if entry.path_kind == PATH_POLICY_RULE:
        if path not in policy_rule_ids(config):
            return (
                "this policy rule id is not in the Policy Schema; an id is "
                "<policy type>.<rule key>"
            )
    elif entry.path_kind == PATH_POLICY_TYPE and path:
        if path not in policy_types(config):
            return "this policy type is not in the Policy Schema"
    elif entry.path_kind == PATH_CLASS:
        return _class_problem(config, path)
    elif entry.path_kind == PATH_HOOK_RESULT:
        return _hook_result_problem(path)
    return ""


def _check_reason(
    config: Any,
    table: RoutingTable,
    reason: str,
    *,
    rule: Optional[RoutingRule],
) -> None:
    """Refuse a reason that could not be shown as its author means it.

    ``rule`` is the routing rule the reason belongs to, or ``None`` for the
    default outcome's.
    """
    if not reason:
        return
    rule_id = rule.id if rule is not None else ""
    scope = "" if rule is not None else "default outcome"
    actions = rule.actions if rule is not None else table.default_outcome.actions

    def refuse(problem: str, where: str = scope) -> NoReturn:
        _refuse(table.id, problem, rule=rule_id, where=where)

    if _size(reason) > MAX_REASON_BYTES:
        refuse(f"the reason is longer than {MAX_REASON_BYTES} bytes")
    if not review_queue_of(actions):
        refuse(
            "a reason is shown to a reviewer, and this outcome sends the document "
            "to no review queue; remove the reason or choose a queue"
        )
    try:
        placeholders = parse_reason(reason)
    except ReasonSyntaxError as error:
        refuse(str(error), f"{scope} reason".strip())
    if len(placeholders) > MAX_REASON_PLACEHOLDERS:
        refuse(
            f"the reason has {len(placeholders)} placeholders; the limit is "
            f"{MAX_REASON_PLACEHOLDERS}"
        )
    for placeholder in placeholders:
        problem = ""
        if placeholder.kind == KIND_INPUT:
            problem = _input_placeholder_problem(config, placeholder, table.stage)
        elif placeholder.kind == KIND_CONDITION_VALUE:
            if rule is None:
                problem = (
                    "a condition value is not available in the default outcome's reason"
                )
            elif placeholder.index > len(rule.conditions):
                problem = (
                    f"the placeholder names condition {placeholder.index}, and "
                    f"the routing rule has {len(rule.conditions)} conditions"
                )
        # The confidence threshold is the third kind, and is always available.
        if problem:
            refuse(
                problem,
                f"{scope} reason placeholder '{placeholder.text}'".strip(),
            )


def _check_condition_size(
    table_id: str, rule_id: str, condition: RoutingCondition
) -> None:
    if _size(condition.path) > MAX_PATH_BYTES:
        _refuse(
            table_id,
            f"the path is longer than {MAX_PATH_BYTES} bytes",
            rule=rule_id,
            where=f"input '{condition.input}'",
        )
    if _size(condition.test) > MAX_TEST_BYTES:
        _refuse(
            table_id,
            f"the test is longer than {MAX_TEST_BYTES} bytes",
            rule=rule_id,
            where=_input_part(condition),
        )


def check_routing_condition(
    config: Any,
    condition: RoutingCondition,
    *,
    table_id: str,
    rule_id: str,
    stage: str = STAGE_AFTER_POLICY_RULE_VALIDATION,
) -> None:
    """Refuse one condition as :func:`validate_routing` refuses it on Save.

    Runs the path and test size checks, then the input, stage, path, aggregate,
    test and literal-kind checks, with the same messages. ``stage`` is the stage
    of the condition's table. Reads only ``config.classes`` and
    ``config.policy_classes``, so a caller may pass the editor's unsaved ones on
    any object that has them.

    Raises:
        ConfigurationValidationError: naming the table, the rule and the input;
            ``exc.column`` is the 1-based position in the test where parsing
            stopped, or ``None``.
    """
    _check_condition_size(table_id, rule_id, condition)
    _check_condition(config, table_id, rule_id, condition, stage)


def _check_condition(
    config: Any,
    table_id: str,
    rule_id: str,
    condition: RoutingCondition,
    stage: str = STAGE_AFTER_POLICY_RULE_VALIDATION,
) -> None:
    from idp_common.decision_tables.models import UnaryTestSyntaxError
    from idp_common.decision_tables.sfeel import parse

    def refuse(problem: str, column: Optional[int] = None) -> NoReturn:
        _refuse(
            table_id,
            problem,
            rule=rule_id,
            where=_input_part(condition),
            column=column,
        )

    entry = routing_input(condition.input)
    if entry is None:
        refuse(
            f"'{condition.input}' is not a routing input (inputs: "
            f"{_known_inputs(stage)})"
        )
    unavailable = _stage_problem(entry, stage)
    if unavailable:
        refuse(unavailable)
    if entry.needs_path and not condition.path:
        refuse("this input needs a path")
    if condition.path and entry.path_kind == PATH_NONE:
        refuse("this input takes no path")

    if condition.aggregate not in AGGREGATES:
        refuse(
            f"the aggregate '{condition.aggregate}' is not supported; use one of "
            f"{', '.join(AGGREGATES)}"
        )
    if not entry.is_list and condition.aggregate != "any":
        refuse(
            f"the aggregate '{condition.aggregate}' applies to an input that is a "
            f"list; this input is a single value"
        )

    try:
        tests = parse(condition.test)
    except UnaryTestSyntaxError as error:
        refuse(f"the test is not valid: {error}", column=error.column)

    allowed: frozenset = frozenset()
    if entry.path_kind == PATH_FIELD:
        field_literals, problem = _field_literals(config, condition.path)
        if field_literals is None:
            refuse(problem)
        allowed = field_literals
    elif entry.path_kind == PATH_POLICY_RULE:
        if condition.path not in policy_rule_ids(config):
            refuse(
                "this policy rule id is not in the Policy Schema; an id is "
                "<policy type>.<rule key>"
            )
    elif entry.path_kind == PATH_POLICY_TYPE and condition.path:
        if condition.path not in policy_types(config):
            refuse("this policy type is not in the Policy Schema")
    elif entry.path_kind == PATH_CLASS:
        problem = _class_problem(config, condition.path)
        if problem:
            refuse(problem)
    elif entry.path_kind == PATH_HOOK_RESULT:
        problem = _hook_result_problem(condition.path)
        if problem:
            refuse(problem)
    if entry.type in _LITERALS_FOR_TYPE:
        allowed = _LITERALS_FOR_TYPE[entry.type]
    if condition.aggregate == "count":
        allowed = _LITERALS_FOR_TYPE[TYPE_NUMBER]

    unfit = sorted(tests.literal_kinds() - allowed) if allowed else []
    if unfit:
        refuse(
            f"the test compares with a {' and a '.join(unfit)}, but the value is "
            f"a {' or a '.join(sorted(allowed))}"
        )


def validate_routing(
    config: Any,
    *,
    queue_lookup: Optional[QueueLookup] = None,
    profile: Optional[str] = None,
    profile_lookup: Optional[ProfileLookup] = None,
    model_choices: Optional[ModelChoices] = None,
    engines: Optional[Sequence[str]] = None,
) -> None:
    """Refuse a configuration whose ``routing`` section could not be evaluated.

    Checks, in order: the limits (tables, ids, labels, rules, conditions, the
    section's size); each table's stage, that the profile's processing mode
    reaches it, its hit policy and engine; that at most one enabled table is at
    the Review Routing step; each outcome's actions and reason; each
    condition's input, that its table's stage has it, its path, aggregate and
    test; that a ``field_value`` path exists in the class schema, a policy rule
    id in the Policy Schema and a ``class_present`` class among the classes; and,
    when ``queue_lookup`` is given, that every queue exists and is a production
    queue. A disabled queue is accepted: the runtime falls back to the Default
    queue. A reason is checked for its size, its placeholders, and that its
    outcome names a review queue for a reviewer to read it in. A ``run_from``
    action is checked as ``_check_run_from`` says, and an ``override`` action as
    ``_check_override`` says. A table at a hook stage holds no ``review_queue``
    action, and a table at the Review Routing step no ``override`` action. A
    disabled table is checked like any other, so turning it on later needs no
    other change, except for its order against the PII tokenizer's
    (``refuse_table_before_tokenizer``).

    Args:
        config: The full ``IDPConfig`` about to be saved.
        queue_lookup: Returns a production queue by id, or ``None``. Without one,
            queue ids are checked for their form only.
        profile: The name of the profile ``config`` is saved as. A ``run_from``
            action must name another one. Without it that is not checked.
        profile_lookup: Returns the profile a ``run_from`` action names, or
            ``None`` when the saving caller cannot use it. Without one, profile
            names are checked for their form only.
        model_choices: Returns the models the stack offers for an override's
            model setting. Without one, a model id is checked for its form, and
            refused when it reached end of life.
        engines: The engines the stack can run, when the saving caller knows
            (a headless stack deploys no DMN engine, so only ``builtin``). A table
            at a hook stage that names another one is refused: it fails closed,
            so every document would stop there. Without it, an engine is checked
            for being registered only. At the Review Routing step a table whose
            engine is not deployed sends documents to the Default queue, and a
            headless stack does not route there at all, so it is not refused.

    Raises:
        ConfigurationValidationError: naming the table, the rule, and the input
            or the reason placeholder.
    """
    from idp_common.config.configuration_manager import ConfigurationValidationError
    from idp_common.decision_tables.engine import ENGINES

    routing = config.routing
    section_bytes = _size(json.dumps(routing.model_dump(), separators=(",", ":")))
    if len(routing.tables) > MAX_TABLES:
        raise ConfigurationValidationError(
            f"The routing section holds {len(routing.tables)} tables; the limit is "
            f"{MAX_TABLES}"
        )
    seen_tables: set[str] = set()
    for position, table in enumerate(routing.tables, start=1):
        if not _ID_RE.match(table.id):
            _refuse(
                # A table with no id is named by its position in the section.
                table.id or f"#{position}",
                "the table id must be 1 to 64 characters: lower-case letters, "
                "digits, '_', '.' and '-', starting with a letter or a digit",
            )
        if table.id in seen_tables:
            _refuse(table.id, "the table id is used by another table")
        seen_tables.add(table.id)
    if section_bytes > MAX_SECTION_BYTES:
        raise ConfigurationValidationError(
            f"The routing section is {section_bytes} bytes; the limit is "
            f"{MAX_SECTION_BYTES} bytes"
        )
    for table in routing.tables:
        _check_table_limits(table)

    blueprint_mode = flag_is_true(blueprint_mode_value(config))
    for table in routing.tables:
        _check_table_settings(table, blueprint_mode, ENGINES)
        if (
            engines is not None
            and table.stage in HOOK_STAGES
            and table.engine not in engines
        ):
            _refuse(
                table.id,
                f"the engine '{table.engine}' is not deployed on this stack, and a "
                f"table at {table.stage} stops every document it cannot evaluate; "
                f"the engines here are {', '.join(sorted(engines))}",
            )
    review_tables = [
        table.id
        for table in routing.tables
        if table.enabled and table.stage == STAGE_AFTER_POLICY_RULE_VALIDATION
    ]
    if len(review_tables) > 1:
        _refuse(
            review_tables[1],
            f"tables {', '.join(repr(t) for t in review_tables)} are both enabled "
            f"at the Review Routing step ({STAGE_AFTER_POLICY_RULE_VALIDATION}); "
            f"at most one table there can be enabled",
        )

    # One answer per profile name, however many outcomes name it.
    lookup = _memoized(profile_lookup) if profile_lookup is not None else None
    for table in routing.tables:
        _check_actions(
            config,
            table,
            table.default_outcome.actions,
            rule="",
            queue_lookup=queue_lookup,
            profile=profile,
            profile_lookup=lookup,
            model_choices=model_choices,
        )
        _check_reason(config, table, table.default_outcome.reason, rule=None)
        for rule in table.rules:
            _check_actions(
                config,
                table,
                rule.actions,
                rule=rule.id,
                queue_lookup=queue_lookup,
                profile=profile,
                profile_lookup=lookup,
                model_choices=model_choices,
            )
            _check_reason(config, table, rule.reason, rule=rule)
            for condition in rule.conditions:
                check_routing_condition(
                    config,
                    condition,
                    table_id=table.id,
                    rule_id=rule.id,
                    stage=table.stage,
                )
    refuse_table_before_tokenizer(config)


def _check_table_limits(table: RoutingTable) -> None:
    """Refuse a table's label, rules or conditions past their limits."""
    table_id = table.id
    if _size(table.label) > MAX_LABEL_BYTES:
        _refuse(table_id, f"the table label is longer than {MAX_LABEL_BYTES} bytes")
    if len(table.rules) > MAX_RULES:
        _refuse(
            table_id,
            f"the table has {len(table.rules)} rules; the limit is {MAX_RULES}",
        )
    seen: set[str] = set()
    for position, rule in enumerate(table.rules, start=1):
        if not _ID_RE.match(rule.id):
            _refuse(
                table_id,
                "the rule id must be 1 to 64 characters: lower-case letters, "
                "digits, '_', '.' and '-', starting with a letter or a digit",
                # A rule with no id is named by its position in the table.
                rule=rule.id or f"#{position}",
            )
        if rule.id in seen:
            _refuse(table_id, "the rule id is used more than once", rule=rule.id)
        seen.add(rule.id)
        if _size(rule.label) > MAX_LABEL_BYTES:
            _refuse(
                table_id,
                f"the label is longer than {MAX_LABEL_BYTES} bytes",
                rule=rule.id,
            )
        if len(rule.conditions) > MAX_CONDITIONS:
            _refuse(
                table_id,
                f"the rule has {len(rule.conditions)} conditions; the limit is "
                f"{MAX_CONDITIONS}",
                rule=rule.id,
            )
        for condition in rule.conditions:
            # The sizes are checked before the table settings, as they always were.
            _check_condition_size(table_id, rule.id, condition)


def _check_table_settings(table: RoutingTable, blueprint_mode: bool, engines) -> None:
    """Refuse a table's stage, hit policy or engine.

    A hook stage must be one the profile's processing mode reaches: Blueprint
    mode does OCR, classification and extraction in one call, so it has no
    point after OCR, classification or the section map.
    """
    from idp_common.config.hook_point_reachability import reachable_hook_points

    if table.stage not in STAGES:
        _refuse(
            table.id,
            f"the stage '{table.stage}' is not supported; the stages are "
            f"{', '.join(STAGES)}",
        )
    point = HOOK_POINT_OF_STAGE.get(table.stage)
    if point is not None and point not in reachable_hook_points(blueprint_mode):
        reached = [
            stage
            for stage in STAGES
            if HOOK_POINT_OF_STAGE.get(stage) is None
            or HOOK_POINT_OF_STAGE[stage] in reachable_hook_points(blueprint_mode)
        ]
        _refuse(
            table.id,
            f"this profile processes in {_mode_name(blueprint_mode)} mode, which "
            f"never reaches {table.stage}; a table there can be at "
            f"{' or '.join(reached)}",
        )
    if table.hit_policy != HIT_POLICY_FIRST:
        _refuse(
            table.id,
            f"the hit policy '{table.hit_policy}' is not supported; the only hit "
            f"policy is '{HIT_POLICY_FIRST}'",
        )
    if table.engine not in engines:
        _refuse(
            table.id,
            f"the engine '{table.engine}' is not registered; registered: "
            f"{', '.join(sorted(engines))}",
        )


def _memoized(lookup: ProfileLookup) -> ProfileLookup:
    answers: dict[str, Optional[ProfileInfo]] = {}

    def memo(name: str) -> Optional[ProfileInfo]:
        if name not in answers:
            answers[name] = lookup(name)
        return answers[name]

    return memo


def _policy_placeholders(reason: str) -> List[str]:
    """The placeholders of ``reason`` that show a policy rule result, as written.

    A reason that does not parse has none: a save refuses it, and a stored one is
    not this function's to report.
    """
    try:
        placeholders = parse_reason(reason)
    except ReasonSyntaxError:
        return []
    found: List[str] = []
    for placeholder in placeholders:
        if (
            placeholder.kind == KIND_INPUT
            and policy_input(placeholder.input)
            and placeholder.text not in found
        ):
            found.append(placeholder.text)
    return found


#: The config sections of the hook points a ``hook_result`` can come from, in
#: run order, each with the stage of a table at that point (``None`` for
#: ``preprocessing``, where no table runs).
_HOOK_SECTIONS = (
    ("preprocessing", None),
    ("ocr", STAGE_POST_OCR),
    ("classification", STAGE_POST_CLASSIFICATION),
    ("rule_validation", "post_rule_validation"),
)


def hooks_before(config: Any, table: RoutingTable) -> List[str]:
    """The ``featureId`` of each enabled hook that runs before ``table``.

    The hooks of the earlier points, and those of the table's own point with a
    lower or the same ``order`` (on a tie a Lambda hook runs first). A table at
    ``post_extraction`` comes after the points up to classification; the
    per-section ``extraction.postHook`` hooks are not among them.
    """
    stage = table.stage
    found: List[str] = []
    for section, point_stage in _HOOK_SECTIONS:
        if point_stage is not None and STAGES.index(point_stage) > STAGES.index(stage):
            break
        block = getattr(config, section, None)
        if section == "preprocessing":
            hooks = [block] if block is not None else []
        else:
            hooks = list(getattr(block, "postHook", None) or [])
        for hook in hooks:
            if not getattr(hook, "enabled", True) or not getattr(hook, "arn", None):
                continue
            if point_stage == stage and getattr(hook, "order", 0) > table.order:
                continue
            feature_id = getattr(hook, "featureId", "")
            if feature_id and feature_id not in found:
                found.append(feature_id)
    return found


#: The ``featureId`` of the PII tokenizer's hook entries.
PII_FEATURE_ID = "pii-anonymizer"


def _function_of(arn: Any) -> str:
    """A Lambda ARN without its version or alias."""
    return ":".join(str(arn or "").split(":")[:7])


def _tokenizer_order(config: Any) -> Optional[int]:
    """The ``order`` of the first enabled PII tokenizer hook after OCR, or ``None``.

    An entry is the tokenizer's by its ``featureId``, or because it names the function
    ``value_protection`` names.
    """
    named = _function_of(getattr(getattr(config, "value_protection", None), "arn", ""))
    orders = [
        hook.order
        for hook in getattr(getattr(config, "ocr", None), "postHook", None) or []
        if hook.enabled
        and hook.arn
        and (
            hook.featureId == PII_FEATURE_ID
            or (bool(named) and _function_of(hook.arn) == named)
        )
    ]
    return min(orders, default=None)


def refuse_table_before_tokenizer(config: Any) -> None:
    """Refuse a table after OCR that can take a document past the PII tokenizer.

    A table at ``post_ocr`` that runs the document again ends the run there, so a
    tokenizer hook after it never runs, and the run that follows starts at
    classification with the untokenized text. On a tie the hook runs first, as the
    dispatcher runs them. Only what would run counts: an enabled table, and an enabled
    rule or the default outcome with a ``run_from`` action.

    Raises:
        ConfigurationValidationError: naming the table and the order to use.
    """
    tokenizer = _tokenizer_order(config)
    if tokenizer is None:
        return
    for table in tables_at(getattr(config, "routing", None), STAGE_POST_OCR):
        outcomes = [
            table.default_outcome,
            *(rule for rule in table.rules if rule.enabled),
        ]
        if table.order < tokenizer and any(
            action.type == ACTION_RUN_FROM
            for outcome in outcomes
            for action in outcome.actions
        ):
            _refuse(
                table.id,
                f"it can run a document again before the PII tokenizer has replaced "
                f"its personal data: the table's order is {table.order} and the "
                f"tokenizer's {tokenizer}. Give the table order {tokenizer} or "
                f"higher; on the same order the tokenizer runs first",
            )


def _hook_result_warnings(config: Any) -> List[str]:
    """One warning for each ``hook_result`` feature no earlier hook has."""
    warnings: List[str] = []
    routing = getattr(config, "routing", None)
    for table in getattr(routing, "tables", None) or []:
        if table.stage not in STAGES:
            continue
        available = set(hooks_before(config, table))
        for rule in table.rules:
            if not rule.enabled:
                continue
            for condition in rule.conditions:
                if condition.input != "hook_result":
                    continue
                feature_id = condition.path.partition(".")[0]
                if feature_id and feature_id not in available:
                    warnings.append(
                        f"Routing table '{table.id}', rule '{rule.id}': no enabled "
                        f"hook '{feature_id}' runs before this table, so "
                        f"hook_result {condition.path} has no value there."
                    )
    return warnings


_SUMMARIZATION_ENABLED = "summarization.enabled"


def _idle_override_reason(config: Any, key: str, summarization_on: bool) -> str:
    """Why overriding ``key`` changes nothing in a run under ``config``; ``""`` when
    it can. ``summarization_on`` is whether a run can have summarization on.

    ``extraction.confidence`` with mode ``integrated`` is not reported: a section can
    still be scored in a separate pass there.
    """
    if key.startswith("classification.combined."):
        if config.classification.strategy == "split_then_classify":
            return (
                "this profile classifies with split_then_classify, which uses its "
                "own models"
            )
    elif key.startswith("extraction.confidence."):
        confidence = config.extraction.confidence
        if not confidence.enabled:
            return "confidence scoring is off for this profile"
        if confidence.method == "decision_model":
            return "a decision model scores confidence in this profile"
    elif key.startswith("summarization.") and key != _SUMMARIZATION_ENABLED:
        if not summarization_on:
            return "summarization is off for this profile"
    return ""


def _idle_override_warnings(config: Any) -> List[str]:
    """One warning for each outcome and reason whose overrides change nothing.

    Read against this profile, so a ``run_from`` outcome that names another profile
    is not checked. Summarization can be turned on by the outcome's own overrides,
    or by an ``override`` action of another table, whose settings merge with these.
    """
    outcomes = [
        (table, where, action)
        for table in getattr(getattr(config, "routing", None), "tables", None) or []
        for where, actions in [
            *((f"rule '{r.id}'", r.actions) for r in table.rules if r.enabled),
            ("default outcome", table.default_outcome.actions),
        ]
        for action in actions
        if action.overrides
        and (
            action.type == ACTION_OVERRIDE
            or (action.type == ACTION_RUN_FROM and not action.profile)
        )
    ]
    warnings: List[str] = []
    for table, where, action in outcomes:
        summarization_on = (
            config.summarization.enabled
            or action.overrides.get(_SUMMARIZATION_ENABLED) is True
            or any(
                other is not table
                and other.enabled
                and change.type == ACTION_OVERRIDE
                and change.overrides.get(_SUMMARIZATION_ENABLED) is True
                for other, _where, change in outcomes
            )
        )
        idle: dict[str, List[str]] = {}
        for key in action.overrides:
            reason = _idle_override_reason(config, key, summarization_on)
            if reason:
                idle.setdefault(reason, []).append(key)
        warnings.extend(
            f"Routing table '{table.id}', {where}: the override of "
            f"{', '.join(keys)} has no effect, because {reason}."
            for reason, keys in idle.items()
        )
    return warnings


def routing_warnings(config: Any) -> List[str]:
    """What a saved ``routing`` section will not do, though the save is accepted.

    A routing rule that tests a policy rule result never matches while policy
    rule validation is off for the profile or the profile has no policies, and a
    reason that shows one shows nothing. One warning for each enabled routing
    rule that does either, and one for the default outcome's reason, while
    policy rule validation is off. And one for each ``hook_result`` condition
    whose hook does not run before its table (:func:`hooks_before`): removing a
    hook stays possible while a table reads it. And one for each outcome that
    overrides settings the profile does not use.

    Pure: it reads ``config`` only. It never raises.
    """
    warnings: List[str] = []
    for collect in (_hook_result_warnings, _idle_override_warnings):
        try:
            warnings.extend(collect(config))
        except Exception:  # noqa: BLE001 — a warning must never fail a save
            logger.warning("event=routing_warnings_failed", exc_info=True)
    try:
        from idp_common.config.feature_flags import policy_rule_validation_enabled

        if policy_rule_validation_enabled(config):
            return warnings
        routing = getattr(config, "routing", None)
        for table in getattr(routing, "tables", None) or []:
            prefix = f"Routing table '{table.id}'"
            for rule in table.rules:
                if not rule.enabled:
                    continue
                tested: List[str] = []
                for condition in rule.conditions:
                    named = f"{condition.input} {condition.path}".strip()
                    if policy_input(condition.input) and named not in tested:
                        tested.append(named)
                shown = _policy_placeholders(rule.reason)
                if tested:
                    warnings.append(
                        f"{prefix}, rule '{rule.id}': this routing rule tests a "
                        f"policy rule result ({', '.join(tested)}), and policy "
                        f"rule validation is off for this profile or it has no "
                        f"policies, so the routing rule never matches."
                    )
                elif shown:
                    warnings.append(
                        f"{prefix}, rule '{rule.id}': the reason shows a policy "
                        f"rule result ({', '.join(shown)}), which is empty while "
                        f"policy rule validation is off."
                    )
            shown = _policy_placeholders(table.default_outcome.reason)
            if shown:
                warnings.append(
                    f"{prefix}, default outcome: the reason shows a policy rule "
                    f"result ({', '.join(shown)}), which is empty while policy "
                    f"rule validation is off."
                )
    except Exception:  # noqa: BLE001 — a warning must never fail a save
        logger.warning("event=routing_warnings_failed", exc_info=True)
    return warnings
