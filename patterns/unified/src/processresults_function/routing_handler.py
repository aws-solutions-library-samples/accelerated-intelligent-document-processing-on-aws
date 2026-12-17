# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The routing step: where a document goes after policy rule validation.

A thin handler over ``idp_common.review_queues.routing_step.decide``. It answers
``hold`` (the document was placed in a review queue), ``continue``, ``rejected``
or ``rerun`` (a routing rule runs the document again from a step under another
profile), which the state machine's ``CheckRoutingDecision`` reads.

Event: ``{execution_arn, document, execution_input}``.
Returns: ``{document, decision, reason, queue, cycle_id, rule_id}``, and for
``rerun`` also ``rerun: {start_at, profile, run_kind, token, record}``, which the
state machine puts in the execution output for the workflow tracker
(``idp_common.run_plan.routing_rerun``). The routing record of a rerun holds the
values the routing rule read, so it goes onto the document's tracking row, not
into the answer: nothing in the answer is a value read from the document. When the
run's overrides turn summarization off (``summarization.enabled: false``), the
answer also has ``skip_summarization: true``, and ``CheckSummarizationSkipped``
skips the step as it skips one a run plan skips.

**At a hook point.** An event with ``hook_stage`` evaluates the tables of that
stage instead (``routing_step.decide_at_hook``). The pipeline-hooks dispatcher
sends one for each table it runs among a point's Lambda hooks, with
``table_id`` and ``hook_results`` (what the hooks before the table returned),
and the state after the section map sends one for the ``post_extraction``
tables, with the run's ``$.HookResults``. It answers
``{decision, reason, rule_id, table_id, stage}``: ``continue``, or ``rerun`` with
``rerun`` and ``document`` as above. A ``continue`` whose ``override`` outcomes
changed the settings of later steps also carries ``document``, saved with them
(``config_overrides``), and ``override_keys``, their keys without values; the
document history gets an ``overridden_by_routing`` entry for each outcome. A table
that cannot be evaluated raises, which stops the document.
"""

import json
import logging
import os
import time

from idp_common import utils
from idp_common.config import get_config
from idp_common.config.run_overrides import skips_summarization
from idp_common.docs_service import create_document_service
from idp_common.document_history import history_store_from_env
from idp_common.models import Document
from idp_common.review_queues.hook_results import HookResults
from idp_common.review_queues.routing_step import (
    CONTINUE,
    RERUN,
    decide,
    decide_at_hook,
    override_history_entries,
)
from idp_common.review_queues.store import create_review_store
from idp_common.run_plan.routing_rerun import (
    OUTPUT_KEY,
    request_for,
    rerun_check,
    store_record,
)
from idp_common.utils.transient_errors import raise_if_transient

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

# Review queues (idp_common.review_queues): None when HITL_TABLE_NAME is unset
# (headless), which keeps every profile on the legacy HITL flow.
_REVIEW_STORE = create_review_store()

# The document history (``overridden_by_routing``): None when neither
# DOCUMENT_HISTORY_TABLE nor TRACKING_TABLE is set, which records nothing.
_HISTORY_STORE = history_store_from_env()

#: The name this step's Lambda usage is metered under.
METERING_CONTEXT = "Routing"


def processing_mode(execution_input):
    """The mode the run takes: the plan's, else the one the run started with."""
    run_plan = execution_input.get("runPlan") or {}
    if run_plan.get("mode") in ("pipeline", "bda"):
        return run_plan["mode"]
    wrapper = execution_input.get("document") or {}
    # `use_bda` first: the field CheckProcessingMode reads in this release.
    flag = wrapper.get("use_bda", wrapper.get("use_aws_blueprints"))
    return "bda" if flag is True else "pipeline"


def _rerun_check(document):
    """``check(start_at, profile, overrides)`` for a run_from outcome, built on
    first use."""
    built = {}

    def check(start_at, profile, overrides=None):
        if "check" not in built:
            from idp_common.config.configuration_manager import ConfigurationManager

            built["check"] = rerun_check(document, ConfigurationManager())
        return built["check"](start_at, profile, overrides)

    return check


def _loggable(response):
    """The answer as it is logged: overrides by key, without values.

    A rerun's, and those an inline document carries (``config_overrides``): a
    compressed document is a reference that carries none.
    """
    logged = dict(response)
    rerun = logged.get(OUTPUT_KEY)
    if isinstance(rerun, dict) and rerun.get("overrides"):
        logged[OUTPUT_KEY] = {**rerun, "overrides": sorted(rerun["overrides"])}
    doc = logged.get("document")
    if isinstance(doc, dict) and isinstance(doc.get("config_overrides"), dict):
        logged["document"] = {
            **doc,
            "config_overrides": sorted(doc["config_overrides"]),
        }
    return logged


def handler(event, context):
    """Decide what the run does next. See ``_handle``.

    A transient cause is re-raised under the name the state's retrier lists, so
    the state retries; anything else fails the run, which can be restarted.
    """
    try:
        return _handle(event, context)
    except Exception as e:
        raise_if_transient(e, where="review routing")
        logger.error("Review routing failed", exc_info=True)
        raise


def _handle(event, context):
    if event.get("hook_stage"):
        return _handle_at_hook(event, context)
    start_time = time.time()
    working_bucket = os.environ.get("WORKING_BUCKET")
    document = Document.load_document(event.get("document", {}), working_bucket, logger)

    # The configuration at the revision the document is pinned to.
    config = get_config(
        as_model=True,
        version=getattr(document, "config_version", None),
        revision=getattr(document, "config_revision", None),
    )
    # Absent on a run that started before the state machine passed it.
    execution_input = event.get("execution_input") or {}
    run_plan = execution_input.get("runPlan")

    execution_arn = event.get("execution_arn", "")
    documents = create_document_service()
    decision = decide(
        document,
        config,
        mode=processing_mode(execution_input),
        execution_arn=execution_arn,
        run_plan=run_plan,
        store=_REVIEW_STORE,
        document_service=documents,
        output_bucket=document.output_bucket or os.environ.get("OUTPUT_BUCKET"),
        rerun_check=_rerun_check(document),
    )

    try:
        document.metering = utils.merge_metering_data(
            document.metering,
            utils.calculate_lambda_metering(METERING_CONTEXT, context, start_time),
        )
    except Exception as e:
        logger.warning(f"Failed to add Lambda metering for routing: {str(e)}")

    response = {
        "document": document.serialize_document(working_bucket, "routing", logger),
        "decision": decision.decision,
        "reason": decision.reason,
        "queue": decision.queue,
        "cycle_id": decision.cycle_id,
        "rule_id": decision.rule_id,
    }
    if skips_summarization(getattr(document, "config_overrides", None)):
        # The run's settings turn summarization off, from its plan or from an
        # override outcome at a hook point.
        response["skip_summarization"] = True
    if decision.decision == RERUN:
        request = request_for(
            decision.start_at, decision.profile, execution_arn, decision.overrides
        )
        # The routing record holds the values the routing rule read, which can
        # be extracted values: it is kept on the tracking row, where the
        # document's access rules apply, and the execution carries only where
        # it is. A failed write raises, and the state retries.
        store_record(
            documents,
            document.input_key,
            request.token,
            decision.routed_by.model_dump(mode="json", exclude_none=True)
            if decision.routed_by is not None
            else {},
        )
        response[OUTPUT_KEY] = request.model_dump(mode="json")
    logger.info(f"Response: {json.dumps(_loggable(response), default=str)}")
    return response


def _handle_at_hook(event, context):
    """Evaluate the tables of a hook stage. See the module docstring."""
    start_time = time.time()
    working_bucket = os.environ.get("WORKING_BUCKET")
    document = Document.load_document(event.get("document", {}), working_bucket, logger)
    config = get_config(
        as_model=True,
        version=getattr(document, "config_version", None),
        revision=getattr(document, "config_revision", None),
    )
    execution_input = event.get("execution_input") or {}
    execution_arn = event.get("execution_arn", "")
    documents = create_document_service()
    decision = decide_at_hook(
        document,
        config,
        stage=event["hook_stage"],
        table_id=event.get("table_id"),
        mode=processing_mode(execution_input),
        execution_arn=execution_arn,
        run_plan=execution_input.get("runPlan"),
        hook_results=HookResults.from_event(event.get("hook_results")),
        store=_REVIEW_STORE,
        document_service=documents,
        output_bucket=document.output_bucket or os.environ.get("OUTPUT_BUCKET"),
        rerun_check=_rerun_check(document),
    )
    response = {
        "decision": decision.decision,
        "reason": decision.reason,
        "rule_id": decision.rule_id,
        "table_id": decision.table_id,
        "stage": decision.stage,
    }
    if decision.decision == RERUN:
        # The run ends here: the document goes to the workflow tracker with this
        # step's usage, as it does from the Review Routing step.
        try:
            document.metering = utils.merge_metering_data(
                document.metering,
                utils.calculate_lambda_metering(METERING_CONTEXT, context, start_time),
            )
        except Exception as e:
            logger.warning(f"Failed to add Lambda metering for routing: {str(e)}")
        request = request_for(
            decision.start_at, decision.profile, execution_arn, decision.overrides
        )
        store_record(
            documents,
            document.input_key,
            request.token,
            decision.routed_by.model_dump(mode="json", exclude_none=True)
            if decision.routed_by is not None
            else {},
        )
        response[OUTPUT_KEY] = request.model_dump(mode="json")
        response["document"] = document.serialize_document(
            working_bucket, "routing", logger
        )
    elif decision.decision == CONTINUE and decision.overrides:
        # An override outcome changed the settings of the steps still to run:
        # the next state takes this document, which carries them. The answer
        # names their keys; the values stay in the document.
        response["document"] = document.serialize_document(
            working_bucket, "routing", logger
        )
        response["override_keys"] = sorted(decision.overrides)
        if _HISTORY_STORE is not None:
            for entry in override_history_entries(
                document, decision, execution_arn=execution_arn
            ):
                _HISTORY_STORE.record(entry)
    logger.info(f"Response: {json.dumps(_loggable(response), default=str)}")
    return response
