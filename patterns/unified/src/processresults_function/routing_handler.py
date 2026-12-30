# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The routing step: where a document goes after policy rule validation.

A thin handler over ``idp_common.review_queues.routing_step.decide``. It answers
``hold`` (the document was placed in a review queue), ``continue``, ``rejected``
or ``rerun`` (a routing rule runs the document again from a step under another
profile), which the state machine's ``CheckRoutingDecision`` reads.

Event: ``{execution_arn, document, execution_input, retry_count,
transient_retry_limit}``. The last two are the state's ``$$.State.RetryCount`` and
how many retries an engine that cannot answer is given, which is no more than the
``MaxAttempts`` of the state's ``TransientError`` retrier: while the first is below
the second, a routing table whose engine could not answer for a moment raises
``TransientError`` for the state to retry (``engine_retries_left``).
Returns: ``{document, decision, reason, queue, cycle_id, rule_id}``, and for
``rerun`` also ``rerun: {start_at, profile, run_kind, token, record}``, which the
state machine puts in the execution output for the workflow tracker
(``idp_common.run_plan.routing_rerun``). The routing record of a rerun holds the
values the routing rule read, so it goes onto the document's tracking row, not
into the answer: nothing in the answer is a value read from the document.
"""

import json
import logging
import os
import time

from idp_common import utils
from idp_common.config import get_config
from idp_common.docs_service import create_document_service
from idp_common.models import Document
from idp_common.review_queues.routing_step import RERUN, decide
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


def engine_retries_left(event):
    """Whether the state retries a ``TransientError`` this attempt raises.

    ``retry_count`` is ``$$.State.RetryCount``, the retries the state has made in
    all, and ``transient_retry_limit`` how many of them an engine may use. A retry for another cause counts too, so this can say no a
    little early, never late. Either missing (a direct invoke, a run that started
    before the state passed them) says no, and the step falls back as it did.
    """
    count = event.get("retry_count")
    limit = event.get("transient_retry_limit")
    return (
        isinstance(count, int)
        and isinstance(limit, int)
        and not isinstance(count, bool)
        and not isinstance(limit, bool)
        and count < limit
    )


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
    """The answer as it is logged: a rerun's overrides by key, without values."""
    rerun = response.get(OUTPUT_KEY)
    if not isinstance(rerun, dict) or not rerun.get("overrides"):
        return response
    return {**response, OUTPUT_KEY: {**rerun, "overrides": sorted(rerun["overrides"])}}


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
        retry_engine_errors=engine_retries_left(event),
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
