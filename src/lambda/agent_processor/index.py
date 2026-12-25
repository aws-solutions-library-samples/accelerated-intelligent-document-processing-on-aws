# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Lambda function to process agent queries using Strands agents.
"""

import json
import logging
import os
import sys
import time
from datetime import datetime
from io import StringIO  # Used for capturing stdout during agent execution

import boto3
from botocore.exceptions import ClientError

# Import the analytics agent and configuration utilities from idp_common
from idp_common.agents.analytics import get_analytics_config, parse_agent_response
from idp_common.agents.common.caller_context import (
    caller_claims_from_identity,
    caller_scope,
)
from idp_common.agents.common.config import configure_logging
from idp_common.agents.common.response_utils import RESULT_FORMAT_AGENT_IDS
from idp_common.agents.factory import agent_factory
from idp_common.api_adapter import caller_safe_error_summary
from idp_common.chat_session_agents import orchestrator_selection, requested_agents
from idp_common.config.hook_only import (
    HookOnlyFeatureRefused,
    HookOnlyPolicyUnconfirmed,
    refuse_if_active_profile_is_hook_only,
)
from idp_common.ui_language import resolve_ui_locale
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

# Configure logging for both application and Strands framework
# This will respect both LOG_LEVEL and STRANDS_LOG_LEVEL environment variables
configure_logging()

# Get logger for this module
logger = logging.getLogger(__name__)

# Initialize AWS clients
dynamodb = boto3.resource("dynamodb")
session = boto3.Session()

# Get environment variables
AGENT_TABLE = os.environ.get("AGENT_TABLE")
QUICK_START_AGENT_ID = "Quick-Start-Agent"
ERROR_ANALYZER_AGENT_ID = "Error-Analyzer-Agent"


def _refuse_if_hook_only(agent_ids):
    """Raise ``HookOnlyFeatureRefused`` while the active profile is hook-only.

    Every agent a job can name calls Bedrock through Strands, which cannot go
    through a LambdaHook. A job naming only the Error Analyzer is the Troubleshoot
    dialog's, and is refused as the error analyzer; any other is refused as the
    agent companion chat.
    """
    feature = (
        "error_analyzer"
        if set(agent_ids) == {ERROR_ANALYZER_AGENT_ID}
        else "agent_companion_chat"
    )
    refuse_if_active_profile_is_hook_only(feature)


def validate_job_ownership(table, user_id, job_id):
    """
    Validate that the job belongs to the specified user.
    
    Args:
        table: DynamoDB table resource
        user_id: The user ID to validate against
        job_id: The job ID to validate
        
    Returns:
        The job record if valid
        
    Raises:
        ValueError: If the job doesn't exist or doesn't belong to the user
    """
    try:
        response = table.get_item(
            Key={
                "PK": f"agent#{user_id}",
                "SK": job_id
            }
        )
        
        job_record = response.get("Item")
        if not job_record:
            error_msg = f"Job not found: {job_id} for user: {user_id}"
            logger.error(error_msg)
            raise ValueError(error_msg)
        
        logger.info(f"Job ownership validated for job: {job_id}, user: {user_id}")
        return job_record
        
    except ClientError as e:
        error_msg = f"Error validating job ownership: {str(e)}"
        logger.error(error_msg)
        raise ValueError(error_msg)


def process_agent_query(
    query: str,
    agent_ids: list,
    job_id: str = None,
    user_id: str = None,
    ui_locale: str = None,
) -> dict:
    """
    Process an agent query using either a single agent or orchestrator.
    
    Args:
        query: The natural language query to process
        agent_ids: List of agent IDs to use
        job_id: Agent job ID for monitoring (optional)
        user_id: User ID for monitoring (optional)
        ui_locale: The language the caller's web UI is in, already resolved with
            ``resolve_ui_locale`` (optional; ``None``, the default, is English and
            leaves every prompt unchanged)
        
    Returns:
        Dict containing the agent result
    """
    
    try:
        # Validate agent_ids is not empty
        if not agent_ids:
            raise ValueError("At least one agent ID is required")
        if QUICK_START_AGENT_ID in agent_ids:
            raise ValueError("Quick Start runs from its own panel, not as an analytics agent")
        # Before the configuration is read or any agent is built.
        _refuse_if_hook_only(agent_ids)

        logger.info(f"Processing query with agent IDs: {agent_ids}")
        
        # Get analytics configuration
        config = get_analytics_config()
        logger.info("Analytics configuration loaded successfully")
        
        # The same selection and session gate the Agent Chat processors apply.
        # A job is a single turn with no conversation memory, so it starts
        # holding no data-agent results; naming an opt-in agent (Code
        # Intelligence, an External MCP agent) is the opt-in to it. Within the
        # turn, once a data agent (Analytics, Error Analyzer) has returned a
        # result, an opt-in agent the orchestrator was built with answers that it
        # is not available instead of running.
        named_agents, opt_ins = requested_agents(
            agent_factory.list_available_agents(), agent_ids
        )
        agent_ids, session_gate = orchestrator_selection(
            named_agents, opt_ins=opt_ins, holds_data_results=False
        )
        # Naming an agent opts in to it, so the selection keeps every named
        # agent and this check cannot fire today: it is a tripwire against a
        # future change to the selection. The single-agent path below is chosen on what the request
        # named, so a selection that dropped one could never turn a multi-agent
        # job into an ungated single-agent run.
        if len(agent_ids) != len(named_agents):
            raise ValueError("Agent selection dropped a requested agent")

        # Determine whether to use single agent or orchestrator
        if len(named_agents) == 1:
            # Single agent - use directly. No gate is needed: a job that names
            # one agent has no other agent whose result could reach it, so an
            # opt-in agent run alone holds no data-agent result, and a data
            # agent run alone hands its result to nothing else.
            agent_id = agent_ids[0]
            logger.info(f"Using single agent: {agent_id}")
            # Only an agent told the result format has its reply searched for
            # the result object; another agent's prose may quote an example.
            find_result_anywhere = agent_id in RESULT_FORMAT_AGENT_IDS

            agent = agent_factory.create_agent(
                agent_id=agent_id,
                config=config,
                session=session,
                job_id=job_id,
                user_id=user_id,
                ui_locale=ui_locale,
            )
            logger.info("Single agent created successfully")
        else:
            # Multiple agents - use orchestrator
            logger.info(f"Using orchestrator with {len(agent_ids)} agents: {agent_ids}")
            # Not searched: the orchestrator writes a text answer as prose, which
            # can relay a format example another agent quoted. Its prompt tells
            # it to pass a table or chart through as the raw JSON, which the
            # default path parses; a reply that puts a sentence before that JSON
            # is still shown as text.
            find_result_anywhere = False

            agent = agent_factory.create_orchestrator_agent(
                agent_ids=agent_ids,
                config=config,
                session=session,
                job_id=job_id,
                user_id=user_id,
                session_gate=session_gate,
                ui_locale=ui_locale,
            )
            logger.info("Orchestrator agent created successfully")
        
        # Note: DynamoDB message tracker is automatically added by IDPAgent
        # if job_id and user_id are provided in kwargs
        
        # Process the query using context manager for MCP agents
        logger.info(f"Processing query: {query}")

        # The Strands framework seem to output complete LLM responses directly to stdout
        # statements or str() conversions, bypassing the logging system. This causes large
        # unformatted text blocks to appear in CloudWatch logs without proper log prefixes.
        # 
        # Temporarily redirect stdout during agent execution to capture and suppress
        # these unwanted outputs while preserving stderr for the logging system.
        old_stdout = sys.stdout
        captured_output = StringIO()
        
        try:
            # Redirect stdout to capture any print statements
            sys.stdout = captured_output
            
            with agent:
                response = agent(query)
                
        finally:
            # Restore stdout
            sys.stdout = old_stdout
            
        # Log any captured stdout content
        captured_text = captured_output.getvalue()
        if captured_text.strip():
            logger.info(f"Result from agent execution: {captured_text[:200]}...")
            
        logger.info("Query processed successfully")
        
        # Parse the response using the new parsing function
        try:
            result = parse_agent_response(
                response, find_result_anywhere=find_result_anywhere
            )
            logger.info(f"Parsed response with type: {result.get('responseType', 'unknown')}")
            return result
        except (json.JSONDecodeError, ValueError) as e:
            logger.error(f"Failed to parse agent response: {e}")
            logger.error(f"Raw response: {response}")
            # Return a text response with the raw output
            return {
                "responseType": "text",
                "content": f"Error parsing response: {response}",
            }
            
    except Exception as e:
        logger.exception(f"Error processing agent query: {str(e)}")
        # Re-raise the exception so the retry logic can handle it properly
        raise


_AGENT_TERMINAL_STATUSES = {"COMPLETED", "FAILED"}


def update_job_status(job_id, status, user_id, result=None, error=None):
    """
    Persist the job status/result to the Agent DynamoDB table.

    This is the authoritative status write: the UI reads job status by polling
    getAgentJobStatus, which reads this DynamoDB item. (AppSync — previously the
    only status-persistence path — was removed as part of the AppSync->REST
    migration.)

    Args:
        job_id: The ID of the job to update.
        status: The new status (PROCESSING / COMPLETED / FAILED).
        user_id: The user who owns the job (part of the DynamoDB key).
        result: The result payload (JSON string or serializable object), optional.
        error: The error message, optional.

    Returns:
        True if the DynamoDB write succeeded, else False.
    """
    try:
        table = dynamodb.Table(AGENT_TABLE)

        names = {"#status": "status"}
        values = {":status": status}
        expr = "SET #status = :status"

        if result is not None:
            names["#result"] = "result"
            values[":result"] = result if isinstance(result, str) else json.dumps(result)
            expr += ", #result = :result"
        if error is not None:
            names["#error"] = "error"
            values[":error"] = error if isinstance(error, str) else str(error)
            expr += ", #error = :error"
        if status in _AGENT_TERMINAL_STATUSES:
            names["#completedAt"] = "completedAt"
            values[":completedAt"] = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            expr += ", #completedAt = :completedAt"

        table.update_item(
            Key={"PK": f"agent#{user_id}", "SK": job_id},
            UpdateExpression=expr,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
        logger.info(f"Persisted job status to DynamoDB: {job_id} -> {status}")
        return True
    except Exception as e:
        logger.error(f"Failed to persist job status to DynamoDB for job {job_id}: {str(e)}")
        import traceback
        logger.error(f"Error traceback: {traceback.format_exc()}")
        return False


def handler(event, context):
    """
    Process agent queries.
    
    Args:
        event: The event dict with userId and jobId
        context: The Lambda context
        
    Returns:
        The updated job record
    """
    # Redacted: the event carries the caller's question and identity attributes.
    logger.info(f"Received event: {json.dumps(sanitize_event_for_logging(event))}")

    try:
        # Extract user ID and job ID from the event
        user_id = event.get("userId")
        job_id = event.get("jobId")
        
        if not user_id or not job_id:
            error_msg = "userId and jobId are required"
            logger.error(error_msg)
            return {
                "statusCode": 400,
                "body": error_msg
            }
        
        # Get the DynamoDB table
        table = dynamodb.Table(AGENT_TABLE)
        
        # Validate job ownership
        try:
            job_record = validate_job_ownership(table, user_id, job_id)
        except ValueError as e:
            return {
                "statusCode": 403,
                "body": str(e)
            }
        
        # The language the caller's web UI is in. The event is built from an
        # untrusted request, so only an exact member of the translated UI
        # languages is used; any other value, English or none included, leaves
        # the agents' prompts as they are.
        ui_locale = resolve_ui_locale(event.get("locale"))

        # Update the job status to PROCESSING
        update_job_status(job_id, "PROCESSING", user_id)
        logger.info(f"Updated job status to PROCESSING: {job_id}")
        
        # Process the agent query using the agent with retry logic
        # This retries the entire workflow -- if something dies, it restarts
        # from scratch with the initial query.
        max_retries = 3
        retry_delay = 10  # seconds
        result = None
        processing_error = None
        
        for attempt in range(max_retries):
            try:
                logger.info(f"Processing agent query (attempt {attempt + 1}/{max_retries}): {job_id}")
                
                # Parse agentIds from JSON string
                agent_ids_str = job_record.get("agentIds", "[]")
                try:
                    agent_ids = json.loads(agent_ids_str) if isinstance(agent_ids_str, str) else agent_ids_str
                except json.JSONDecodeError:
                    logger.warning(f"Invalid JSON in agentIds for job {job_id}, using empty list")
                    agent_ids = []
                
                # Validate that agentIds are provided
                if not agent_ids:
                    raise ValueError("No agentIds provided - at least one agent ID is required")
                
                # Process the query using the agent, on behalf of the caller
                # whose verified claims the request handler forwarded: the
                # agents' document, log and trace tools apply that user's limits,
                # and refuse when no caller was forwarded.
                with caller_scope(caller_claims_from_identity(event.get("identity"))):
                    result = process_agent_query(
                        job_record.get("query"),
                        agent_ids,
                        job_id,
                        user_id,
                        ui_locale=ui_locale,
                    )
                logger.info(f"Successfully processed agent query on attempt {attempt + 1}: {job_id}")
                break  # Success, exit retry loop

            except HookOnlyFeatureRefused as refused:
                unconfirmed = isinstance(refused, HookOnlyPolicyUnconfirmed)
                if unconfirmed and attempt < max_retries - 1:
                    # The profile could not be read and no earlier reading is
                    # known: retried like any transient failure.
                    logger.warning(
                        f"Model-routing policy unconfirmed on attempt "
                        f"{attempt + 1}/{max_retries} for job {job_id}; retrying"
                    )
                    time.sleep(retry_delay) # semgrep-ignore: arbitrary-sleep - Intentional delay. Duration is hardcoded and not user-controlled.
                    continue
                # The active profile is hook-only: not retried, since a retry
                # would be refused the same way, and stored with its own message,
                # which names the setting rather than an error class. An
                # unconfirmed policy that outlasted the retries is stored the
                # same way; its message says to retry.
                update_job_status(
                    job_id=job_id,
                    status="FAILED",
                    user_id=user_id,
                    error=str(refused),
                )
                return {"statusCode": 503 if unconfirmed else 409, "body": str(refused)}

            except Exception as e:
                logger.warning(f"Agent query processing failed on attempt {attempt + 1}/{max_retries} for job {job_id}: {str(e)}")
                processing_error = e
                
                if attempt < max_retries - 1:  # Not the last attempt
                    logger.info(f"Waiting {retry_delay} seconds before retry {attempt + 2}/{max_retries} for job {job_id}")
                    time.sleep(retry_delay) # semgrep-ignore: arbitrary-sleep - Intentional delay. Duration is hardcoded and not user-controlled.
                else:
                    # Last attempt failed
                    logger.error(f"All {max_retries} attempts failed for agent query processing, job {job_id}: {str(e)}")
        
        # Check if processing was successful
        if result is not None:
            # Success path - process the result
            try:
                # Prepare the result with metadata
                analytics_result = {
                    "responseType": result.get("responseType", "text"),
                    "metadata": {
                        "generatedAt": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                        "query": job_record.get("query")
                    }
                }
                
                # Add the appropriate data field based on response type
                if result.get("responseType") == "plotData":
                    analytics_result["plotData"] = [result]  # Wrap in array for consistency
                elif result.get("responseType") == "table":
                    analytics_result["tableData"] = result
                else:  # text or fallback
                    analytics_result["content"] = result.get("content", "No content available")
                
                # Serialize the analytics_result to a JSON string
                analytics_result_json = json.dumps(analytics_result)
                
                # Update the job status to COMPLETED with result. Writes to
                # DynamoDB (authoritative, polled by the UI) with completedAt,
                # and best-effort notifies AppSync if still configured.
                success = update_job_status(
                    job_id=job_id,
                    status="COMPLETED",
                    user_id=user_id,
                    result=analytics_result_json
                )

                if success:
                    logger.info(f"Successfully updated job status to COMPLETED with result: {job_id}")
                else:
                    logger.error(f"Failed to update job status for job: {job_id}")
                
                # Return the updated job record (without exposing userId)
                return {
                    "jobId": job_id,
                    "status": "COMPLETED",
                    "query": job_record.get("query"),
                    "createdAt": job_record.get("createdAt"),
                    "result": analytics_result
                }
                
            except Exception as e:
                # Handle result processing error (this is different from query processing error)
                error_msg = f"Error processing analytics result: {str(e)}"
                logger.error(error_msg)
                processing_error = e
        
        # Failure path - all retries failed or result processing failed
        if processing_error:
            # Stored on the job, which its owner reads back: the exception's class
            # or AWS error code, not its text, which for an AWS error names this
            # function's role. The full text is logged here.
            logger.error(
                f"Agent query processing failed for job {job_id}: {processing_error}"
            )
            error_msg = (
                "Agent query processing failed: "
                f"{caller_safe_error_summary(processing_error)}. "
                f"The detail is logged under job {job_id}."
            )
            
            # Update the job status to FAILED. Writes to DynamoDB (authoritative,
            # polled by the UI) with completedAt, and best-effort notifies AppSync
            # if still configured.
            success = update_job_status(
                job_id=job_id,
                status="FAILED",
                user_id=user_id,
                error=error_msg
            )

            if success:
                logger.info(f"Successfully updated job status to FAILED: {job_id}")
            else:
                logger.error(f"Failed to update job status for job: {job_id}")
            
            return {
                "statusCode": 500,
                "body": error_msg
            }
        
    except ClientError as e:
        logger.error(f"DynamoDB error: {str(e)}")
        return {
            "statusCode": 500,
            "body": f"Database error: {str(e)}"
        }
    except Exception as e:
        logger.error(f"Error processing request: {str(e)}")
        return {
            "statusCode": 500,
            "body": f"Error processing request: {str(e)}"
        }
