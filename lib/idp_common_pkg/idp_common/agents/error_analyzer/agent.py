# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Error Analyzer Agent - Enhanced with modular tools.
"""

import logging
from typing import Optional

import boto3
import strands

from idp_common import deployment_env
from idp_common.config import get_config
from idp_common.ui_language import tool_agent_language_instruction

from ..common.config import DEFAULT_AGENT_MODEL_ID
from ..common.cost_metrics import with_cost_hook
from ..common.strands_bedrock_model import create_strands_bedrock_model
from .config import get_error_analyzer_model_id
from .tools import (
    analyze_document_trace,
    analyze_system_performance,
    analyze_workflow_execution,
    fetch_document_record,
    fetch_pipeline_configuration,
    fetch_recent_records,
    retrieve_document_context,
    search_cloudwatch_logs,
    search_performance_issues,
)

logger = logging.getLogger(__name__)


def create_error_analyzer_agent(
    session: Optional[boto3.Session] = None,
    **kwargs,
) -> strands.Agent:
    """
    Creates configured error analyzer agent with AWS integrations.
    Create the Error Analyzer Agent with modular tools.

    Args:
        config: Legacy configuration (deprecated)
        session: Boto3 session
        pattern_config: Pattern configuration containing agents section
        **kwargs: Additional arguments. ``ui_locale``, optional, is the language
            the user's web UI is in; when it is one of the translated UI languages
            the configured prompt gains
            :func:`idp_common.ui_language.tool_agent_language_instruction`, and
            otherwise (the default, English) it is used as configured.
    """
    config = get_config(as_model=True)

    # Create session if not provided
    if session is None:
        session = boto3.Session(region_name=deployment_env.bound_region())

    # Create agent with specific tools - let LLM choose directly
    tools = [
        search_cloudwatch_logs,
        search_performance_issues,
        fetch_document_record,
        fetch_recent_records,
        fetch_pipeline_configuration,
        retrieve_document_context,
        analyze_workflow_execution,
        analyze_document_trace,
        analyze_system_performance,
    ]

    # Get model ID using modern configuration system (reads user-changed values from DynamoDB)
    try:
        model_id = get_error_analyzer_model_id()
    except Exception as e:
        logger.warning(f"Failed to get chat companion model ID, using default: {e}")
        model_id = config.get("default_model_id", DEFAULT_AGENT_MODEL_ID)
    logger.info(f"Model ID: {model_id}")
    bedrock_model = create_strands_bedrock_model(
        model_id=model_id, boto_session=session
    )

    return strands.Agent(
        tools=tools,
        system_prompt=config.agents.error_analyzer.system_prompt
        + tool_agent_language_instruction(kwargs.get("ui_locale")),
        model=bedrock_model,
        hooks=with_cost_hook(kwargs.get("hooks"), "error-analyzer", model_id),
    )
