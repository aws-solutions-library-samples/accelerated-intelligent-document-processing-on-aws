# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Classification function that processes documents and classifies them using LLMs.
Uses the idp_common.classification package for classification functionality.
"""

import copy
import json
import logging
import os
import time

from idp_common import classification, metrics, get_config, section_vectors
from idp_common.classification import apply_forced_document_class
from idp_common.models import Document, Status
from idp_common.docs_service import create_document_service
from idp_common.dynamodb.service import record_failed_attempt
from idp_common.run_plan.mode import blueprint_fallback_error
from idp_common.utils import (
    calculate_lambda_metering,
    failure_metering,
    merge_metering_data,
)
from idp_common.utils.transient_errors import is_transient_error, raise_if_transient
from aws_xray_sdk.core import xray_recorder, patch_all

patch_all()

# Configuration will be loaded in handler function
region = os.environ.get('AWS_REGION')  # always set in Lambda; optional so tests can import this module
MAX_WORKERS = int(os.environ.get('MAX_WORKERS', 20))

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
logging.getLogger('idp_common.bedrock.client').setLevel(os.environ.get("BEDROCK_LOG_LEVEL", os.environ.get("LOG_LEVEL", "INFO")))

@xray_recorder.capture('classification_function')  # pyright: ignore[reportCallIssue] - aws-xray-sdk types capture() as the wrapped function, not the decorator factory
def handler(event, context):
    """Classify one document. See ``_handle``.

    Transient causes are re-raised as ``TransientError``, the name
    ClassificationStep's retrier lists alongside the modeled throttling codes, so a
    read timeout or a bare ``ClientError`` throttle is retried as a modeled
    ``ThrottlingException`` already was. The classification service raises one
    itself when a split-then-classify section or splitting call fails transiently,
    rather than recording it on the section (#2034). Hard errors keep their own
    name and are not retried.
    """
    try:
        return _handle(event, context)
    except Exception as e:
        raise_if_transient(e, where="classification")
        raise


def _handle(event, context):
    """
    Lambda handler for document classification.
    """
    start_time = time.time()  # Capture start time for Lambda metering
    logger.info(f"Event: {json.dumps(event)}")
    
    # Extract document from the OCR result - handle both compressed and uncompressed
    working_bucket = os.environ.get('WORKING_BUCKET')
    document = Document.load_document(event["OCRResult"]["document"], working_bucket, logger)
    
    # Load configuration - use document's version if specified, otherwise use active version
    config_version = getattr(document, 'config_version', None)
    config_revision = getattr(document, 'config_revision', None)
    # With the settings a routing rule changed for this run, if any.
    config = get_config(
        as_model=True,
        version=config_version,
        revision=config_revision,
        overrides=getattr(document, 'config_overrides', None),
    )
    # Use default=str to handle Decimal and other non-serializable types
    logger.info(f"Config: {json.dumps(config.model_dump(), default=str)}, version name: {config_version}")
    
    # Log loaded document for troubleshooting
    logger.info(f"Loaded document - ID: {document.id}, input_key: {document.input_key}")
    logger.info(f"Document buckets - input_bucket: {document.input_bucket}, output_bucket: {document.output_bucket}")
    logger.info(f"Document status: {document.status}, num_pages: {document.num_pages}")
    logger.info(f"Document pages count: {len(document.pages)}, sections count: {len(document.sections)}")
    logger.info(f"Full document content: {json.dumps(document.to_dict(), default=str)}")

    # X-Ray annotations
    xray_recorder.put_annotation('document_id', document.id)
    xray_recorder.put_annotation('processing_stage', 'classification')
    
    # A reviewer corrected this document's class and asked for it to be
    # re-extracted. Stamping the class onto every page routes into the existing
    # skip below, so extraction runs against the class they chose.
    #
    # This has to override the model rather than seed it: the request means "the
    # class you picked is wrong", so classifying again would re-derive the same
    # wrong answer and silently discard the correction. That is exactly the bug
    # this exists to fix — the class was previously pinned only in the test set's
    # baseline, which the harvest then overwrote with the pipeline's own guess.
    #
    # A forced section grouping (one section of a test-set packet re-extracted)
    # builds every section the ground truth records and may leave a page no section
    # names unclassified, so "something was forced" is what skips the model, not
    # only "every page has a class" — classifying here would regroup the document.
    forced = apply_forced_document_class(document)

    # Intelligent Classification detection: Skip if pages already have classifications
    pages_with_classification = 0
    for page in document.pages.values():
        if page.classification and page.classification.strip():
            pages_with_classification += 1
    
    if forced or (pages_with_classification == len(document.pages) and len(document.pages) > 0):
        logger.info(f"Skipping classification for document {document.id} - all {len(document.pages)} pages already classified")
        
        # Ensure document has the expected execution ARN
        document.workflow_execution_arn = event.get("execution_arn")
        
        # Update document execution ARN for tracking
        document_service = create_document_service()
        logger.info(f"Updating document execution ARN for classification skip")
        document_service.update_document(document)
        
        # The sections may have been regrouped since the document's vectors were
        # last written, so they are written again here too (#2176).
        document.metering = merge_metering_data(
            document.metering, section_vectors.store_after_classification(
            document, config, remaining_seconds=_remaining_seconds(context)
        )
        )

        # Add Lambda metering for classification skip execution
        try:
            lambda_metering = calculate_lambda_metering("Classification", context, start_time)
            document.metering = merge_metering_data(document.metering, lambda_metering)
        except Exception as e:
            logger.warning(f"Failed to add Lambda metering for classification skip: {str(e)}")
        
        # Prepare output with existing document data
        response = {
            "document": document.serialize_document(working_bucket, "classification_skip", logger)
        }
        
        logger.info(f"Classification skipped - Response: {json.dumps(response, default=str)}")
        return response
    
    # A Blueprint-mode profile with no blueprint project linked that reached this
    # step (a run that started here, or whose OCR was already done) and has no
    # Pipeline classification prompt fails with its cause, not a missing-prompt
    # error (#2891).
    fallback_error = blueprint_fallback_error(config, config_version)
    if fallback_error is not None:
        logger.error(str(fallback_error))
        raise fallback_error

    # Normal classification processing
    # Update document status to CLASSIFYING
    document.status = Status.CLASSIFYING
    document.workflow_execution_arn = event.get("execution_arn")
    document_service = create_document_service()
    logger.info(f"Updating document status to {document.status}")
    document_service.update_document(document)
    # The document as this attempt started it, before the service mutates it. A
    # transient failure writes this back with the attempt's usage added (#2122).
    attempt_start = copy.deepcopy(document)
    
    if not document.pages:
        error_message = "Document has no pages to classify"
        logger.error(error_message)
        document.status = Status.FAILED
        document.errors.append(error_message)
    
    t0 = time.time()
    
    # Track pages processed for metrics
    total_pages = len(document.pages)
    metrics.put_metric('BedrockRequestsTotal', total_pages)
    
    # Initialize classification service with DynamoDB caching
    cache_table = os.environ.get('TRACKING_TABLE')
    service = classification.ClassificationService(
        region=region,
        max_workers=MAX_WORKERS,
        config=config,
        cache_table=cache_table
    )
    
    # Classify the document - the service will update the Document directly
    try:
        document = service.classify_document(document)
    except Exception as e:
        if is_transient_error(e):
            # Retried by Step Functions, and no FAILED status is written. The
            # attempt's usage, attached to the error by the service, is recorded
            # with every other failed attempt of the execution, apart from the
            # row's Metering that the next attempt's first write replaces. The
            # workflow tracker adds it to the execution's usage, whether it fails
            # or later succeeds (#2122, #2155). These paths (split-then-classify,
            # packet windows, section pools) keep no page cache, so the retry
            # makes the calls again and nothing is counted twice.
            record_failed_attempt(
                document_service,
                attempt_start.input_key,
                event.get("execution_arn"),
                context,
                failure_metering(e),
                "classification",
            )
        raise
    
    # Check if document processing failed or has pages that failed to classify
    failed_page_exceptions = None
    primary_exception = None
    
    # Check for failed page exceptions in metadata
    if document.metadata and "failed_page_exceptions" in document.metadata:
        failed_page_exceptions = document.metadata["failed_page_exceptions"]
        primary_exception = document.metadata.get("primary_exception")
        
        # Log details about failed pages
        logger.error(f"Document {document.id} has {len(failed_page_exceptions)} pages that failed to classify:")
        for page_id, exc_info in failed_page_exceptions.items():
            logger.error(f"  Page {page_id}: {exc_info['exception_type']} - {exc_info['exception_message']}")
    
    # Check if document processing completely failed or has critical page failures
    if document.status == Status.FAILED or failed_page_exceptions:
        error_message = f"Classification failed for document {document.id}"
        if failed_page_exceptions:
            error_message += f" - {len(failed_page_exceptions)} pages failed to classify"
        
        logger.error(error_message)
        if primary_exception is not None and is_transient_error(primary_exception):
            # The handler wrapper raises this as TransientError and Step Functions
            # retries the step, so the document is not marked FAILED: only a final
            # failure is persisted. The pages that were classified were billed,
            # and their usage is already in document.metering (#2122). That usage
            # goes onto Metering rather than with the raised path's failed
            # attempts: it includes the pages earlier attempts classified, which
            # the page cache restored with their usage, so it already spans every
            # attempt, and the retry that succeeds restores it again (#2155).
            _record_transient_attempt(
                document_service, attempt_start, copy.deepcopy(document.metering)
            )
        else:
            # Update document status in AppSync before raising exception
            document_service.update_document(document)
        
        # Raise the original exception type if available, otherwise raise generic exception
        if primary_exception:
            logger.error(f"Re-raising original exception: {type(primary_exception).__name__}")
            raise primary_exception
        else:
            raise Exception(error_message)
    
    t1 = time.time()
    logger.info(f"Time taken for classification: {t1-t0:.2f} seconds")

    # Opt-in: store each section's embedding for agent search (#2176). Never fails
    # the document; see section_vectors.store_after_classification.
    document.metering = merge_metering_data(
        document.metering, section_vectors.store_after_classification(
            document, config, remaining_seconds=_remaining_seconds(context)
        )
    )
    
    # Add Lambda metering for successful classification execution
    try:
        lambda_metering = calculate_lambda_metering("Classification", context, start_time)
        document.metering = merge_metering_data(document.metering, lambda_metering)
    except Exception as e:
        logger.warning(f"Failed to add Lambda metering for classification: {str(e)}")
    
    # Persist classifications and sections to DynamoDB for immediate UI visibility
    # This allows the UI to show document classes and empty sections right after classification
    logger.info("Persisting classification results to DynamoDB for UI visibility")
    document_service.update_document(document)
    
    # Prepare output with automatic compression if needed
    response = {
        "document": document.serialize_document(working_bucket, "classification", logger)
    }
    
    logger.info(f"Response: {json.dumps(response, default=str)}")
    return response


def _remaining_seconds(context):
    """The invocation's remaining time, or None outside Lambda (tests)."""
    try:
        millis = context.get_remaining_time_in_millis()
    except Exception:
        return None
    return millis / 1000 if isinstance(millis, (int, float)) else None


def _record_transient_attempt(document_service, attempt_start, metering):
    """Write an attempt's usage to the tracking record, leaving its status alone.

    ``attempt_start`` is the document as the attempt wrote it at its start, with
    status CLASSIFYING, and ``metering`` the run's usage including the attempt's.
    Writing it records what the failed attempt spent, which is what an execution
    that ends unsuccessfully reports, without showing the document as FAILED while
    the retry runs. A failure here is logged rather than raised, so it cannot
    replace the transient error Step Functions retries on.
    """
    if metering == attempt_start.metering:
        return
    try:
        attempt_start.metering = metering
        logger.info(
            "Recording the usage of the classification attempt that failed with a "
            "transient error; the document stays %s for the retry",
            attempt_start.status,
        )
        document_service.update_document(attempt_start)
    except Exception as record_error:
        logger.error(
            f"Failed to record the failed attempt's usage: {record_error}",
            exc_info=True,
        )
