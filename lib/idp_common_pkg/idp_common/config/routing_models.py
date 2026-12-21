# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The ``routing`` section of a configuration profile: review routing tables.

A routing table is an ordered list of routing rules. Each rule has conditions over
routing inputs, a list of actions (send the document to a review queue; run it
again from a step under another profile, with settings overridden, or both; or, at
a hook point, change settings of the steps still to run in this run; an empty list
means no review) and a reason the reviewer reads. The first rule that matches
wins.

A table's ``stage`` says where it is evaluated: at the Review Routing step, after
policy rule validation (``after_policy_rule_validation``), or at a hook point
(:data:`HOOK_STAGES`), where the pipeline-hooks dispatcher runs it among that
point's Lambda hooks by ``order``. A table at ``post_extraction`` runs once per
document after the section map.

**These models accept more than a saved profile may hold, on purpose.** A document
is processed with the revision it is pinned to, and that revision must always
load: one written before this section existed, and one written by newer code that
knows a value this code does not. So:

- every field has a default, and a profile with no ``routing`` key gets the
  built-in table (:func:`builtin_rules`) from the model default;
- ``stage``, ``hit_policy``, ``engine``, ``aggregate`` and the action ``type``
  are plain strings, not ``Literal`` types;
- there is no cross-field validator.

What a profile may hold is checked when it is saved, by
``idp_common.config.routing_validation.validate_routing``.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence

from pydantic import (
    BaseModel,
    Field,
    SerializerFunctionWrapHandler,
    ValidationInfo,
    field_validator,
    model_serializer,
)

from idp_common.run_plan.steps import (
    ASSESSMENT,
    CLASSIFICATION,
    EXTRACTION,
    POLICY_RULE_VALIDATION,
)

#: The id, hit policy and engine of the table a profile starts with.
DEFAULT_TABLE_ID = "review-routing"
HIT_POLICY_FIRST = "FIRST"
ENGINE_BUILTIN = "builtin"

#: Where a table is evaluated. The Review Routing step comes after policy rule
#: validation and its hook. The others are hook stages.
STAGE_POST_OCR = "post_ocr"
STAGE_POST_CLASSIFICATION = "post_classification"
#: Once per document, after the section map (extraction and assessment of every
#: section), before policy rule validation.
STAGE_POST_EXTRACTION = "post_extraction"
STAGE_POST_RULE_VALIDATION = "post_rule_validation"
STAGE_AFTER_POLICY_RULE_VALIDATION = "after_policy_rule_validation"
#: Every stage, in pipeline order.
STAGES = (
    STAGE_POST_OCR,
    STAGE_POST_CLASSIFICATION,
    STAGE_POST_EXTRACTION,
    STAGE_POST_RULE_VALIDATION,
    STAGE_AFTER_POLICY_RULE_VALIDATION,
)
#: The stages a table runs at as a hook entry: no review queue there.
HOOK_STAGES = STAGES[:-1]
#: The hook point (``hook_point_reachability``) each hook stage runs at. A table
#: at ``post_extraction`` is not among the per-section ``postExtraction`` hooks,
#: and the section map that leads to it exists where that point does.
HOOK_POINT_OF_STAGE = {
    STAGE_POST_OCR: "postOcr",
    STAGE_POST_CLASSIFICATION: "postClassification",
    STAGE_POST_EXTRACTION: "postExtraction",
    STAGE_POST_RULE_VALIDATION: "postRuleValidation",
}
#: A table's place among the Lambda hooks of its point when it names none.
DEFAULT_TABLE_ORDER = 100

#: The action types: send the document to a review queue; end the run and run
#: the document again from a step, under another configuration profile, with
#: settings overridden, or both; or, at a hook stage, change settings of the
#: steps still to run in this run (``override``).
ACTION_REVIEW_QUEUE = "review_queue"
ACTION_RUN_FROM = "run_from"
ACTION_OVERRIDE = "override"
ACTION_TYPES = (ACTION_REVIEW_QUEUE, ACTION_RUN_FROM, ACTION_OVERRIDE)

#: The steps a ``run_from`` action can start the document again at, in pipeline
#: order (``idp_common.run_plan.steps`` ids).
RUN_FROM_STARTS = (CLASSIFICATION, EXTRACTION, ASSESSMENT, POLICY_RULE_VALIDATION)

#: The ``run_from`` fields, left out of a dump while they are empty, so an action
#: that does not use them is stored as it always was.
_RUN_FROM_FIELDS = ("start_at", "profile", "overrides")

#: A table's fields left out of a dump while they hold their default, so a table
#: that does not use them is stored as it always was.
_TABLE_DEFAULTS = {"label": "", "enabled": True, "order": DEFAULT_TABLE_ORDER}

#: The Default review queue's id (``idp_common.review_queues.queue_defs``
#: declares the same value; this module must not import that package).
DEFAULT_QUEUE = "default"

#: Ids of the built-in rules.
BUILTIN_EXTRACTION_FAILED = "builtin-extraction-failed"
BUILTIN_CONFIDENCE_ALERTS = "builtin-confidence-alerts"
BUILTIN_MISSING_REQUIRED = "builtin-missing-required"

#: The reasons of the built-in rules. ``system_defaults/base-routing.yaml`` holds
#: the same three texts.
BUILTIN_EXTRACTION_FAILED_REASON = (
    "Sections whose extraction failed: {extraction_failed_count}. They have no "
    "extracted values: enter them from the document."
)
BUILTIN_CONFIDENCE_REASON = (
    "Fields below the confidence threshold: {confidence_alert_count}. Check the "
    "highlighted fields and correct them."
)
BUILTIN_MISSING_REQUIRED_REASON = (
    "Required fields with no value: {missing_required_field_count}. Fill them in "
    "from the document."
)

MIN_CONSECUTIVE_PLACEMENTS = 1
MAX_CONSECUTIVE_PLACEMENTS = 10


class RoutingAction(BaseModel):
    """One thing that happens to a document a routing rule matches."""

    type: str = Field(
        default=ACTION_REVIEW_QUEUE,
        description="The action type: 'review_queue' or 'run_from'",
    )
    queue: str = Field(
        default="",
        description="The review queue id, for a review_queue action",
    )
    start_at: str = Field(
        default="",
        description="For a run_from action: the step the document runs again "
        "from (classification, extraction, assessment or policy_rule_validation)",
    )
    profile: str = Field(
        default="",
        description="For a run_from action: the configuration profile the "
        "document runs again under",
    )
    overrides: Dict[str, Any] = Field(
        default_factory=dict,
        description="Settings changed by dotted key, such as extraction.model "
        "(idp_common.config.run_overrides): for a run_from action, for the run "
        "that follows; for an override action, for the steps still to run in "
        "this run",
    )

    @model_serializer(mode="wrap")
    def _omit_unused(self, handler: SerializerFunctionWrapHandler) -> Any:
        """The action without the fields its type leaves empty.

        A ``review_queue`` action is written as ``{type, queue}``, as it was
        before ``run_from`` existed, and a ``run_from`` action without an empty
        ``queue``.
        """
        data = handler(self)
        if isinstance(data, dict):
            for name in _RUN_FROM_FIELDS:
                if name in data and not data[name]:
                    del data[name]
            if data.get("type") != ACTION_REVIEW_QUEUE and not data.get("queue"):
                data.pop("queue", None)
        return data


class RoutingCondition(BaseModel):
    """One test over one routing input. A rule matches when all its conditions hold."""

    input: str = Field(description="The routing input the condition reads")
    path: str = Field(
        default="",
        description="What the input is read for: a field path for field_value, a "
        "policy rule id for policy_rule_verdict, a policy type for "
        "failed_policy_rule_count, a class for class_present",
    )
    aggregate: str = Field(
        default="any",
        description="For an input that is a list: 'any' (one value passes the "
        "test), 'all' (every value passes) or 'count' (the test is on the number "
        "of values)",
    )
    test: str = Field(
        default="-",
        description="The test the value must pass, as a DMN unary test; '-' "
        "matches any value",
    )


class RoutingRule(BaseModel):
    """One row of a routing table."""

    id: str = Field(description="The rule's id, unique in its table")
    label: str = Field(default="", description="A name shown to people")
    enabled: bool = Field(
        default=True, description="A disabled rule is kept but never evaluated"
    )
    conditions: List[RoutingCondition] = Field(
        default_factory=list,
        description="Conditions that must all hold; with none, the rule matches "
        "every document",
    )
    actions: List[RoutingAction] = Field(
        default_factory=list,
        description="What happens to a matching document, in order; empty means "
        "it is not reviewed",
    )
    reason: str = Field(
        default="",
        description="What the reviewer reads; {placeholders} are filled with the "
        "document's values",
    )


class RoutingDefaultOutcome(BaseModel):
    """What happens to a document no routing rule matches."""

    actions: List[RoutingAction] = Field(
        default_factory=list,
        description="What happens to the document, in order; empty means it is "
        "not reviewed",
    )
    reason: str = Field(
        default="",
        description="What the reviewer reads; {placeholders} are filled with the "
        "document's values",
    )


def review_queue_of(actions: Sequence[RoutingAction]) -> str:
    """The queue of the first review_queue action, '' when there is none (not
    reviewed)."""
    for action in actions or ():
        if action.type == ACTION_REVIEW_QUEUE:
            return action.queue
    return ""


def run_from_of(actions: Sequence[RoutingAction]) -> Optional[RoutingAction]:
    """The first run_from action, or ``None`` when there is none."""
    for action in actions or ():
        if action.type == ACTION_RUN_FROM:
            return action
    return None


def override_of(actions: Sequence[RoutingAction]) -> Optional[RoutingAction]:
    """The first override action, or ``None`` when there is none."""
    for action in actions or ():
        if action.type == ACTION_OVERRIDE:
            return action
    return None


def queue_actions(queue: str) -> List[RoutingAction]:
    """``[RoutingAction(queue=queue)]`` for a queue id, ``[]`` for ``''``."""
    return [RoutingAction(queue=queue)] if queue else []


def builtin_rules() -> List[RoutingRule]:
    """The rules a profile has until an Admin changes them.

    They hold a document exactly when review queues held it before routing
    tables existed: a document that has not been reviewed goes to the Default
    queue when a section's extraction failed (#2038), when it has a confidence
    alert, and when it has a missing required field and
    ``hitl.route_missing_required_fields`` is on. The failed extraction comes
    first: such a section has no fields, so its required fields are missing
    too, and the first routing rule that matches gives the reviewer the reason.

    New instances on every call, so a caller that edits its copy changes no
    other configuration.
    """
    return [
        RoutingRule(
            id=BUILTIN_EXTRACTION_FAILED,
            label="Failed extractions",
            conditions=[
                RoutingCondition(input="reviewed", test="false"),
                RoutingCondition(input="extraction_failed_count", test="> 0"),
            ],
            actions=queue_actions(DEFAULT_QUEUE),
            reason=BUILTIN_EXTRACTION_FAILED_REASON,
        ),
        RoutingRule(
            id=BUILTIN_CONFIDENCE_ALERTS,
            label="Confidence alerts",
            conditions=[
                RoutingCondition(input="reviewed", test="false"),
                RoutingCondition(input="confidence_alert_count", test="> 0"),
            ],
            actions=queue_actions(DEFAULT_QUEUE),
            reason=BUILTIN_CONFIDENCE_REASON,
        ),
        RoutingRule(
            id=BUILTIN_MISSING_REQUIRED,
            label="Missing required fields",
            conditions=[
                RoutingCondition(input="reviewed", test="false"),
                RoutingCondition(input="route_missing_required_fields", test="true"),
                RoutingCondition(input="missing_required_field_count", test="> 0"),
            ],
            actions=queue_actions(DEFAULT_QUEUE),
            reason=BUILTIN_MISSING_REQUIRED_REASON,
        ),
    ]


class RoutingTable(BaseModel):
    """An ordered list of routing rules and what happens when none matches."""

    id: str = Field(default=DEFAULT_TABLE_ID, description="The table's id")
    label: str = Field(
        default="", description="A name shown to people; the id when empty"
    )
    enabled: bool = Field(
        default=True, description="A disabled table is kept but not evaluated"
    )
    stage: str = Field(
        default=STAGE_AFTER_POLICY_RULE_VALIDATION,
        description="Where in the pipeline the table is evaluated: "
        "after_policy_rule_validation (the Review Routing step), post_ocr, "
        "post_classification, post_extraction or post_rule_validation",
    )
    order: int = Field(
        default=DEFAULT_TABLE_ORDER,
        description="Where the table runs among the Lambda hooks of its hook "
        "point: lower first, and after the Lambda hooks of the same order. "
        "Ignored at post_extraction and at the Review Routing step",
    )
    hit_policy: str = Field(
        default=HIT_POLICY_FIRST,
        description="How a rule is chosen when several match; FIRST takes the "
        "first in table order",
    )
    engine: str = Field(
        default=ENGINE_BUILTIN,
        description="The decision-table engine that evaluates it",
    )
    rules: List[RoutingRule] = Field(
        default_factory=builtin_rules,
        description="Routing rules, in the order they are evaluated",
    )
    default_outcome: RoutingDefaultOutcome = Field(
        default_factory=RoutingDefaultOutcome,
        description="What happens to a document no rule matches",
    )

    @model_serializer(mode="wrap")
    def _omit_defaults(self, handler: SerializerFunctionWrapHandler) -> Any:
        """The table without ``label``, ``enabled`` and ``order`` at their
        defaults, so a table that does not use them is stored as before."""
        data = handler(self)
        if isinstance(data, dict):
            for name, default in _TABLE_DEFAULTS.items():
                if (
                    name in data
                    and data[name] == default
                    and (type(data[name]) is type(default))
                ):
                    del data[name]
        return data


def tables_at(routing: Any, stage: str) -> List[RoutingTable]:
    """The enabled tables of a routing section at ``stage``, in its order.

    ``routing`` is a ``RoutingConfig``, or anything with ``tables``; ``None``
    has none.
    """
    return [
        table
        for table in getattr(routing, "tables", None) or []
        if getattr(table, "stage", STAGE_AFTER_POLICY_RULE_VALIDATION) == stage
        and getattr(table, "enabled", True) is not False
    ]


def _default_tables() -> List[RoutingTable]:
    return [RoutingTable()]


def _stored_whole_number(value: Any) -> Any:
    """``value`` as an int when it is a whole number stored as text, else as it is."""
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value.strip())
    return value


def routing_numbers(section: Any) -> Any:
    """A stored ``routing`` section with its whole-number settings as numbers.

    A profile is stored with every number as text
    (``ConfigurationRecord._stringify_values``), and a raw read of it, which is
    what the configuration API returns as a profile's own settings, gives that
    text back: a table's ``order`` reads ``"20"``. The model holds ints, which
    is what a reader of the section expects. This returns a copy with a table's
    ``order`` and the section's ``max_consecutive_placements`` as ints when they
    are whole-number text, and everything else as stored. Anything that is not
    a section is returned as it is.
    """
    if not isinstance(section, dict):
        return section
    converted = dict(section)
    if "max_consecutive_placements" in converted:
        converted["max_consecutive_placements"] = _stored_whole_number(
            converted["max_consecutive_placements"]
        )
    tables = converted.get("tables")
    if isinstance(tables, list):
        converted["tables"] = [
            {**table, "order": _stored_whole_number(table["order"])}
            if isinstance(table, dict) and "order" in table
            else table
            for table in tables
        ]
    return converted


class RoutingConfig(BaseModel):
    """Routing tables: the one the Review Routing step evaluates, and the ones
    at hook points."""

    tables: List[RoutingTable] = Field(
        default_factory=_default_tables,
        description="Routing tables, up to 20, with unique ids. At most one "
        "enabled table is at the Review Routing step",
    )
    max_consecutive_placements: int = Field(
        default=3,
        description="How many times in a row a document can be placed in a review "
        "queue: the first placement, and each time a rule sends a reviewed "
        "document to a queue again. Above it the run continues. Clamped to 1-10.",
    )

    @field_validator("max_consecutive_placements", mode="before")
    @classmethod
    def parse_max_consecutive_placements(cls, v: Any, info: ValidationInfo) -> int:
        """Whole number clamped to 1-10, so a stored out-of-range value never fails
        the configuration a document is pinned to."""
        # Imported here: ``models`` imports this module, and by the time a value is
        # validated it is fully loaded.
        from idp_common.config.models import _parse_whole_number

        return max(
            MIN_CONSECUTIVE_PLACEMENTS,
            min(MAX_CONSECUTIVE_PLACEMENTS, _parse_whole_number(v, info, cls)),
        )
