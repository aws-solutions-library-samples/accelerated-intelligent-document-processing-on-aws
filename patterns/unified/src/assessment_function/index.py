# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import concurrent.futures
import contextvars
import copy
import json
import logging
import os
import threading
import time

from aws_xray_sdk.core import patch_all, xray_recorder

from idp_common import assessment, get_config, s3

# #1006: a section that comes back without confidence scores must leave the same
# trace whether the confidence pass failed deterministically (#901, the degrade
# below) or never ran at all (the skip paths inside AssessmentService). Both live
# in one module so the alarm on AssessmentConfidenceUnavailable cannot see one
# cause and miss the other.
from idp_common.assessment.degradation import (
    AssessmentTimedOut,
    degrade_section_to_no_confidence,
    record_no_confidence_in_result,
)
from idp_common.decision_model import DecisionModelError
from idp_common.docs_service import create_document_service
from idp_common.lambda_deadline import lambda_deadline_scope, set_lambda_deadline_epoch
from idp_common.models import Document, Status
from idp_common.utils import (
    calculate_lambda_metering,
    failure_metering,
    merge_metering_data,
)
from idp_common.utils.transient_errors import (
    TransientError,
    is_transient_error,
    raise_if_transient,
)

patch_all()


# Custom exception for throttling scenarios
class ThrottlingException(Exception):
    """Exception raised when throttling is detected in document processing results"""

    pass


# Throttling detection constants
THROTTLING_KEYWORDS = [
    "throttlingexception",
    "provisionedthroughputexceededexception",
    "servicequotaexceededexception",
    "toomanyrequestsexception",
    "requestlimitexceeded",
    "too many tokens",
    "please wait before trying again",
    "reached max retries",
]

THROTTLING_EXCEPTIONS = [
    "ThrottlingException",
    "ProvisionedThroughputExceededException",
    "ServiceQuotaExceededException",
    "TooManyRequestsException",
    "RequestLimitExceeded",
]

#: Seconds of the invocation the handler keeps back from the confidence pass
#: (#2568). The pass is given ``deadline - _HARD_STOP_RESERVE_SECONDS`` as its
#: deadline, and the handler stops waiting for it at that same moment and degrades
#: the section instead. The pass's dispatch guard (``idp_common.assessment.batching``)
#: only decides whether a model call may START; a call or a wave already in flight
#: can run past it, and a Lambda killed on its timeout raises nothing, so neither
#: the #901 degrade below nor the pass's partial scores survive it. This reserve is
#: what the handler keeps for the degrade itself: rewriting the section's extraction
#: result, the DynamoDB section write and the response.
#:
#: Giving the pass the shortened deadline, rather than the function's, is what
#: keeps partial scores in the common case: a pass that stops on its own guard
#: finishes, with its reserve, before the hard stop. And once the hard stop has
#: passed, the deadline the pass and the Bedrock retry ladders read is in the past,
#: so in this invocation the abandoned pass refuses every further dispatch and
#: every retry. What it can still do is finish calls already in flight, and start
#: a decision-model request already queued in that path's pool, whose first
#: attempt is not deadline-checked.
_HARD_STOP_RESERVE_SECONDS = 45.0


def _run_pass_with_hard_stop(assessment_service, document, section_id, pass_deadline):
    """Run the confidence pass, but stop waiting for it at ``pass_deadline``.

    ``pass_deadline`` is the function's deadline less ``_HARD_STOP_RESERVE_SECONDS``,
    and it is also the deadline the pass itself is given. With no known deadline (a
    local run) the pass runs inline, as it always did. Otherwise it runs on one
    worker thread and the handler waits until ``pass_deadline``. A pass still running then
    is abandoned: ``abandon_event`` is set, which stops it rewriting the extraction
    result if it does finish later, and :class:`AssessmentTimedOut` is raised for
    the caller to degrade the section.

    An error raised BY the pass is re-raised unchanged, including a builtin
    ``TimeoutError`` (a socket timeout is one), which is why completion is read from
    ``wait`` rather than from catching a timeout around ``result()``:
    ``concurrent.futures.TimeoutError`` is that same builtin since Python 3.11, so
    catching it would mistake the pass's own read timeout for the hard stop.

    ⚠️ What an abandoned pass does after the invocation ends is NOT bounded here.
    The Lambda freezes the container when the handler returns, and a pass thread
    still blocked on a model call resumes in the next warm invocation. Its own
    thread was started in a copy of this context, so it keeps this invocation's
    (expired) deadline; but the worker threads it starts (the fan-out's waves, the
    decision model's request pool) read the process-wide value, which the next
    invocation overwrites with its own. A call failing there can be retried
    against the next invocation's budget. Nothing it produces is written: the
    ``abandon_event`` check stops the extraction result being rewritten.
    """
    if pass_deadline is None:
        return assessment_service.process_document_section(
            document, section_id, deadline_epoch=None
        )
    abandon_event = threading.Event()
    pool = concurrent.futures.ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="assessment-pass"
    )
    try:
        future = pool.submit(
            contextvars.copy_context().run,
            assessment_service.process_document_section,
            document,
            section_id,
            deadline_epoch=pass_deadline,
            abandon_event=abandon_event,
        )
        wait_seconds = max(0.0, pass_deadline - time.time())
        done, _ = concurrent.futures.wait([future], timeout=wait_seconds)
        if not done:
            abandon_event.set()
            raise AssessmentTimedOut(
                f"The confidence pass for section {section_id} was still running "
                f"{_HARD_STOP_RESERVE_SECONDS:.0f}s before the Assessment "
                "function's timeout, so the handler stopped waiting for it."
            )
        return future.result()
    finally:
        # Never wait here: a worker still running must not hold the invocation.
        pool.shutdown(wait=False, cancel_futures=True)


def _degrade(document, section_id, error):
    """#901: keep the extraction, record the section as having no confidence."""
    # A call that failed after Bedrock billed it (a reply withheld by stop
    # reason) carries that usage on the exception.
    document.metering = merge_metering_data(document.metering, failure_metering(error))
    issue = degrade_section_to_no_confidence(document, section_id, error)
    logger.warning(f"Recorded assessment ProcessingIssue: {issue.code}")
    # And in the section's extraction result, which the Processing Report
    # reads: extraction wrote it before this pass, so it still shows a
    # Confidence stage as if the pass had scored the section. Best effort.
    degraded = next(
        (s for s in document.sections if s.section_id == section_id),
        None,
    )
    record_no_confidence_in_result(
        degraded.extraction_result_uri if degraded else None, issue
    )
    return document


def _timeout_error_from_state(event):
    """The ``AssessmentTimedOut`` for a RecordAssessmentTimeoutStep invocation.

    The state passes the error AssessmentStep's Catch filed, ``{Error, Cause}``.
    The cause is truncated: it is Step Functions' text and is recorded on the
    section as part of the issue's root cause.
    """
    caught = event.get("timeout_error") or {}
    name = str(caught.get("Error") or "an unknown error")
    cause = str(caught.get("Cause") or "")[:300]
    return AssessmentTimedOut(
        (
            "The previous Assessment function invocation for this section ended "
            f"with {name} before its confidence pass finished, and is not "
            f"retried. {cause}"
        ).strip()
    )


# Configuration will be loaded in handler function

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
logging.getLogger("idp_common.bedrock.client").setLevel(
    os.environ.get("BEDROCK_LOG_LEVEL", os.environ.get("LOG_LEVEL", "INFO"))
)


def is_throttling_exception(exception):
    """
    Check if an exception is related to throttling.

    Args:
        exception: The exception to check

    Returns:
        bool: True if the exception is throttling-related, False otherwise
    """
    from botocore.exceptions import ClientError

    # A decision-model failure carries its client's own retry verdict, which
    # is_transient_error reads. Its message is the decider's error text, which can
    # hold a throttling keyword, so matching it here would re-raise a failure the
    # client called permanent under a name no Retry lists, failing the document
    # instead of degrading the section (#2112).
    if isinstance(exception, DecisionModelError):
        return False

    if isinstance(exception, ClientError):
        error_code = exception.response.get("Error", {}).get("Code", "")
        return error_code in THROTTLING_EXCEPTIONS

    exception_name = type(exception).__name__
    exception_message = str(exception).lower()

    return exception_name in THROTTLING_EXCEPTIONS or any(
        keyword in exception_message for keyword in THROTTLING_KEYWORDS
    )


def check_document_for_throttling_errors(document):
    """
    Check if a document has throttling errors in its errors field.

    Args:
        document: The document object to check

    Returns:
        tuple: (has_throttling_errors: bool, first_throttling_error: str or None)
    """
    if document.status != Status.FAILED or not document.errors:
        return False, None

    for error_msg in document.errors:
        error_lower = str(error_msg).lower()
        if any(keyword in error_lower for keyword in THROTTLING_KEYWORDS):
            return True, error_msg

    return False, None


@xray_recorder.capture("assessment_function")  # pyright: ignore[reportCallIssue] - aws-xray-sdk types capture() as the wrapped function, not the decorator factory
def handler(event, context):
    """Assess one section. See ``_handle``.

    #787: the outer wrapper covers the S3/DynamoDB loads that run before the
    assessment try/except (a botocore read timeout there used to fail the
    document with no retry); ``_handle`` keeps the finer-grained handling of the
    assessment call itself. Transient causes are re-raised under the one name
    AssessmentStep lists; hard errors keep their own name and are not retried.
    """
    with lambda_deadline_scope():
        try:
            return _handle(event, context)
        except Exception as e:
            raise_if_transient(
                e, where=f"assessment section {(event or {}).get('section_id')}"
            )
            raise


def _handle(event, context):
    """
    Lambda handler for document assessment.
    This function assesses the confidence of extraction results for a document section
    using the Assessment service from the idp_common library.
    """
    start_time = time.time()  # Capture start time for Lambda metering
    logger.info(
        f"Starting assessment processing for event: {json.dumps(event, default=str)}"
    )

    # Extract input from event - handle both compressed and uncompressed
    document_data = event.get("document", {})
    section_id = event.get("section_id")

    # Validate inputs
    if not document_data:
        raise ValueError("No document provided in event")

    if not section_id:
        raise ValueError("No section_id provided in event")

    # Convert document data to Document object - handle compression
    working_bucket = os.environ.get("WORKING_BUCKET")
    document = Document.load_document(document_data, working_bucket, logger)

    # Load configuration - use document's version if specified, otherwise use active version
    config_version = getattr(document, "config_version", None)
    config_revision = getattr(document, "config_revision", None)
    # With the settings a routing rule changed for this run, if any.
    config = get_config(
        as_model=True,
        version=config_version,
        revision=config_revision,
        overrides=getattr(document, "config_overrides", None),
    )

    if config_version:
        logger.info(
            f"Using configuration version {config_version} for document {document.id}"
        )
    else:
        logger.info(f"Using active configuration for document {document.id}")

    # Use default=str to handle Decimal and other non-serializable types
    logger.info(f"Config: {json.dumps(config.model_dump(), default=str)}")

    logger.info(
        f"Processing assessment for document {document.id}, section {section_id}"
    )

    # X-Ray annotations
    xray_recorder.put_annotation("document_id", document.id)
    xray_recorder.put_annotation("processing_stage", "assessment")

    # Find the section we're processing
    section = None
    for s in document.sections:
        if s.section_id == section_id:
            section = s
            break

    if not section:
        raise ValueError(f"Section {section_id} not found in document")

    # Assessment metering context (granular assessment has been retired; the
    # standalone AssessmentService batches large lists on its own).
    assessment_context = "Assessment"

    # A run that starts at assessment (its run plan says so) asks for the section
    # to be assessed again, so the skip below is not taken. The state machine
    # passes its input as ``execution_input``; a run that started under the
    # definition before it did sends none.
    run_plan = (event.get("execution_input") or {}).get("runPlan") or {}
    assess_again = run_plan.get("startStep") == "assessment"
    # RecordAssessmentTimeoutStep: the state machine's Catch after AssessmentStep
    # timed out or crashed (#2568). No pass is run; the section is degraded below,
    # after the same skip check, so a section whose scores were already written
    # by the invocation that was killed keeps them.
    timed_out = bool(event.get("assessment_timed_out"))

    # Intelligent Assessment Skip: Check if extraction results already contain explainability_info
    if (
        not assess_again
        and section.extraction_result_uri
        and section.extraction_result_uri.strip()
    ):
        try:
            logger.info(
                f"Checking extraction results for existing assessment: {section.extraction_result_uri}"
            )
            extraction_data = s3.get_json_content(section.extraction_result_uri)

            # If explainability_info exists, assessment was already done
            if extraction_data.get("explainability_info"):
                logger.info(
                    f"Skipping assessment for section {section_id} - extraction results already contain explainability_info"
                )

                # Create section-specific document (same as normal processing) to match output format
                section_document = Document(
                    id=document.id,
                    input_bucket=document.input_bucket,
                    input_key=document.input_key,
                    output_bucket=document.output_bucket,
                    status=Status.ASSESSING,  # Keep status consistent with normal flow
                    initial_event_time=document.initial_event_time,
                    queued_time=document.queued_time,
                    start_time=document.start_time,
                    completion_time=document.completion_time,
                    workflow_execution_arn=document.workflow_execution_arn,
                    num_pages=len(section.page_ids),
                    summary_report_uri=document.summary_report_uri,
                    evaluation_status=document.evaluation_status,
                    evaluation_report_uri=document.evaluation_report_uri,
                    evaluation_results_uri=document.evaluation_results_uri,
                    errors=document.errors,
                    # Preserve the incoming metering (esp. the Extraction step's
                    # Bedrock token usage). Resetting to {} here dropped all
                    # extraction cost for agentic sections — which always write
                    # explainability_info during extraction and so hit this skip
                    # branch — making advanced modes look ~free vs simple. Deep-copy
                    # so later per-section metering merges never mutate the source.
                    metering=copy.deepcopy(document.metering)
                    if document.metering
                    else {},
                )

                # Add only the pages needed for this section
                for page_id in section.page_ids:
                    if page_id in document.pages:
                        section_document.pages[page_id] = document.pages[page_id]

                # Add only the section being processed (preserve existing data)
                section_document.sections = [section]

                # Add Lambda metering for assessment skip execution with dynamic context
                try:
                    lambda_metering = calculate_lambda_metering(
                        assessment_context, context, start_time
                    )
                    section_document.metering = merge_metering_data(
                        section_document.metering, lambda_metering
                    )
                except Exception as e:
                    logger.warning(
                        f"Failed to add Lambda metering for assessment skip: {str(e)}"
                    )

                # Return consistent format for Map state collation
                response = {
                    "section_id": section_id,
                    "document": section_document.serialize_document(
                        working_bucket, f"assessment_skip_{section_id}", logger
                    ),
                }

                logger.info(
                    f"Assessment skipped - Response: {json.dumps(response, default=str)}"
                )
                return response
            else:
                logger.info(
                    f"Assessment needed for section {section_id} - no explainability_info found in extraction results"
                )
        except Exception as e:
            logger.warning(
                f"Error checking extraction results for assessment skip: {e}"
            )
            # Continue with normal assessment if check fails

    if timed_out:
        logger.error(
            f"Assessment of section {section_id} timed out in a previous "
            "invocation; keeping the extraction and recording the section as "
            "having no confidence scores instead of failing the document."
        )
        updated_document = _degrade(
            document, section_id, _timeout_error_from_state(event)
        )
        document_service = create_document_service()
        return _finish(
            context,
            start_time,
            assessment_context,
            document.input_key,
            updated_document,
            section_id,
            document_service,
            working_bucket,
        )

    # Normal assessment processing
    document.status = Status.ASSESSING

    # Update document status to ASSESSING using lightweight status-only update
    # This reduces DynamoDB WCU consumption by ~94% (~500 bytes vs ~100KB)
    # Previously we created a 'shell' document, but now we use update_document_status
    document_service = create_document_service()
    logger.info(
        f"Updating document status to ASSESSING (lightweight update) for document {document.input_key}"
    )
    try:
        status_result = document_service.update_document_status(
            document_id=document.input_key,
            status=Status.ASSESSING,
            workflow_execution_arn=document.workflow_execution_arn,
        )
        logger.info(
            f"Status update result: {json.dumps(status_result, default=str)[:500]}"
        )
    except Exception as e:
        logger.error(f"Failed to update document status: {str(e)}", exc_info=True)

    # Standalone assessment service (batches large lists via
    # extraction.confidence.list_batch_size; granular assessment is retired).
    assessment_service = assessment.AssessmentService(config=config)
    logger.info("Using assessment service")

    # Process the document section for assessment
    t0 = time.time()
    logger.info(f"Starting assessment for section {section_id}")

    # Wall-clock deadline for the self-healing ladder (1.5): convert the Lambda's
    # remaining-time budget into an absolute epoch so the assessment escalation
    # ladder can stop before a hard task timeout instead of losing the section.
    deadline_epoch = None
    try:
        deadline_epoch = time.time() + (context.get_remaining_time_in_millis() / 1000.0)
    except Exception:  # noqa: BLE001 - context may be absent in local/test runs
        deadline_epoch = None
    # Publish it for the Bedrock retry ladders as well, not only for the escalation
    # ladder threaded below. The two are independent: this one keeps a ladder in
    # ``bedrock/client.py`` from beginning a 300-second request with less than that
    # left, which is the exposure the extraction handlers already close. No-op when
    # the deadline is unknown.
    #
    # #2568: what the pass and the ladders are given is the function's deadline
    # less the handler's own reserve, so the pass stops itself (and keeps its
    # partial scores) before the handler would stop waiting for it. See
    # ``_HARD_STOP_RESERVE_SECONDS``.
    if deadline_epoch is not None:
        deadline_epoch -= _HARD_STOP_RESERVE_SECONDS
    set_lambda_deadline_epoch(deadline_epoch)

    # What the section looked like before the pass. The hard stop degrades THIS,
    # not ``document``: an abandoned pass keeps running on ``document`` in its
    # worker thread and mutates it in place.
    pristine = copy.deepcopy(document) if deadline_epoch is not None else document

    try:
        updated_document = _run_pass_with_hard_stop(
            assessment_service, document, section_id, deadline_epoch
        )
        t1 = time.time()
        logger.info(f"Total assessment time: {t1 - t0:.2f} seconds")

        # Check for throttling errors in document status and errors field
        has_throttling, throttling_error = check_document_for_throttling_errors(
            updated_document
        )
        if has_throttling:
            logger.error(
                f"Throttling error detected in document errors: {throttling_error}"
            )
            logger.error("Raising ThrottlingException to trigger Step Functions retry")
            raise ThrottlingException(
                f"Throttling detected in document processing: {throttling_error}"
            )

    except Exception as e:
        t1 = time.time()
        logger.error(f"Assessment failed after {t1 - t0:.2f} seconds: {str(e)}")

        if isinstance(e, AssessmentTimedOut):
            # #2568: the hard stop. Same outcome as a deterministic failure, for
            # the same reason: a retry takes as long, and the extraction is saved.
            logger.error(
                f"Assessment of section {section_id} did not finish in time; "
                "keeping the extraction and recording the section as having no "
                "confidence scores instead of failing the document."
            )
            updated_document = _degrade(pristine, section_id, e)
        # Check if this is a throttling exception that should trigger retry
        elif is_throttling_exception(e):
            logger.error(
                f"Throttling exception detected: {type(e).__name__}. This will trigger state machine retry."
            )
            # Re-raise to trigger state machine retry (status already updated to ASSESSING)
            raise
        elif is_transient_error(e):
            # #787: a transient failure that is not throttling by name (botocore
            # read/connect timeout, a dropped connection, a Strands wrapper around
            # one) used to be marked FAILED here with no retry. Surface it under
            # the one name AssessmentStep retries; hard errors still fall through
            # to the FAILED branch below and are not retried.
            logger.error(
                f"Transient failure detected: {type(e).__name__}. Re-raising as "
                "TransientError to trigger state machine retry."
            )
            raise TransientError(e, where=f"assessment section {section_id}") from e
        else:
            # #901: a DETERMINISTIC assessment failure must not discard a
            # successful extraction. Retrying cannot help (the throttling and
            # is_transient_error branches above already claimed everything that
            # can), and the extraction results are already in S3, so keep them and
            # degrade: no Status.FAILED, an error-severity ProcessingIssue on the
            # section instead, persisted by the update_document_section call below.
            logger.error(
                f"Deterministic (non-retryable) assessment failure: "
                f"{type(e).__name__}. Keeping the extraction results and marking "
                f"section {section_id} as having no confidence scores instead of "
                f"failing the document."
            )
            updated_document = _degrade(document, section_id, e)

    return _finish(
        context,
        start_time,
        assessment_context,
        document.input_key,
        updated_document,
        section_id,
        document_service,
        working_bucket,
    )


def _finish(
    context,
    start_time,
    assessment_context,
    original_input_key,
    updated_document,
    section_id,
    document_service,
    working_bucket,
):
    """Meter, persist the section to DynamoDB, and build the response."""
    # (The optional post-assessment validation checks — previously gated behind
    # the removed `confidence.validation_enabled` toggle — are no longer run
    # automatically. The AssessmentValidator class remains available for
    # programmatic/offline use.)

    # Add Lambda metering for successful assessment execution with dynamic context
    try:
        lambda_metering = calculate_lambda_metering(
            assessment_context, context, start_time
        )
        updated_document.metering = merge_metering_data(
            updated_document.metering, lambda_metering
        )
    except Exception as e:
        logger.warning(f"Failed to add Lambda metering for assessment: {str(e)}")

    # Update the section in DynamoDB for immediate UI visibility
    # This allows the UI to show assessment results (confidence alerts) as they complete
    try:
        updated_section = next(
            s for s in updated_document.sections if s.section_id == section_id
        )
        logger.info(
            f"Persisting assessment results for section {section_id} to DynamoDB for document {original_input_key}"
        )
        # No index (#1690): on the normal path the incoming document is the
        # extraction step's SECTION document, which holds only this section, so
        # its position here is 0 for every section and says nothing about the
        # stored Sections list. The writer finds the slot by section Id.
        result = document_service.update_document_section(
            document_id=original_input_key,
            section_index=None,
            section=updated_section,
        )
        logger.info(f"Section update result: {json.dumps(result, default=str)[:500]}")
    except Exception as e:
        logger.error(f"Failed to update section in DynamoDB: {str(e)}", exc_info=True)

    # Prepare output with automatic compression if needed
    result = {
        "document": updated_document.serialize_document(
            working_bucket, f"assessment_{section_id}", logger
        ),
        "section_id": section_id,
    }

    logger.info("Assessment processing completed")
    return result
