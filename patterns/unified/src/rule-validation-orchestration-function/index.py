# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Lambda function to consolidate rule validation results using the RuleValidationOrchestratorService from idp_common.
"""
import json
import os
import logging
import time

# Import the RuleValidationOrchestratorService from idp_common
from idp_common import get_config, rule_validation
from idp_common.models import Document, Status
from idp_common.s3 import read_map_results
from idp_common.docs_service import create_document_service
from idp_common.document_failure import (
    RULE_VALIDATION_NOT_CONSOLIDATED_CODE,
    RULE_VALIDATION_NOT_CONSOLIDATED_MESSAGE,
    RULE_VALIDATION_STAGE,
    SectionDiagnosis,
    persist_failed_document,
)
from idp_common.utils import calculate_lambda_metering, merge_metering_data
from idp_common.utils.transient_errors import raise_if_transient

# X-Ray tracing
from aws_xray_sdk.core import xray_recorder

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

@xray_recorder.capture("rule_validation_orchestrator_handler")  # pyright: ignore[reportCallIssue] - aws-xray-sdk types capture() as the wrapped function, not the decorator factory
def handler(event, context):
    """
    Lambda handler for rule validation consolidation.
    
    Args:
        event: Lambda event containing:
            - Result.document: Base document from ProcessResults
            - RuleValidationResults: Array of section results from Map state
        context: Lambda context
        
    Returns:
        Updated document with consolidated rule validation results
    """
    start_time = time.time()
    
    try:
        logger.info(f"Starting rule validation consolidation for event: {json.dumps(event, default=str)}")
        
        # Get working bucket for loading compressed states
        working_bucket = os.environ.get('WORKING_BUCKET')
        
        # Get base document from PolicyClassificationResult (has rule_validation_result with matched_policy_types)
        # Fall back to Result.document if PolicyClassificationResult not available
        policy_classification_result = event.get("PolicyClassificationResult", {})
        if policy_classification_result.get("document"):
            base_document_data = policy_classification_result.get("document", {})
            logger.info("Loading document from PolicyClassificationResult")
        else:
            base_document_data = event.get("Result", {}).get("document", {})
            logger.info("Loading document from Result (PolicyClassificationResult not available)")
        document = Document.load_document(base_document_data, working_bucket, logger)
        
        logger.info(f"Processing rule validation consolidation for document: {document.id}")
        logger.info(f"Document input_key: {document.input_key}")
        logger.info(f"Document output_bucket: {document.output_bucket}")
        logger.info(f"Document has {len(document.sections)} sections from ProcessResults")
        
        # Update document status
        document.status = Status.RULE_VALIDATION_ORCHESTRATOR
        
        # Intelligent Rule Validation Orchestration detection: Skip if document already has consolidated results
        if (document.rule_validation_result and 
            document.rule_validation_result.section_results):
            logger.info(f"Skipping rule validation orchestration - document already has section results")
            
            # Add Lambda metering for skip execution
            try:
                lambda_metering = calculate_lambda_metering("RuleValidation", context, start_time)
                document.metering = merge_metering_data(document.metering, lambda_metering)
            except Exception as e:
                logger.warning(f"Failed to add Lambda metering for orchestration skip: {str(e)}")
            
            # Return existing result without reprocessing
            response = {
                "document": document.serialize_document(working_bucket, "rule_validation_orchestration_skip", logger)
            }
            
            logger.info(f"Rule validation orchestration skipped - Response: {json.dumps(response, default=str)}")
            return response
        
        # Get rule validation results from Map state
        rule_validation_results = read_map_results(
            event.get("RuleValidationResults"),
            order=[section.section_id for section in document.sections],
        )
        logger.info(f"Received {len(rule_validation_results)} rule validation results")
        
        # Collect section URIs and check for chunking
        section_results = []
        chunking_occurred = False
        
        for result in rule_validation_results:
            document_data = result.get("document", {})
            section_document = Document.load_document(document_data, working_bucket, logger)
            
            # Collect section result info
            if section_document.rule_validation_result and section_document.rule_validation_result.output_uri:
                section_results.append({
                    "section_id": result.get("section_id"),
                    "section_uri": section_document.rule_validation_result.output_uri
                })
            
            # Check for chunking in this section
            if section_document.rule_validation_result:
                metadata = section_document.rule_validation_result.metadata or {}
                if metadata.get("chunking_occurred"):
                    chunking_occurred = True
                    logger.info(f"Chunking detected in section {result.get('section_id')}")
            
            # Merge metering from section processing
            document.metering = merge_metering_data(
                document.metering, section_document.metering
            )
        
        logger.info(f"Collected {len(section_results)} section results")
        
        # With two-step approach (fact extraction → orchestrator), 
        # orchestrator must ALWAYS run to make final compliance decision
        logger.info(f"Orchestrator will run for {len(document.sections)} section(s)")
        
        # Get configuration - use document's version if specified, otherwise use active version
        config_version = getattr(document, 'config_version', None)
        config_revision = getattr(document, 'config_revision', None)
        config = get_config(version=config_version, revision=config_revision)
        
        # Create rule validation orchestrator service
        summarization_service = rule_validation.RuleValidationOrchestratorService(
            config=config
        )
        
        # Call consolidate_and_save - it handles:
        # 1. Loading this run's section results from the URIs collected above
        # 2. Performing LLM orchestration (fact extraction → compliance decision)
        # 3. Consolidating results into final files
        # 4. Updating document.rule_validation_result with consolidated URIs
        #
        # #1143: the URIs are passed explicitly because consolidation used to GLOB
        # `<input_key>/rule_validation/sections/section_*_responses.json` instead,
        # and a reprocessed document reaches that prefix with the previous run's
        # objects still in it whenever the cleanup step did not manage to delete
        # them. Those verdicts are for the same document, so they consolidate
        # plausibly rather than visibly wrong: a rule whose verdict changed between
        # runs is reported at the stale value and the compliance decision follows
        # it. The list below is what THIS run wrote, so the cleanup stops being
        # load-bearing. `PolicyRuleConsolidationStep` is reachable only from the two
        # section Maps, both with `ResultPath` `$.RuleValidationResults`, so the list
        # is always available here; an empty one means this run produced no section
        # output, which is a reason to consolidate nothing rather than to fall back
        # to reading the prefix.
        #
        # An empty list is reachable as a Map over ZERO sections. It is not reachable
        # as a run whose sections all failed: one failed iteration fails the Map on
        # either branch. The INLINE Map has no `Catch` or tolerated-failure setting,
        # and the DISTRIBUTED twin tolerates zero failures and catches only into a
        # `Fail` state, so this state never runs after a failed section.
        section_uris = [r["section_uri"] for r in section_results]
        logger.info(f"Consolidating rule validation results for {len(document.sections)} section(s)")
        updated_document = summarization_service.consolidate_and_save(
            document=document,
            config=config,
            multiple_sections=True,  # Always run orchestrator for fact extraction
            section_uris=section_uris,
        )
        
        # Add section results to the consolidated rule_validation_result
        if updated_document.rule_validation_result and section_results:
            updated_document.rule_validation_result.section_results = section_results
            # Update metadata with correct counts and chunking info
            updated_document.rule_validation_result.metadata.update({
                "sections_processed": len(section_results),
                "chunking_occurred": chunking_occurred
            })
            logger.info(f"Added {len(section_results)} section results to consolidated result")
            logger.info(f"Chunking occurred: {chunking_occurred}")
        
        # Track Lambda metering
        lambda_metering = calculate_lambda_metering("RuleValidation", context, start_time)
        updated_document.metering = merge_metering_data(updated_document.metering, lambda_metering)
        
        docs_service = create_document_service()
        docs_service.update_document(updated_document)
        
        # Save rule validation results to reporting bucket
        reporting_bucket = os.environ.get('REPORTING_BUCKET')
        save_reporting_function = os.environ.get('SAVE_REPORTING_FUNCTION_NAME')
        
        if reporting_bucket and save_reporting_function and updated_document.rule_validation_result:
            try:
                import boto3
                logger.info(f"Saving rule validation results to {reporting_bucket} via {save_reporting_function}")
                lambda_client = boto3.client('lambda')
                # Earlier runs' usage is never reported (see workflow_tracker).
                reporting_payload = updated_document.to_dict()
                reporting_payload.pop('metering_baseline', None)
                lambda_response = lambda_client.invoke(
                    FunctionName=save_reporting_function,
                    InvocationType='RequestResponse',
                    Payload=json.dumps({
                        'document': reporting_payload,
                        'reporting_bucket': reporting_bucket,
                        'data_to_save': ['rule_validation_results']
                    })
                )
                
                response_payload = json.loads(lambda_response['Payload'].read().decode('utf-8'))
                if response_payload.get('statusCode') != 200:
                    logger.warning(f"SaveReportingData returned non-200 status: {response_payload}")
                elif response_payload.get('notSaved'):
                    # Counted in ReportingDataNotSaved by SaveReportingData itself.
                    logger.error(
                        f"SaveReportingData did not save {response_payload['notSaved']}: "
                        f"{response_payload.get('body')}"
                    )
                else:
                    logger.info("SaveReportingData executed successfully")
            except Exception as e:
                logger.error(f"Error invoking SaveReportingData: {str(e)}")
                # Continue - don't fail if reporting fails
        
        logger.info(f"Rule validation consolidation completed for document: {updated_document.id}")
        
        # Return the completed document with compression (like ProcessResults does)
        response = {
            "document": updated_document.serialize_document(working_bucket, "rule_validation_consolidation", logger)
        }
        
        logger.info(f"Response: {json.dumps(response, default=str)}")
        
        return response
        
    except Exception as error:
        logger.error(f"Error in rule validation orchestration: {str(error)}")

        # #1064: this recorder had never recorded anything. It referenced
        # `Status.ERROR`, which is not a member of `Status` (the member is
        # `FAILED`), so evaluating the argument raised AttributeError before the
        # call was made; it also passed an `error_message=` keyword
        # `update_document_status` does not accept, and a `document_id` taken from
        # `document.id` where every other call site in this pattern passes
        # `input_key` — which is the attribute the tracking table is keyed on.
        # All three faults landed in the surrounding `except`, which logged
        # "Failed to update document status" and swallowed them, so the only
        # symptom was a line that reads like a transient DynamoDB problem.
        #
        # The consolidation step is what turns every section's validated facts
        # into the document's single compliance decision, so when it fails no
        # section has a verdict — which is why the issue goes on all of them.
        # A document whose load failed before `document` was bound, or that
        # carries no sections, records nothing and takes its terminal status from
        # `workflow_tracker` as before.
        if "document" in locals():
            document.status = Status.FAILED
            persist_failed_document(
                document_service=create_document_service(),
                document=document,
                error=error,
                diagnoses=[
                    SectionDiagnosis(
                        section_id=section.section_id,
                        stage=RULE_VALIDATION_STAGE,
                        code=RULE_VALIDATION_NOT_CONSOLIDATED_CODE,
                        message=RULE_VALIDATION_NOT_CONSOLIDATED_MESSAGE,
                        root_cause=f"{type(error).__name__}: {error}",
                    )
                    for section in document.sections or []
                ],
            )

        # #1101: surface a transient cause under the one name
        # PolicyRuleConsolidationStep retries. This runs AFTER the recorder above,
        # and the two agree by construction because both ask
        # `idp_common.utils.transient_errors.is_transient_error`: whatever the
        # recorder declined to mark as failed is exactly what this re-raises as
        # retryable, so a section is never left showing red through a ladder that is
        # about to clear it, and a transient fault is never recorded as terminal.
        # Before this, the bare `raise` below reported the cause's own class name —
        # `ClientError` for a throttle botocore did not model, `ReadTimeoutError` for
        # a dropped read — neither of which this state lists, so the document failed
        # on the first attempt with nothing on its record.
        raise_if_transient(error, where="rule validation orchestration")

        raise
