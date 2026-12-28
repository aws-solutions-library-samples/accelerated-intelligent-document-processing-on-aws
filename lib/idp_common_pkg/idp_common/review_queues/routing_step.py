# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The routing decision: where a document goes after policy rule validation.

``decide`` evaluates the profile's routing table against the document and answers
one of four things: hold the document in a review queue, let the run continue,
end it as rejected, or end it so the document runs again from a step under
another profile, with settings overridden, or both (``rerun``, a ``run_from``
outcome). It is the routing step of the
state machine, for both processing modes.

The table is a decision table (``idp_common.decision_tables``) whose inputs come
from the document (``routing_inputs``). The built-in rules hold a document
exactly when review queues held it before routing rules existed.

A document that is held gets the reason its reviewer reads: the matched routing
rule's reason with the document's values in place of its placeholders
(``idp_common.config.routing_reason``), or a text built from the rule's
conditions when it has none. It also gets the policy rules it failed, whichever
routing rule placed it. The reason can hold extracted values, so it is stored on
the review item and never logged.

``decide`` never raises for a configuration or a document it cannot evaluate: an
unreviewed document then goes to the Default queue, which is the safe side. That
includes a table whose engine could not answer (``kie``, when its Lambda is not
configured, cannot be called or refuses the table), which is logged and counted
apart (``RoutingEngineErrors``). An engine that could not answer for a moment (the
call failed, or the engine's environment did: ``EngineError.retry_later``) raises
``TransientError`` instead while the state has retries left
(``retry_engine_errors``), so the state retries before the document falls back. A
storage failure does raise, so the state retries.

``decide_at_hook`` evaluates the tables of a hook stage (``post_ocr`` and the
others): the pipeline-hooks dispatcher asks for one table among the Lambda hooks
of its point, and the state after the section map for every table at
``post_extraction``. It answers ``continue`` or ``rerun``: a table there holds no
document for review. An ``override`` outcome continues, with the settings of the
steps still to run changed on the document (``config_overrides``), which the
step Lambdas pass to the configuration loader. It fails closed: a table that
cannot be evaluated raises ``RoutingTableError``, and so do a ``run_from`` outcome
the document cannot follow and an ``override`` outcome that does not apply, so
the document stops rather than going on as if the table had not been there.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Literal, Mapping, Optional

from pydantic import BaseModel, Field

from idp_common.config.feature_flags import review_routing_enabled
from idp_common.config.routing_models import (
    STAGE_AFTER_POLICY_RULE_VALIDATION,
    RoutingCondition,
    RoutingConfig,
    RoutingDefaultOutcome,
    RoutingRule,
    RoutingTable,
    run_from_of,
    tables_at,
)
from idp_common.config.routing_reason import (
    CONFIDENCE_THRESHOLD,
    KIND_CONDITION_VALUE,
    MAX_RENDERED_REASON_BYTES,
    SOURCE_ADMIN,
    SOURCE_FALLBACK,
    Placeholder,
    cut_bytes,
    format_value,
    render_reason,
)
from idp_common.config.routing_validation import (
    REVIEW_RESULT_CHOICES,
    override_start,
    routing_input,
)
from idp_common.config.run_overrides import merged
from idp_common.decision_tables import evaluate
from idp_common.decision_tables.models import DecisionResult, EngineError
from idp_common.decision_tables.sfeel import display_values
from idp_common.run_plan.asl import (
    ENTRY_BEGINNING,
    ENTRY_CLASSIFICATION,
    ENTRY_EXTRACTION,
)
from idp_common.run_plan.models import RunKind

from .api_models import RoutingTestResult
from .hook_results import HookResults
from .keys import history_ttl
from .models import PolicyFailure, ReviewItemRecord, ReviewResultEntry, RoutedBy
from .queue_defs import DEFAULT_QUEUE_ID, QueueDefinition, production_queue_lookup
from .reasons import build_reasons, hitl_threshold
from .review_results import carried_results, latest_and_earlier
from .routing import (
    _is_finalize_run,
    _iso,
    _withdraw,
    default_queue,
    has_test_studio_marker,
    is_test_studio_document,
    place_for_review,
    queue_definitions,
    row_history_ttl,
    withdraw_test_run_item,
)
from .routing_dmn import (
    KIND_NO_REVIEW,
    KIND_OVERRIDE,
    KIND_QUEUE,
    KIND_RUN_FROM,
    OUTPUT_OUTCOME,
    OUTPUT_OVERRIDES,
    OUTPUT_PROFILE,
    OUTPUT_QUEUE,
    OUTPUT_REASON,
    OUTPUT_START_AT,
    expression_for,
    overrides_of,
    to_decision_table,
)
from .routing_inputs import (
    MAX_WORKERS,
    InputReader,
    UnreadableInput,
    build_inputs,
)
from .statuses import LIVE_ITEM_STATES, MACHINE_RESULT_DISPOSITIONS, QueueItemState

logger = logging.getLogger(__name__)

__all__ = [
    "CONTINUE",
    "HOLD",
    "REJECTED",
    "RERUN",
    "RerunCheck",
    "RoutingDecision",
    "RoutingOutcomeRefused",
    "RoutingTableError",
    "TableDecision",
    "decide",
    "decide_at_hook",
    "evaluate_table",
    "fallback_text",
    "record_table_failure",
    "hook_tables",
    "override_history_entries",
    "routing_table",
    "runs_tables_at",
    "skips_run_from",
    "test_table",
]

HOLD: Literal["hold"] = "hold"
CONTINUE: Literal["continue"] = "continue"
REJECTED: Literal["rejected"] = "rejected"
RERUN: Literal["rerun"] = "rerun"

#: ``check(start_at, profile, overrides)``: why the document cannot run again
#: from ``start_at`` under ``profile`` (``""`` keeps its own) with ``overrides``,
#: or ``""`` when it can. The routing Lambda builds it on the reprocess
#: eligibility rules (``idp_common.run_plan.routing_rerun.rerun_check``).
RerunCheck = Callable[[str, str, Mapping[str, Any]], str]

# Why a decision was made (``RoutingDecision.reason``).
REASON_RULE = "rule"
REASON_DEFAULT_OUTCOME = "default_outcome"
REASON_TEST_STUDIO = "test_studio"
REASON_NO_REVIEW_STORE = "no_review_store"
REASON_HITL_OFF = "hitl_off"
REASON_DEFAULT_QUEUE_OFF = "default_queue_off"
REASON_REVIEW_SKIPPED = "review_skipped"
REASON_REVIEW_REJECTED = "review_rejected"
REASON_UNPLANNED_FINALIZE = "unplanned_finalize"
REASON_PLACEMENT_LIMIT = "placement_limit"
REASON_EVALUATION_ERROR = "evaluation_error"
REASON_RERUN_UNAVAILABLE = "rerun_unavailable"
#: The profile's tables at the Review Routing step are all disabled.
REASON_TABLE_OFF = "table_off"
#: A hook stage: the document's revision has no enabled table there (by that id).
REASON_NO_TABLE = "no_table"

# Why a document was placed in the Default queue instead of the queue a rule named
# (``RoutedBy.fallback_reason``). This is a different field from
# ``RoutingDecision.reason`` above, and each is compared only with its own
# constants; ``evaluation_error`` is a value of both. The values are stored on the
# work item and listed in docs/review-routing.md.
FALLBACK_QUEUE_MISSING = "queue_missing"
FALLBACK_QUEUE_DISABLED = "queue_disabled"
FALLBACK_EVALUATION_ERROR = "evaluation_error"
#: A ``run_from`` outcome named a profile the document cannot run again under now
#: (it was deleted, changed mode or gained a preprocessing hook since the save).
FALLBACK_RERUN_UNAVAILABLE = "rerun_unavailable"

#: The withdrawal reason of a live review a run left behind, when this run's
#: outcome runs the document again (the run that follows routes it again).
_WITHDRAW_RERUN = "superseded_rerun"

#: The document history event of an ``override`` outcome at a hook stage
#: (``idp_common.document_history.events``).
HISTORY_OVERRIDE_EVENT = "overridden_by_routing"

#: ``RoutedBy.inputs`` holds at most this many values, each cut to this many bytes.
MAX_ROUTED_INPUTS = 20
MAX_INPUT_VALUE_BYTES = 200

#: ``RoutedBy.policy_failures`` holds at most this many failed policy rules, each
#: with a reason of at most this many bytes and at most this many pages.
MAX_POLICY_FAILURES = 10
MAX_POLICY_FAILURE_REASON_BYTES = 500
MAX_POLICY_FAILURE_PAGES = 10

# Why a reviewer reads the generated reason and not an Admin's (the ``Cause``
# dimension of the ``RoutingReasonFallback`` metric).
_CAUSE_NO_REASON = "no_reason"
_CAUSE_RENDER_ERROR = "render_error"

_AGGREGATE_ANY = "any"

_COMPLETE = "complete"
_DEFAULT_MAX_PLACEMENTS = 3


class RoutingTableError(Exception):
    """A table at a hook point could not be evaluated, or its ``run_from``
    outcome could not be followed. The document stops.

    The message names the table, the stage and the kind of error, and never a
    value the table read: it reaches the execution history.
    """


class RoutingOutcomeRefused(RoutingTableError):
    """A table at a hook point was evaluated, and the document cannot follow its
    outcome: a ``run_from`` the rerun check refuses, an ``override`` whose
    settings do not apply, or a review queue, which only the Review Routing step
    can send a document to.

    A type of its own, so the pipeline hooks dispatcher, which reads the error by
    its name, does not report it as a table that could not be evaluated.
    """


class TableDecision(BaseModel):
    """What one table at a hook stage decided."""

    table_id: str
    decision: Literal["continue", "rerun"]
    #: ``REASON_RULE`` or ``REASON_DEFAULT_OUTCOME``.
    reason: str
    #: The rule that matched; empty when none did.
    rule_id: str = ""
    #: For an ``override`` outcome: the keys of the settings this table changed,
    #: without values (they stay on the document and in the routing record).
    #: ``None`` for any other outcome, so a dump without ``None`` leaves it out.
    override_keys: Optional[List[str]] = None


class RoutingDecision(BaseModel):
    """What the run does next.

    The handler logs this, so it holds no text a reviewer reads: the reason of a
    placement is on the review item (``RoutedBy.reason``).
    """

    decision: Literal["hold", "continue", "rejected", "rerun"]
    #: Why: a ``REASON_*`` value.
    reason: str
    #: The queue the document was placed in, when held.
    queue: str = ""
    #: The review cycle the placement opened, when held.
    cycle_id: str = ""
    #: The rule that matched; empty when none did.
    rule_id: str = ""
    #: For ``rerun``: the step the document runs again from, the profile (``""``
    #: keeps the document's) and the settings changed for that run. For
    #: ``continue`` at a hook stage: the settings ``override`` outcomes changed
    #: for the steps still to run, merged in table order (``tables`` credits each
    #: table with its own keys).
    start_at: str = ""
    profile: str = ""
    overrides: Dict[str, Any] = Field(default_factory=dict)
    #: At a hook stage: the stage, and the table that decided (or was asked).
    #: Empty when several tables were evaluated and none ran the document again;
    #: ``tables`` has each one's decision then.
    stage: str = ""
    table_id: str = ""
    #: At a hook stage: each table evaluated, in the order it was, with its
    #: decision. Empty when none was (``test_studio``, ``no_table``).
    tables: List[TableDecision] = Field(default_factory=list)
    #: For ``rerun``: the routing decision, for the run left behind to record.
    #: Its ``inputs`` can hold extracted values, so it is left out of a dump of
    #: the decision and the handler does not log it.
    routed_by: Optional[RoutedBy] = Field(default=None, exclude=True)
    #: For ``continue`` at a hook stage: the routing record of each ``override``
    #: outcome that applied, in table order. Left out of a dump for the same
    #: reason as ``routed_by``.
    override_records: List[RoutedBy] = Field(default_factory=list, exclude=True)


def routing_table(config: Any) -> Optional[RoutingTable]:
    """The table evaluated after policy rule validation.

    The profile's enabled table at the Review Routing step; the built-in table
    for a configuration that has no table there; ``None`` when its tables there
    are all disabled, so the step evaluates none.
    """
    routing = getattr(config, "routing", None) if config is not None else None
    enabled = tables_at(routing, STAGE_AFTER_POLICY_RULE_VALIDATION)
    if enabled:
        return enabled[0]
    if any(
        getattr(table, "stage", STAGE_AFTER_POLICY_RULE_VALIDATION)
        == STAGE_AFTER_POLICY_RULE_VALIDATION
        for table in getattr(routing, "tables", None) or []
    ):
        return None
    return RoutingTable()


def hook_tables(config: Any, stage: str) -> List[RoutingTable]:
    """The enabled tables of ``config`` at a hook stage, in the section's order."""
    return tables_at(getattr(config, "routing", None), stage)


def runs_tables_at(document: Any, config: Any, stage: str) -> bool:
    """Whether a run of ``document`` evaluates a table at the hook ``stage``.

    True when the profile has an enabled table there and the document is not a
    Test Studio document, which Review Routing does not route.
    """
    return not is_test_studio_document(document) and bool(hook_tables(config, stage))


#: For each kind of run, whether it starts a chain, so that its tables may run
#: the document again. A rule never starts a run that discards a person's edits
#: or a finished review, and starts one run per chain. Every ``RunKind`` is
#: listed, and a test fails for one that is not.
_STARTS_A_CHAIN: Dict[RunKind, bool] = {
    RunKind.NEW_UPLOAD: True,
    # A person asked for these two, and for what they discard.
    RunKind.REPROCESS: True,
    RunKind.SENT_BACK: True,
    # The run a ``run_from`` outcome asked for: the chain had its one.
    RunKind.ROUTING_RERUN: False,
    # A person's edits or corrections are in the results.
    RunKind.SAVED_EDITS: False,
    RunKind.REVIEW_COMPLETED: False,
    RunKind.LEGACY_REVIEW: False,
    # A person ended the review: with the machine output, or by rejecting.
    RunKind.REVIEW_SKIPPED: False,
    RunKind.REVIEW_REJECTED: False,
    # The plan does not say whether the failed run was itself a run again, or
    # whether the document holds edits.
    RunKind.RESTART_FAILED: False,
}

#: Where a run enters that extracts every section, so it has replaced every
#: result a person could have edited before it. A later entry, and one that
#: extracts the named sections only, keeps results that may hold edits.
_ENTRIES_THAT_EXTRACT_EVERY_SECTION = frozenset(
    {ENTRY_BEGINNING, ENTRY_CLASSIFICATION, ENTRY_EXTRACTION}
)


def skips_run_from(run_plan: Optional[Mapping[str, Any]], *, finalizing: bool) -> bool:
    """Whether this run evaluates its tables with their ``run_from`` outcomes skipped.

    A routing rule never starts a run that discards a person's edits or a
    finished review, and starts one run per chain. So ``run_from`` outcomes are
    evaluated only on a run that starts a chain (``_STARTS_A_CHAIN``: an upload,
    a reprocess or a send-back) and extracts every section
    (``_ENTRIES_THAT_EXTRACT_EVERY_SECTION``), and not on a review item's
    finalize run. A run with no plan, or of a kind this code does not know, skips
    them: what it keeps is not known. ``run_plan`` is the ``runPlan`` block of the
    execution input. Every decider asks this, so they agree.
    """
    plan = run_plan or {}
    try:
        starts_a_chain = _STARTS_A_CHAIN.get(RunKind(plan.get("kind")), False)
    except ValueError:
        starts_a_chain = False
    return (
        finalizing
        or not starts_a_chain
        or plan.get("startAt") not in _ENTRIES_THAT_EXTRACT_EVERY_SECTION
    )


def without_run_from(table: RoutingTable) -> RoutingTable:
    """``table`` with its ``run_from`` outcomes skipped.

    A routing rule whose action is ``run_from`` is left out, so evaluation goes on
    to the next rule, and a default outcome whose action is ``run_from`` becomes
    no review. ``skips_run_from`` says which runs evaluate this table.
    """
    rules = [rule for rule in table.rules if run_from_of(rule.actions) is None]
    default = table.default_outcome
    if run_from_of(default.actions) is not None:
        default = RoutingDefaultOutcome()
    if len(rules) == len(table.rules) and default is table.default_outcome:
        return table
    return table.model_copy(update={"rules": rules, "default_outcome": default})


def _max_placements(config: Any) -> int:
    routing = getattr(config, "routing", None) if config is not None else None
    value = getattr(routing, "max_consecutive_placements", None)
    return value if isinstance(value, int) and value >= 1 else _DEFAULT_MAX_PLACEMENTS


def evaluate_table(table: RoutingTable, inputs: Mapping[str, Any]) -> DecisionResult:
    """Evaluate a routing table against input values (``RoutingInputs.values``).

    The result's outputs are ``outcome`` (``queue`` or ``no_review``), ``queue``
    and ``reason``. ``testRoutingTable`` uses this too, so a test of a table and a
    run decide alike.
    """
    return evaluate(to_decision_table(table), inputs, engine=table.engine)


def _bounded_inputs(
    values: Mapping[str, Any], expressions: List[str]
) -> Dict[str, str]:
    """The values a decision read, each as JSON text, kept small enough to store."""
    bounded: Dict[str, str] = {}
    for expression in expressions:
        if expression in bounded or expression not in values:
            continue
        text = json.dumps(
            values[expression], default=str, separators=(",", ":"), ensure_ascii=False
        )
        cut = text.encode("utf-8")[:MAX_INPUT_VALUE_BYTES]
        bounded[expression] = cut.decode("utf-8", errors="ignore")
        if len(bounded) == MAX_ROUTED_INPUTS:
            break
    return bounded


def _expressions(rules: List[RoutingRule]) -> List[str]:
    return [expression_for(c) for rule in rules for c in rule.conditions]


def _rule(table: RoutingTable, rule_id: str) -> Optional[RoutingRule]:
    return next((r for r in table.rules if r.id == rule_id), None) if rule_id else None


def _metric(name: str, dimensions: Optional[list] = None) -> None:
    from .service import _put_metric

    _put_metric(name, dimensions=dimensions)


def _error_hash(error: BaseException) -> str:
    """A short digest of ``error``'s message, logged in place of the message."""
    return hashlib.sha256(str(error).encode("utf-8", "replace")).hexdigest()[:12]


def _log_evaluation_failure(
    table: RoutingTable,
    error: Exception,
    event: str,
    *,
    run: bool,
    retrying: bool = False,
) -> None:
    """Log why ``table`` was not evaluated, and say when its engine could not answer.

    An engine failure (``EngineError``) is the engine's or its deployment's, not the
    table's or the document's, so its line carries ``cause=engine``, the engine and the
    reason (``code``). Its message is not logged, nor its traceback: an engine's text
    can quote a value the table read (a FEEL error naming the value, a Lambda error
    payload). The line carries ``error_hash`` instead, a digest of the message, so
    repeats of one failure can be told apart from different ones. ``retry`` says
    whether the step raises for the state to retry (``retrying``) or falls back. A
    run (``run``) logs at ERROR and counts an engine failure in the
    ``RoutingEngineErrors`` metric, by engine and reason, on every attempt; a test of
    a table logs at WARNING and counts nothing.
    """
    level = logging.ERROR if run else logging.WARNING
    if isinstance(error, EngineError):
        logger.log(
            level,
            "event=%s cause=engine table=%s engine=%s code=%s error_hash=%s retry=%s",
            event,
            table.id,
            error.engine,
            error.code,
            _error_hash(error),
            "true" if retrying else "false",
        )
        if run:
            _metric(
                "RoutingEngineErrors",
                [
                    {"Name": "Engine", "Value": error.engine},
                    {"Name": "Code", "Value": error.code},
                ],
            )
        return
    logger.log(
        level, "event=%s table=%s error=%s", event, table.id, error, exc_info=run
    )


def _history(
    store: Any,
    item: ReviewItemRecord,
    event: str,
    details: Mapping[str, Any],
    now: datetime,
) -> None:
    """A history entry on ``item``'s cycle. Best effort: the decision stands."""
    try:
        store.put_history(
            item.doc_key,
            item.cycle_id,
            event,
            None,
            details,
            history_ttl(item),
            now_ms=int(now.timestamp() * 1000),
            now_iso=_iso(now),
        )
    except Exception:  # noqa: BLE001
        logger.warning("event=review_history_put_failed", exc_info=True)


def _placed_queue(
    store: Any, outcome_queue: str, fallback: QueueDefinition
) -> tuple[QueueDefinition, str]:
    """The queue an outcome places a document in, and why it is not the one named.

    The queue the outcome names, or ``fallback`` (the Default queue) when that
    one does not exist or is disabled.
    """
    if not outcome_queue or outcome_queue == DEFAULT_QUEUE_ID:
        return fallback, ""
    named = queue_definitions(store).get(outcome_queue)
    if named is None:
        return fallback, FALLBACK_QUEUE_MISSING
    if not named.enabled:
        return fallback, FALLBACK_QUEUE_DISABLED
    return named, ""


def _condition_text(condition: RoutingCondition, values: Mapping[str, Any]) -> str:
    """One condition as a reader sees it, with the value the document had."""
    entry = routing_input(condition.input)
    parts = [entry.label if entry is not None else condition.input]
    if condition.path:
        parts.append(condition.path)
    if entry is not None and entry.is_list and condition.aggregate != _AGGREGATE_ANY:
        parts.append(f"({condition.aggregate})")
    parts.append(condition.test)
    found = format_value(values.get(expression_for(condition)))
    return f"{' '.join(parts)} (found {found})"


def fallback_text(
    rule: Optional[RoutingRule],
    values: Mapping[str, Any],
    *,
    evaluation_error: bool = False,
    rerun_unavailable: str = "",
) -> str:
    """The reason a reviewer reads when the routing rule has none of its own.

    ``rule`` is the routing rule that matched, ``None`` when the table's default
    outcome applied, and ``values`` what the table read (``RoutingInputs.values``).

    - A routing rule: its label (its id when it has none), then each condition
      with the value found, such as
      ``Invoices over 10,000: Field value Invoice:Total > 10000 (found 12000)``.
    - A routing rule with no condition: that it applies to every document.
    - The default outcome: that no routing rule matched.
    - ``evaluation_error``: that the routing rules could not be evaluated.
    - ``rerun_unavailable``: why the document could not run again under the
      profile the outcome names, which is why it is in the Default queue.

    At most ``MAX_RENDERED_REASON_BYTES`` bytes. Never raises.
    """
    if evaluation_error:
        return (
            "The routing rules could not be evaluated, so the document is in the "
            "Default queue."
        )
    if rerun_unavailable:
        named = (
            f"The routing rule '{rule.label or rule.id}'"
            if rule is not None
            else "The default outcome"
        )
        return cut_bytes(
            f"{named} runs the document again, and it cannot: "
            f"{rerun_unavailable} The document is in the Default queue.",
            MAX_RENDERED_REASON_BYTES,
        )
    if rule is None:
        return "No routing rule matched."
    label = rule.label or rule.id
    if not rule.conditions:
        return cut_bytes(
            f"{label}: this routing rule applies to every document",
            MAX_RENDERED_REASON_BYTES,
        )
    conditions = "; ".join(_condition_text(c, values) for c in rule.conditions)
    return cut_bytes(f"{label}: {conditions}", MAX_RENDERED_REASON_BYTES)


def _placeholder_value(
    placeholder: Placeholder,
    rule: Optional[RoutingRule],
    values: Mapping[str, Any],
    reader: InputReader,
    config: Any,
) -> Any:
    """The value a placeholder of ``rule``'s reason stands for.

    An input the table read is taken from ``values``; any other is read through
    ``reader``, which reads no object twice. A condition value is what the
    routing rule's condition compares with.

    Raises:
        IndexError: the placeholder names a condition the routing rule does not
            have (a save refuses it).
        UnaryTestSyntaxError: the condition's test does not parse.

    ``_reason_for`` catches both and shows the fallback.
    """
    if placeholder.kind == CONFIDENCE_THRESHOLD:
        return hitl_threshold(config)
    if placeholder.kind == KIND_CONDITION_VALUE:
        if rule is None:
            raise IndexError("the default outcome has no condition")
        return display_values(rule.conditions[placeholder.index - 1].test)
    condition = RoutingCondition(
        input=placeholder.input, path=placeholder.path, aggregate=_AGGREGATE_ANY
    )
    expression = expression_for(condition)
    if expression in values:
        return values[expression]
    return reader.value(condition)


def _reason_for(
    rule: Optional[RoutingRule],
    template: str,
    values: Mapping[str, Any],
    reader: InputReader,
    config: Any,
    *,
    fallback_reason: str,
    count_fallback: bool = True,
    rerun_unavailable: str = "",
) -> tuple[str, str]:
    """The reason a reviewer reads, and where it came from.

    ``template`` is the reason of the outcome that applied, as written. With one,
    the result is that text with its placeholders filled (``SOURCE_ADMIN``).
    With none, or when it cannot be rendered, the result is ``fallback_text``
    (``SOURCE_FALLBACK``), and the ``RoutingReasonFallback`` metric counts it by
    cause. A test of a table (``test_table``) passes ``count_fallback=False``:
    the metric counts placements, and a test places nothing. Never raises: a
    reason never fails or delays a placement.
    """
    cause = _CAUSE_NO_REASON
    if template.strip():
        try:
            rendered = render_reason(
                template,
                lambda p: _placeholder_value(p, rule, values, reader, config),
            )
            return rendered, SOURCE_ADMIN
        except Exception as error:  # noqa: BLE001 — the fallback is shown instead
            # The error's type only: its message can quote an extracted value.
            logger.warning(
                "event=routing_reason_render_failed rule=%s error=%s",
                rule.id if rule is not None else "-",
                type(error).__name__,
            )
            cause = _CAUSE_RENDER_ERROR
    if count_fallback:
        _metric("RoutingReasonFallback", [{"Name": "Cause", "Value": cause}])
    try:
        text = fallback_text(
            rule,
            values,
            evaluation_error=fallback_reason == FALLBACK_EVALUATION_ERROR,
            rerun_unavailable=rerun_unavailable,
        )
    except Exception as error:  # noqa: BLE001 — a placement is never lost to its text
        logger.warning(
            "event=routing_reason_fallback_failed rule=%s error=%s",
            rule.id if rule is not None else "-",
            type(error).__name__,
        )
        text = ""
    return text, SOURCE_FALLBACK


def _policy_failures(reader: InputReader) -> tuple[List[PolicyFailure], int]:
    """The failed policy rules stored with a placement, and how many there are."""
    try:
        failed, count = reader.failed_policy_rules(
            limit=MAX_POLICY_FAILURES,
            reason_bytes=MAX_POLICY_FAILURE_REASON_BYTES,
            max_pages=MAX_POLICY_FAILURE_PAGES,
        )
        return (
            [
                PolicyFailure(
                    rule_id=rule.rule_id,
                    policy=rule.policy,
                    name=rule.name,
                    reason=rule.reason,
                    pages=list(rule.pages),
                )
                for rule in failed
            ],
            count,
        )
    except Exception as error:  # noqa: BLE001 — the placement stands without them
        logger.warning(
            "event=routing_policy_failures_failed error=%s", type(error).__name__
        )
        return [], 0


def test_table(
    document: Any,
    config: Any,
    routing: Optional[RoutingConfig] = None,
    *,
    mode: Literal["pipeline", "bda"],
    store: Any,
    s3: Any = None,
) -> RoutingTestResult:
    """What a routing table decides for a document, without placing it anywhere.

    ``routing`` is a routing section to try in place of the configuration's own,
    such as one an Admin has not saved yet; ``None`` tests the configuration as
    it is. A section that is given is validated first, as a save validates it.

    The inputs are built and the table evaluated as ``decide`` does, and the
    queue and the reason are resolved the same way, so a test and a run agree:
    an outcome that holds the document comes with the reason its reviewer would
    read. Nothing is written: no review item, no history, no status object. The
    answer is about the table: whether a run reaches it (Review Routing on, the
    Default queue enabled, not a Test Studio document) is not part of the test.

    Raises:
        ConfigurationValidationError: when ``routing`` is given and a save would
            refuse it.
    """
    if routing is not None:
        from idp_common.config.routing_validation import validate_routing

        config = config.model_copy(update={"routing": routing})
        validate_routing(
            config, queue_lookup=production_queue_lookup(queue_definitions(store))
        )
    if s3 is None:
        import idp_common.s3 as s3_module

        s3 = s3_module
    table = routing_table(config)
    if table is None:
        # Not evaluated: a run lets the document continue.
        return RoutingTestResult(
            decision=CONTINUE, outcome_kind=KIND_NO_REVIEW, inputs="{}"
        )
    fallback = default_queue(store)
    fallback_id = fallback.id if fallback is not None else DEFAULT_QUEUE_ID
    # A document whose review was just completed is tested with that review's
    # result, as its run would read it.
    item = store.get_item(document.input_key) if store is not None else None
    finished = item is not None and item.state in (
        QueueItemState.FINALIZING.value,
        QueueItemState.COMPLETE.value,
    )
    reader = InputReader(
        document,
        config,
        mode,
        s3,
        MAX_WORKERS,
        review_result=_just_finished(item) if finished else None,
    )
    built = build_inputs(document, config, table, mode=mode, reader=reader)
    try:
        result = evaluate_table(table, built.values)
    except Exception as error:  # noqa: BLE001 — a table that cannot be evaluated
        _log_evaluation_failure(
            table, error, "routing_test_evaluation_failed", run=False
        )
        # A run places an unreviewed document in the Default queue.
        reason, reason_source = _reason_for(
            None,
            "",
            built.values,
            reader,
            config,
            fallback_reason=FALLBACK_EVALUATION_ERROR,
            count_fallback=False,
        )
        return RoutingTestResult(
            decision=HOLD,
            outcome_kind=KIND_QUEUE,
            outcome_queue=DEFAULT_QUEUE_ID,
            placed_queue=fallback_id,
            fallback_reason=FALLBACK_EVALUATION_ERROR,
            inputs=json.dumps(
                _bounded_inputs(
                    built.values, _expressions([r for r in table.rules if r.enabled])
                ),
                ensure_ascii=False,
            ),
            stale_references=list(built.stale),
            reason=reason,
            reason_source=reason_source,
        )
    rule = _rule(table, result.matched_rule_id)
    used = _expressions(
        [rule] if rule is not None else [r for r in table.rules if r.enabled]
    )
    outcome_kind = str(result.outputs.get(OUTPUT_OUTCOME) or "")
    holds = outcome_kind == KIND_QUEUE
    reruns = outcome_kind == KIND_RUN_FROM
    outcome_queue = str(result.outputs.get(OUTPUT_QUEUE) or "")
    placed, fallback_reason = None, ""
    reason: Optional[str] = None
    reason_source: Optional[str] = None
    if holds:
        if fallback is None:
            placed = fallback_id
        else:
            queue, fallback_reason = _placed_queue(store, outcome_queue, fallback)
            placed = queue.id
        reason, reason_source = _reason_for(
            rule,
            str(result.outputs.get(OUTPUT_REASON) or ""),
            built.values,
            reader,
            config,
            fallback_reason=fallback_reason,
            count_fallback=False,
        )
    return RoutingTestResult(
        decision=HOLD if holds else RERUN if reruns else CONTINUE,
        matched_rule_id=rule.id if rule is not None else None,
        rule_label=rule.label if rule is not None else None,
        outcome_kind=outcome_kind,
        start_at=str(result.outputs.get(OUTPUT_START_AT) or "") if reruns else None,
        profile=str(result.outputs.get(OUTPUT_PROFILE) or "") if reruns else None,
        overrides=(
            overrides_of(result.outputs.get(OUTPUT_OVERRIDES)) or None
            if reruns
            else None
        ),
        outcome_queue=(outcome_queue or DEFAULT_QUEUE_ID) if holds else None,
        placed_queue=placed,
        fallback_reason=fallback_reason,
        inputs=json.dumps(_bounded_inputs(built.values, used), ensure_ascii=False),
        # A placeholder can name a reference the conditions do not.
        stale_references=list(reader.stale),
        reason=reason,
        reason_source=reason_source,
    )


# The name says what the operation does. This keeps pytest from collecting it as
# a test case in a test module that imports it by name.
test_table.__test__ = False  # type: ignore[attr-defined]


def _just_finished(item: Optional[ReviewItemRecord]) -> Optional[ReviewResultEntry]:
    """The latest result of ``item`` when routing may read it (accepted, rerouted)."""
    latest, _ = latest_and_earlier(item)
    if latest is not None and latest.review_result in REVIEW_RESULT_CHOICES:
        return latest
    return None


def _done(
    decision: Literal["hold", "continue", "rejected", "rerun"],
    reason: str,
    *,
    queue: str = "",
    cycle_id: str = "",
    rule_id: str = "",
    reason_source: str = "",
    start_at: str = "",
    profile: str = "",
    overrides: Optional[Dict[str, Any]] = None,
    routed_by: Optional[RoutedBy] = None,
) -> RoutingDecision:
    # ``reason`` is why the decision was made (a ``REASON_*`` value) and
    # ``reason_source`` where the reviewer's reason came from. The reviewer's
    # reason itself is not logged: it can hold extracted values.
    # A rerun also names where and under which profile the document runs again,
    # and the keys of the settings it changes (not their values).
    rerun = (
        f" start_at={start_at} profile={profile or '-'}" if decision == RERUN else ""
    )
    if decision == RERUN and overrides:
        rerun += f" overrides={','.join(sorted(overrides))}"
    logger.info(
        "event=routing_decision decision=%s reason=%s rule=%s queue=%s "
        "reason_source=%s%s",
        decision,
        reason,
        rule_id or "-",
        queue or "-",
        reason_source or "-",
        rerun,
    )
    _metric("RoutingDecisions", [{"Name": "Decision", "Value": decision}])
    return RoutingDecision(
        decision=decision,
        reason=reason,
        queue=queue,
        cycle_id=cycle_id,
        rule_id=rule_id,
        start_at=start_at,
        profile=profile,
        overrides=dict(overrides or {}),
        routed_by=routed_by,
    )


def decide(
    document: Any,
    config: Any,
    *,
    mode: Literal["pipeline", "bda"],
    execution_arn: str,
    run_plan: Optional[Mapping[str, Any]],
    store: Any,
    s3: Any = None,
    document_service: Any = None,
    output_bucket: Optional[str] = None,
    now: Optional[datetime] = None,
    rerun_check: Optional[RerunCheck] = None,
    retry_engine_errors: bool = False,
) -> RoutingDecision:
    """Decide what the run does after policy rule validation.

    ``run_plan`` is the ``runPlan`` block of the execution input, or ``None``
    for a run that has none. ``rerun_check`` says whether the document can run
    again from a step under a profile (``RerunCheck``); without one a ``run_from``
    outcome is not checked here. ``retry_engine_errors`` says whether the state
    retries a ``TransientError`` this attempt raises (the handler reads it from the
    state's retry count); see the last paragraph.

    In this order:

    1. A document a Test Studio marker names (``TestSetId``, ``SubmissionSource``)
       continues (``test_studio``): it is never placed in a queue.
    2. A stack with no review table continues (``no_review_store``).
    3. The finalize run of a review that was removed or skipped continues, one
       that was rejected ends as rejected, and one that was completed continues
       when the run has no plan (it did not apply the review in a step of its
       own, so the document does not read as reviewed).
    4. With Review Routing off for the profile (``hitl.enabled``), the run
       continues (``hitl_off``).
    5. With the Default queue missing or disabled, the run continues
       (``default_queue_off``). A queue definition that could not be read for
       a transient cause raises ``TransientError`` instead, so the state
       retries.
    6. A document under a Test Studio run's folder continues (``test_studio``),
       read here rather than first so a document whose review is off costs no
       run-record read.
    7. The routing table is evaluated. ``no_review`` continues, withdrawing a
       live review a run of the same document left behind.
    7a. A ``run_from`` outcome answers ``rerun`` with the step, the profile and
       the overrides, and the record of the decision (``RoutedBy``), withdrawing
       a live review the same way: the run ends, and the run that follows routes
       the document again. ``run_from`` outcomes are skipped
       (``without_run_from``) on that run and on a run that keeps a person's edits
       or review (``skips_run_from``). An outcome ``rerun_check`` refuses places the document in the Default
       queue, with the refusal in its reason (``rerun_unavailable``).
    8. A queue outcome places the document: in the named queue, or in the Default
       queue when that one is missing or disabled. A document whose review was
       just completed can be placed again, up to
       ``routing.max_consecutive_placements`` placements in a row; above it the
       run continues. The placement records the reason the reviewer reads and
       the policy rules the document failed; neither is read for a document
       that is not placed.

    A table or a document that cannot be evaluated places an unreviewed document
    in the Default queue, and lets a document whose review was just completed
    continue. An engine that could not answer for a moment (``retry_later``: the
    call failed, or the engine's environment did) is the exception while
    ``retry_engine_errors`` is true: ``decide`` raises ``TransientError``, so the
    state retries, and writes nothing. On the last attempt, or for a refusal or a
    table that did not evaluate, it falls back as above.
    """
    if has_test_studio_marker(document):
        return _done(CONTINUE, REASON_TEST_STUDIO)
    if store is None:
        return _done(CONTINUE, REASON_NO_REVIEW_STORE)
    if s3 is None:
        import idp_common.s3 as s3_module

        s3 = s3_module
    now = now or datetime.now(timezone.utc)
    doc_key = document.input_key
    out_bucket = output_bucket or getattr(document, "output_bucket", None) or ""
    item: Optional[ReviewItemRecord] = store.get_item(doc_key)
    finalizing = _is_finalize_run(item, execution_arn)

    if finalizing and item is not None:
        if item.disposition in MACHINE_RESULT_DISPOSITIONS:
            # Removed from review or skipped: the document is not held again.
            return _done(CONTINUE, REASON_REVIEW_SKIPPED)
        if item.disposition != _COMPLETE:
            # A rejected review. A planned run starts at the rejected end and
            # never gets here; this is a finalize message that carried no plan.
            return _done(REJECTED, REASON_REVIEW_REJECTED)
        if not run_plan:
            return _done(CONTINUE, REASON_UNPLANNED_FINALIZE)

    if not review_routing_enabled(config):
        return _done(CONTINUE, REASON_HITL_OFF)
    # Strict: a queue definition that could not be read for a moment is retried,
    # not taken for a queue that is off.
    fallback_queue = default_queue(store, strict=True)
    if fallback_queue is None or not fallback_queue.enabled:
        return _done(CONTINUE, REASON_DEFAULT_QUEUE_OFF)
    # The run's folder last, so a document whose review is off never pays for the
    # run-record read.
    if is_test_studio_document(document):
        withdraw_test_run_item(
            item,
            store,
            s3=s3,
            output_bucket=out_bucket,
            document_service=document_service,
            now=now,
        )
        return _done(CONTINUE, REASON_TEST_STUDIO)

    table = routing_table(config)
    if table is None:
        return _done(CONTINUE, REASON_TABLE_OFF)
    if skips_run_from(run_plan, finalizing=finalizing):
        table = without_run_from(table)
    # One reader for the whole decision: what the table reads also serves the
    # reason's placeholders and the failed policy rules. On the run after a
    # completed review it also reads that review's result (accepted or rerouted).
    reader = InputReader(
        document,
        config,
        mode,
        s3,
        MAX_WORKERS,
        review_result=_just_finished(item) if finalizing else None,
    )
    values: Mapping[str, Any] = {}
    rule: Optional[RoutingRule] = None
    fallback_reason = ""
    reason_template = ""
    start_at = target = unavailable = ""
    overrides: Dict[str, Any] = {}
    try:
        values = build_inputs(document, config, table, mode=mode, reader=reader).values
        result = evaluate_table(table, values)
        rule = _rule(table, result.matched_rule_id)
        outcome_kind = result.outputs.get(OUTPUT_OUTCOME)
        outcome_queue = str(result.outputs.get(OUTPUT_QUEUE) or "")
        reason_template = str(result.outputs.get(OUTPUT_REASON) or "")
        start_at = str(result.outputs.get(OUTPUT_START_AT) or "")
        target = str(result.outputs.get(OUTPUT_PROFILE) or "")
        overrides = overrides_of(result.outputs.get(OUTPUT_OVERRIDES))
        if outcome_kind == KIND_OVERRIDE:
            # A save refuses it at this step, where only summarization is left;
            # a stored one is not followed, and a person looks at the document.
            raise RoutingTableError("an override outcome at the Review Routing step")
    except Exception as error:  # noqa: BLE001 — a table or a document it cannot read
        retrying = retry_engine_errors and _retry_later(error)
        _log_evaluation_failure(
            table, error, "routing_evaluation_failed", run=True, retrying=retrying
        )
        if retrying and isinstance(error, EngineError):
            raise _transient_engine_error(table, error) from None
        if finalizing and item is not None:
            # The review was just completed: do not hold the document for a
            # second one because the table could not be read.
            _history(
                store,
                item,
                "routing_evaluation_failed",
                {"table_id": table.id, "error": type(error).__name__},
                now,
            )
            return _done(CONTINUE, REASON_EVALUATION_ERROR)
        outcome_kind, outcome_queue = KIND_QUEUE, DEFAULT_QUEUE_ID
        fallback_reason = FALLBACK_EVALUATION_ERROR

    rule_id = rule.id if rule is not None else ""
    reason = REASON_RULE if rule is not None else REASON_DEFAULT_OUTCOME
    live = item is not None and item.state in {s.value for s in LIVE_ITEM_STATES}

    if outcome_kind == KIND_RUN_FROM:
        unavailable = _rerun_refusal(rerun_check, start_at, target, overrides)
        if unavailable:
            # The safe side, as for a table that cannot be evaluated: a person
            # looks at the document. The reason says why it is there. The table
            # was evaluated: its outcome was refused, which the log says apart
            # from an evaluation that failed. The refusal names profiles and
            # steps only, never a value the table read.
            logger.warning(
                "event=routing_rerun_refused table=%s rule=%s start_at=%s "
                "profile=%s overrides=%s; placing the document in the Default queue",
                table.id,
                rule_id or "-",
                start_at or "-",
                target or "-",
                ",".join(sorted(overrides)) or "-",
            )
            outcome_kind, outcome_queue = KIND_QUEUE, DEFAULT_QUEUE_ID
            fallback_reason = FALLBACK_RERUN_UNAVAILABLE
        else:
            if live and item is not None:
                _withdraw(
                    item, store, s3, out_bucket, document_service, _WITHDRAW_RERUN, now
                )
            used = (
                _expressions([rule])
                if rule is not None
                else _expressions([r for r in table.rules if r.enabled])
            )
            routed_by = RoutedBy(
                table_id=table.id,
                rule_id=rule_id,
                rule_label=rule.label if rule is not None else "",
                profile=getattr(document, "config_version", None) or "default",
                config_revision=getattr(document, "config_revision", None),
                inputs=_bounded_inputs(values, used),
                evaluated_at=_iso(now),
                start_at=start_at,
                to_profile=target or None,
                overrides=overrides or None,
            )
            return _done(
                RERUN,
                reason,
                rule_id=rule_id,
                start_at=start_at,
                profile=target,
                overrides=overrides,
                routed_by=routed_by,
            )

    if outcome_kind != KIND_QUEUE:
        if live and not finalizing and item is not None:
            _withdraw(
                item,
                store,
                s3,
                out_bucket,
                document_service,
                "superseded_no_review",
                now,
            )
        return _done(CONTINUE, reason, rule_id=rule_id)

    queue: QueueDefinition = fallback_queue
    if not fallback_reason:
        queue, fallback_reason = _placed_queue(store, outcome_queue, fallback_queue)

    # A retry of this execution's routing step finds the item it wrote: the
    # placement is the same one, not one more.
    retried = (
        item is not None
        and item.state == QueueItemState.HOLDING.value
        and item.phase1_execution_arn == execution_arn
    )
    # The review results the new cycle carries (D27): the finished review's on its
    # finalize run, the same ones on a retry, a send-back's; none otherwise.
    recorded = carried_results(
        item,
        finalizing=finalizing,
        retried=retried,
        run_kind=(run_plan or {}).get("kind"),
    )
    if retried and item is not None:
        placement_count = item.placement_count
        carried = item.carried_metering_json
    elif finalizing and item is not None:
        placement_count = item.placement_count + 1
        carried = item.phase1_metering_json
    else:
        placement_count, carried = 1, None

    limit = _max_placements(config)
    if placement_count > limit and item is not None:
        _history(
            store,
            item,
            "placement_limit_reached",
            {"limit": limit, "rule_id": rule_id, "queue": queue.id},
            now,
        )
        _metric("RoutingPlacementLimit")
        return _done(CONTINUE, REASON_PLACEMENT_LIMIT, rule_id=rule_id)

    # The document is placed. Only now is anything read for what the reviewer
    # sees: the values of the matched routing rule's placeholders, and the
    # summary of policy rule validation.
    review_reason, reason_source = _reason_for(
        rule,
        reason_template,
        values,
        reader,
        config,
        fallback_reason=fallback_reason,
        rerun_unavailable=unavailable,
    )
    failures, failure_count = _policy_failures(reader)

    used = (
        _expressions([rule])
        if rule is not None
        else _expressions([r for r in table.rules if r.enabled])
    )
    routed_by = RoutedBy(
        table_id=table.id,
        rule_id=rule_id,
        rule_label=rule.label if rule is not None else "",
        profile=getattr(document, "config_version", None) or "default",
        config_revision=getattr(document, "config_revision", None),
        outcome_queue=outcome_queue or DEFAULT_QUEUE_ID,
        placed_queue=queue.id,
        fallback_reason=fallback_reason,
        inputs=_bounded_inputs(values, used),
        evaluated_at=_iso(now),
        reason=review_reason,
        reason_template=reason_template,
        reason_source=reason_source,
        policy_failures=failures,
        policy_failure_count=failure_count,
        start_at=start_at if unavailable else None,
        to_profile=(target or None) if unavailable else None,
        overrides=(overrides or None) if unavailable else None,
    )
    placed = place_for_review(
        document,
        config,
        mode=mode,
        execution_arn=execution_arn,
        store=store,
        item=item,
        queue=queue,
        reasons=build_reasons(document, config, mode=mode),
        routed_by=routed_by,
        placement_count=placement_count,
        carried_metering_json=carried,
        previous_event="rerouted" if finalizing else "superseded",
        recorded_results=recorded,
        status_sequence=item.status_sequence if item is not None else 0,
        history_expires_after=row_history_ttl(doc_key),
        s3=s3,
        output_bucket=out_bucket,
        now=now,
    )
    return _done(
        HOLD,
        REASON_EVALUATION_ERROR
        if fallback_reason == FALLBACK_EVALUATION_ERROR
        else REASON_RERUN_UNAVAILABLE
        if unavailable
        else reason,
        queue=queue.id,
        cycle_id=placed.cycle_id or "",
        rule_id=rule_id,
        reason_source=reason_source,
    )


def _log_hook_decision(
    stage: str,
    table_id: str,
    decision: str,
    reason: str,
    rule_id: str,
    start_at: str = "",
    profile: str = "",
    overrides: Optional[Mapping[str, Any]] = None,
) -> None:
    """One ``routing_decision`` line and one ``RoutingDecisions`` count."""
    rerun = f" start_at={start_at} profile={profile}" if decision == RERUN else ""
    if overrides:
        # The keys only: the values stay in the record, the request and the
        # document.
        rerun += f" overrides={','.join(sorted(overrides))}"
    logger.info(
        "event=routing_decision stage=%s table=%s decision=%s reason=%s rule=%s%s",
        stage,
        table_id or "-",
        decision,
        reason,
        rule_id or "-",
        rerun,
    )
    _metric(
        "RoutingDecisions",
        [{"Name": "Decision", "Value": decision}, {"Name": "Stage", "Value": stage}],
    )


def _table_decided(
    stage: str,
    table_id: str,
    decision: Literal["continue", "rerun"],
    reason: str,
    rule_id: str,
    **rerun: Any,
) -> TableDecision:
    """What one table decided, logged and counted as its own decision.

    A ``continue`` with ``overrides`` is an ``override`` outcome: the table is
    credited with the keys it changed (``TableDecision.override_keys``).
    """
    _log_hook_decision(stage, table_id, decision, reason, rule_id, **rerun)
    changed = rerun.get("overrides") if decision == CONTINUE else None
    return TableDecision(
        table_id=table_id,
        decision=decision,
        reason=reason,
        rule_id=rule_id,
        override_keys=sorted(changed) if changed else None,
    )


def _done_at_hook(
    decision: Literal["continue", "rerun"],
    reason: str,
    *,
    stage: str,
    table_id: str = "",
    rule_id: str = "",
    start_at: str = "",
    profile: str = "",
    overrides: Optional[Dict[str, Any]] = None,
    routed_by: Optional[RoutedBy] = None,
    tables: Optional[List[TableDecision]] = None,
    override_records: Optional[List[RoutedBy]] = None,
) -> RoutingDecision:
    """The answer at a hook stage. With ``tables`` each was logged and counted as
    it decided; without, no table was evaluated, and this is the one decision."""
    if tables is None:
        _log_hook_decision(stage, table_id, decision, reason, rule_id)
    return RoutingDecision(
        decision=decision,
        reason=reason,
        rule_id=rule_id,
        start_at=start_at,
        profile=profile,
        overrides=dict(overrides or {}),
        stage=stage,
        table_id=table_id,
        tables=list(tables or []),
        routed_by=routed_by,
        override_records=list(override_records or []),
    )


def _hook_evaluation_failure(
    table: RoutingTable, stage: str, error: Exception
) -> Exception:
    """What a table at a hook point that could not be evaluated raises.

    ``RoutingTableError``, which stops the document, naming the kind of error and,
    when the table's engine could not answer (``EngineError``), the engine and the
    reason: such a failure is logged with ``cause=engine`` and counted in
    ``RoutingEngineErrors``, as at the Review Routing step. An engine that could not
    answer for a moment (``EngineError.retry_later``: the call failed, or the
    engine's environment did) raises ``TransientError`` instead, as the Review
    Routing step does (``_transient_engine_error``), so the dispatcher or the state
    tries again before the document stops, and so does a section result or a policy
    summary that could not be read for a cause that passes (``UnreadableInput``). No
    message of any other error is logged or kept: an engine's can quote a value the
    table read.
    """
    if isinstance(error, EngineError):
        logger.error(
            "event=routing_table_evaluation_failed cause=engine stage=%s table=%s "
            "engine=%s code=%s",
            stage,
            table.id,
            error.engine,
            error.code,
        )
        _metric(
            "RoutingEngineErrors",
            [
                {"Name": "Engine", "Value": error.engine},
                {"Name": "Code", "Value": error.code},
            ],
        )
        if _retry_later(error):
            return _transient_engine_error(table, error, stage=stage)
        return RoutingTableError(
            f"Routing table '{table.id}' at {stage} could not be evaluated (the "
            f"{error.engine} engine could not answer: {error.code})"
        )
    # The type only: the message can quote a value the table read.
    logger.error(
        "event=routing_table_evaluation_failed stage=%s table=%s error=%s",
        stage,
        table.id,
        type(error).__name__,
    )
    if isinstance(error, UnreadableInput):
        from idp_common.utils.transient_errors import (
            TransientError,
            is_transient_error,
        )

        if is_transient_error(error):
            return TransientError(
                RuntimeError(str(error)), where=f"routing table '{table.id}' at {stage}"
            )
        return RoutingTableError(
            f"Routing table '{table.id}' at {stage} could not be evaluated ({error})"
        )
    return RoutingTableError(
        f"Routing table '{table.id}' at {stage} could not be evaluated "
        f"({type(error).__name__})"
    )


#: The processing issue a table at a hook point that stopped the document leaves
#: on its tracking row (``record_table_failure``). The pipeline hooks dispatcher
#: writes one of the same shape for a failure it finds itself.
TABLE_FAILED_ISSUE = "routing_table_failed"


def record_table_failure(
    document_service: Any,
    object_key: str,
    error: Exception,
    *,
    stage: str,
    table_id: Optional[str] = None,
) -> None:
    """Keep why a table at a hook point stopped the document on its tracking row.

    The run ends as ``FAILED`` with the reason only in the execution's failure, so
    the row gets it as a document-level processing issue (``routing``, ``error``,
    ``routing_table_failed``), which the document's status and the web UI read.
    The message is the ``RoutingTableError``'s, which names no value the table
    read. One targeted write of the issue list and its count, so it races no
    whole-document write. Never raises: the document stops either way, and a write
    that failed is logged.
    """
    from idp_common.models import ProcessingIssue, serialize_issue_list

    try:
        row = document_service.get_document(object_key)
        if row is None:
            return
        row.processing_issues = [
            *(row.processing_issues or []),
            ProcessingIssue(
                stage="routing",
                severity="error",
                code=TABLE_FAILED_ISSUE,
                message=str(error),
                details={
                    "stage": stage,
                    **({"table_id": table_id} if table_id else {}),
                },
            ),
        ]
        document_service.update_review_attributes(
            object_key,
            {
                "ProcessingIssues": serialize_issue_list(row.processing_issues),
                "ProcessingIssueCount": row.processing_issue_count,
                "HasProcessingIssues": "true",
            },
        )
    except Exception:  # noqa: BLE001 — the document stops either way
        logger.warning(
            "event=routing_table_failure_unrecorded stage=%s table=%s",
            stage,
            table_id or "-",
            exc_info=True,
        )


def decide_at_hook(
    document: Any,
    config: Any,
    *,
    stage: str,
    table_id: Optional[str] = None,
    mode: Literal["pipeline", "bda"],
    execution_arn: str,
    run_plan: Optional[Mapping[str, Any]],
    hook_results: Optional[HookResults] = None,
    store: Any = None,
    s3: Any = None,
    document_service: Any = None,
    output_bucket: Optional[str] = None,
    now: Optional[datetime] = None,
    rerun_check: Optional[RerunCheck] = None,
) -> RoutingDecision:
    """Evaluate the tables of a hook stage: the run continues, or ends to run the
    document again (``rerun``).

    ``table_id`` names the one table to evaluate, as the dispatcher asks for each
    table among the Lambda hooks of its point. Without it every enabled table at
    ``stage`` is evaluated, in the order the section lists them, which is how the
    tables after the section map (``post_extraction``) run. ``hook_results`` is
    what the hooks before the table returned (``hook_result``).

    In this order:

    1. A Test Studio document continues (``test_studio``): Review Routing does
       not route it.
    2. With no enabled table there in the document's revision (or none with that
       id), the run continues (``no_table``).
    3. On a run that keeps a person's edits or review, or that already ran again,
       ``run_from`` outcomes are skipped (``skips_run_from``), as at the Review
       Routing step.
    4. The tables are evaluated in turn, each with its own engine. The first
       whose outcome is ``run_from`` decides: ``rerun_check`` is asked with its
       step, profile and overrides, a live review an earlier run left behind is
       withdrawn, and the answer carries the overrides and the routing record
       (``RoutedBy``). The run that follows starts with that outcome's overrides
       alone: what an ``override`` outcome changed in this run does not carry
       over. When none does, the run continues. Each table evaluated is logged
       and counted as a decision of its own and listed in ``tables``; with
       several and no ``rerun``, the answer names no table and its reason is
       ``rule`` when any table's rule matched.
    5. An ``override`` outcome's settings are checked as a save checks them,
       from the first step still to run after ``stage``, and merged over the
       ones before it, key by key; its entry in ``tables`` names the keys it
       changed (``override_keys``). When no table answers ``run_from``, they are
       merged over the document's ``config_overrides`` (the run plan's, and those
       of tables at earlier points), checked against the configuration as a
       whole, and set on the document; the answer is ``continue``, with them and
       a routing record of each outcome. The caller saves the document for the
       next state.

    Raises:
        RoutingTableError: a table could not be evaluated, a result it needs could
            not be read, its outcome names a review queue, ``rerun_check`` refuses
            the step and the profile, or an ``override`` outcome's settings do not
            apply. The message names no value the table read. The last three raise
            ``RoutingOutcomeRefused``, a subclass.
        TransientError: the engine or a read failed for a cause that passes; the
            caller tries again.
    """
    if is_test_studio_document(document):
        return _done_at_hook(
            CONTINUE, REASON_TEST_STUDIO, stage=stage, table_id=table_id or ""
        )
    tables = hook_tables(config, stage)
    if table_id is not None:
        tables = [table for table in tables if table.id == table_id]
    if not tables:
        # The dispatcher picks the tables from the revision this function loads,
        # so this is a table `default` lost between the two reads, or a caller
        # that named a table the revision does not have.
        logger.warning(
            "event=routing_table_not_in_revision stage=%s table=%s",
            stage,
            table_id or "-",
        )
        return _done_at_hook(
            CONTINUE, REASON_NO_TABLE, stage=stage, table_id=table_id or ""
        )
    if s3 is None:
        import idp_common.s3 as s3_module

        s3 = s3_module
    now = now or datetime.now(timezone.utc)
    item: Optional[ReviewItemRecord] = (
        store.get_item(document.input_key) if store is not None else None
    )
    skip_run_from = skips_run_from(
        run_plan, finalizing=_is_finalize_run(item, execution_arn)
    )
    reader = InputReader(
        document,
        config,
        mode,
        s3,
        MAX_WORKERS,
        hook_results=hook_results,
        strict=True,
    )
    decided: List[TableDecision] = []
    changed: Dict[str, Any] = {}
    records: List[RoutedBy] = []
    for table in tables:
        evaluated = without_run_from(table) if skip_run_from else table
        try:
            values = build_inputs(
                document, config, evaluated, mode=mode, reader=reader
            ).values
            result = evaluate_table(evaluated, values)
        except Exception as error:  # noqa: BLE001 — fails closed, below
            raise _hook_evaluation_failure(table, stage, error) from None
        rule = _rule(evaluated, result.matched_rule_id)
        rule_id = rule.id if rule is not None else ""
        reason = REASON_RULE if rule is not None else REASON_DEFAULT_OUTCOME
        outcome_kind = result.outputs.get(OUTPUT_OUTCOME)
        if outcome_kind == KIND_QUEUE:
            # A save refuses it; a stored one is not followed.
            raise RoutingOutcomeRefused(
                f"Routing table '{table.id}' at {stage} sends the document to a "
                f"review queue, which only the Review Routing step can do"
            )
        if outcome_kind == KIND_OVERRIDE:
            changes = _override_changes(
                table, stage, result.outputs.get(OUTPUT_OVERRIDES)
            )
            changed = merged(changed, changes)
            used = (
                _expressions([rule])
                if rule is not None
                else _expressions([r for r in evaluated.rules if r.enabled])
            )
            records.append(
                RoutedBy(
                    table_id=table.id,
                    rule_id=rule_id,
                    rule_label=rule.label if rule is not None else "",
                    profile=getattr(document, "config_version", None) or "default",
                    config_revision=getattr(document, "config_revision", None),
                    inputs=_bounded_inputs(values, used),
                    evaluated_at=_iso(now),
                    overrides=changes,
                    stage=stage,
                )
            )
            decided.append(
                _table_decided(
                    stage, table.id, CONTINUE, reason, rule_id, overrides=changes
                )
            )
            continue
        if outcome_kind != KIND_RUN_FROM:
            decided.append(_table_decided(stage, table.id, CONTINUE, reason, rule_id))
            continue
        start_at = str(result.outputs.get(OUTPUT_START_AT) or "")
        target = str(result.outputs.get(OUTPUT_PROFILE) or "")
        try:
            overrides = overrides_of(result.outputs.get(OUTPUT_OVERRIDES))
        except ValueError as error:
            raise _hook_evaluation_failure(table, stage, error) from None
        refusal = _rerun_refusal(rerun_check, start_at, target, overrides)
        if refusal:
            logger.error(
                "event=routing_table_rerun_refused stage=%s table=%s rule=%s "
                "start_at=%s profile=%s overrides=%s",
                stage,
                table.id,
                rule_id or "-",
                start_at,
                target or "-",
                ",".join(sorted(overrides)) or "-",
            )
            under = f"under the profile '{target}'" if target else "under its profile"
            raise RoutingOutcomeRefused(
                f"Routing table '{table.id}' at {stage} runs the document again "
                f"from {start_at or '-'} {under}"
                f"{' with overrides' if overrides else ''}, and it cannot: "
                f"{refusal}"
            )
        if (
            item is not None
            and store is not None
            and item.state in {state.value for state in LIVE_ITEM_STATES}
        ):
            out_bucket = output_bucket or getattr(document, "output_bucket", "") or ""
            _withdraw(
                item, store, s3, out_bucket, document_service, _WITHDRAW_RERUN, now
            )
        used = (
            _expressions([rule])
            if rule is not None
            else _expressions([r for r in evaluated.rules if r.enabled])
        )
        routed_by = RoutedBy(
            table_id=table.id,
            rule_id=rule_id,
            rule_label=rule.label if rule is not None else "",
            profile=getattr(document, "config_version", None) or "default",
            config_revision=getattr(document, "config_revision", None),
            inputs=_bounded_inputs(values, used),
            evaluated_at=_iso(now),
            start_at=start_at,
            to_profile=target or None,
            overrides=overrides or None,
            stage=stage,
        )
        decided.append(
            _table_decided(
                stage,
                table.id,
                RERUN,
                reason,
                rule_id,
                start_at=start_at,
                profile=target,
                overrides=overrides,
            )
        )
        return _done_at_hook(
            RERUN,
            reason,
            stage=stage,
            table_id=table.id,
            rule_id=rule_id,
            start_at=start_at,
            profile=target,
            overrides=overrides,
            routed_by=routed_by,
            tables=decided,
        )
    if changed:
        _apply_in_run(document, config, changed, stage=stage, tables=records)
    if len(decided) == 1:
        (only,) = decided
        return _done_at_hook(
            CONTINUE,
            only.reason,
            stage=stage,
            table_id=only.table_id,
            rule_id=only.rule_id,
            overrides=changed,
            tables=decided,
            override_records=records,
        )
    # Several tables and none ran the document again: no one of them decided, so
    # the answer names none, and each one's decision is in ``tables``.
    matched = any(entry.reason == REASON_RULE for entry in decided)
    return _done_at_hook(
        CONTINUE,
        REASON_RULE if matched else REASON_DEFAULT_OUTCOME,
        stage=stage,
        overrides=changed,
        tables=decided,
        override_records=records,
    )


def _override_changes(table: RoutingTable, stage: str, output: Any) -> Dict[str, Any]:
    """The settings an ``override`` outcome of ``table`` changes, checked.

    The check a save makes (``run_overrides.override_problem``), from the first
    step still to run after ``stage``, without the stack's model list.

    Raises:
        RoutingTableError: the output is not overrides. The message names no
            value.
        RoutingOutcomeRefused: they name none, or they do not apply at
            ``stage``. The message names keys, never values.
    """
    from idp_common.config.run_overrides import key_names, override_problem

    try:
        changes = overrides_of(output)
    except ValueError as error:
        raise _hook_evaluation_failure(table, stage, error) from None
    problem = (
        override_problem(changes, override_start(stage), stage=stage)
        if changes
        else "the outcome names no setting to change"
    )
    if problem:
        logger.error(
            "event=routing_table_override_refused stage=%s table=%s overrides=%s",
            stage,
            table.id,
            key_names(changes),
        )
        raise RoutingOutcomeRefused(
            f"Routing table '{table.id}' at {stage} overrides settings, and it "
            f"cannot: {problem}"
        )
    return changes


def _apply_in_run(
    document: Any,
    config: Any,
    changed: Mapping[str, Any],
    *,
    stage: str,
    tables: List[RoutedBy],
) -> None:
    """Set ``changed`` on the document, over its ``config_overrides``, key by key.

    The configuration with all of them applied is validated first, as the step
    Lambdas' loader will apply them (``run_overrides.apply_overrides``), so a
    document never goes on with settings its next step cannot load.

    Raises:
        RoutingOutcomeRefused: the overrides do not apply to the configuration.
            The message names the keys and the fields, not the values.
    """
    from idp_common.config.configuration_manager import ConfigurationValidationError
    from idp_common.config.run_overrides import apply_overrides, key_names

    total = merged(getattr(document, "config_overrides", None), changed)
    try:
        apply_overrides(config, total)
    except Exception as error:  # noqa: BLE001 — fails closed, below
        logger.error(
            "event=routing_table_override_refused stage=%s overrides=%s error=%s",
            stage,
            key_names(changed),
            type(error).__name__,
        )
        # Its message names keys and fields only; another error's is not kept.
        why = (
            str(error)
            if isinstance(error, ConfigurationValidationError)
            else type(error).__name__
        )
        named = ", ".join(f"'{record.table_id}'" for record in tables)
        raise RoutingOutcomeRefused(
            f"Routing tables {named} at {stage} override settings that do not "
            f"apply to the configuration: {why}"
            if len(tables) > 1
            else f"Routing table {named} at {stage} overrides settings that do "
            f"not apply to the configuration: {why}"
        ) from None
    document.config_overrides = total


def override_history_entries(
    document: Any, decision: RoutingDecision, *, execution_arn: str
) -> List[Any]:
    """The document history entries of the ``override`` outcomes in ``decision``.

    One ``overridden_by_routing`` entry per outcome, with the stage, the table,
    the routing rule, the keys it changed and its routing record (which holds the
    values it read and set, as ``rerun_by_routing`` does). Keyed on the execution
    and the table, so each outcome of a run is one entry.

    The entry has no run id. A run's id (``document_versions.build_run_id``) is
    built from the time the run ends, so it does not exist while the run goes on;
    the entry reads as a ``run_finished`` of a run that did not succeed does, with
    no run, and the execution is in its ``source_id``.
    """
    from idp_common.document_history import DocumentHistoryEntry

    entries = []
    for record in decision.override_records:
        details = {
            "stage": record.stage,
            "table_id": record.table_id,
            "rule_id": record.rule_id,
            "rule_label": record.rule_label or None,
            "override_keys": sorted(record.overrides or {}),
            "routed_by": record.model_dump(mode="json", exclude_none=True),
        }
        entries.append(
            DocumentHistoryEntry.new(
                document.input_key,
                HISTORY_OVERRIDE_EVENT,
                source="run",
                source_id=f"{execution_arn}/{record.stage}/{record.table_id}",
                details={k: v for k, v in details.items() if v is not None},
            )
        )
    return entries


def _retry_later(error: Exception) -> bool:
    """Whether ``error`` is an engine that could not answer for a moment."""
    return isinstance(error, EngineError) and error.retry_later


def _transient_engine_error(
    table: RoutingTable, error: EngineError, *, stage: Optional[str] = None
) -> Exception:
    """What ``decide``, and ``decide_at_hook`` at ``stage``, raise for the state or
    the dispatcher to retry an engine that could not answer.

    Its message names the engine and the code only. Step Functions records the
    message in the execution's history, and the engine's own text can quote a value
    the table read, so the ``EngineError`` is not its cause either.
    """
    from idp_common.utils.transient_errors import TransientError

    where = f"routing table '{table.id}'" + (f" at {stage}" if stage else "")
    return TransientError(
        RuntimeError(f"the {error.engine} engine could not answer ({error.code})"),
        where=where,
    )


def _rerun_refusal(
    check: Optional[RerunCheck],
    start_at: str,
    profile: str,
    overrides: Mapping[str, Any],
) -> str:
    """Why the document cannot run again from ``start_at`` under ``profile`` with
    ``overrides``.

    ``""`` when it can, or when there is no check. A check that raises is
    re-raised: a refusal is a decision, and a read that failed for a moment is
    retried by the state.
    """
    if not start_at or not (profile or overrides):
        return "the outcome names no step, or neither a profile nor overrides."
    if check is None:
        return ""
    return check(start_at, profile, overrides)
