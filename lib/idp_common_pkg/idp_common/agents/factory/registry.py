# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Global agent factory registry.

This module provides a pre-configured global instance of IDPAgentFactory with all
available agents registered. Import `agent_factory` to access registered agents.

Example:
    from idp_common.agents.factory import agent_factory

    # List available agents
    agents = agent_factory.list_available_agents()

    # Create an agent
    agent = agent_factory.create_agent("analytics-20250813-v0", config=config)
"""

import logging

from ...chat_session_agents import OPT_IN_CODE_INTELLIGENCE
from ..analytics.agent import create_analytics_agent
from ..code_intelligence.agent import create_code_intelligence_agent
from ..error_analyzer.agent import create_error_analyzer_agent
from ..external_mcp.registration import external_mcp_agents
from ..quick_start.agent import create_quick_start_agent

# from ..sample_calculator.agent import create_sample_calculator_agent  # Commented out - kept as reference for developers
from .agent_factory import IDPAgentFactory

logger = logging.getLogger(__name__)

# Create global factory instance. The External MCP agents are not registered
# here: each stack's come from its own secret, read for the stack the current call
# serves (``external_mcp.registration``), so one process serving several stacks
# gives each only its own.
agent_factory = IDPAgentFactory(dynamic_agents=external_mcp_agents)

# Register analytics agent
agent_factory.register_agent(
    agent_id="Analytics-Agent",
    agent_name="Analytics Agent",
    agent_description="""
    Converts natural language questions into SQL queries and generates visualizations from document data.
    This agent has access to many databases within the IDP system, including metering databases which track
    the document processing volume and statistics, document-specific tables for different classes of documents,
    entity-specific information like names of people, numbers, and other entities extracted from documents,
    as well as evaluation tables which include confidence scores for extracted entities as well as
    accuracy metrics for evaluation jobs computed against provided ground truth data.
    """,
    creator_func=create_analytics_agent,
    sample_queries=[
        "How many input and output tokens have I processed in each of the last 10 days?",
        "What are the most common document types processed?",
        "In extracted W2 forms, what is the average state tax paid?",
    ],
)

# Register error analyzer agent
agent_factory.register_agent(
    agent_id="Error-Analyzer-Agent",
    agent_name="Error Analyzer Agent",
    agent_description="""
    Provides intelligent error analysis and troubleshooting capabilities for the GenAI IDP system.
    This agent analyzes CloudWatch logs and DynamoDB operations to identify system issues,
    performance bottlenecks, and provides actionable recommendations for resolution.
    Capabilities include error pattern detection, and root cause analysis.
    """,
    creator_func=create_error_analyzer_agent,
    sample_queries=[
        "Analyze recent errors in document processing",
        "Investigate CloudWatch errors in the last 6 hours",
        "Find DynamoDB throttling issues",
        "Validate system performance and identify bottlenecks",
    ],
)

# Register Code Intelligence Agent (always available, hardcoded)
agent_factory.register_agent(
    agent_id="Code-Intelligence-Agent",
    agent_name="Code Intelligence Agent",
    agent_description="""
    Provides code intelligence for the IDP repository 
    (aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws).
    Can answer GENERIC questions about code structure, implementation details, architecture decisions,
    and help developers understand the codebase.
    
    IMPORTANT SECURITY RESTRICTIONS:
    This agent connects to an external public MCP server and has strict security guardrails.
    It can ONLY answer generic questions about codebase architecture and structure.
    """,
    creator_func=create_code_intelligence_agent,
    sample_queries=[
        "What is this repository about?",
        "Explain the agent architecture in this codebase",
        "How does the document processing workflow work?",
        "What are the main components of the system?",
        "What AWS services does this solution use?",
        "How is the Lambda function structured?",
    ],
    opt_in=OPT_IN_CODE_INTELLIGENCE,
)

# Register Quick Start Agent
agent_factory.register_agent(
    agent_id="Quick-Start-Agent",
    agent_name="Quick Start Agent",
    agent_description="""
    Guides a new user from a plain-language description of their document type to
    a runnable IDP configuration and an optional labeled synthetic test set.
    Authors a document-class schema (reusing a catalog template when one fits),
    creates a config version, and — on explicit user confirmation — enqueues
    synthetic document generation to build an evaluation test set. Ideal for
    onboarding and cold-start setup when the user has only a description or a few
    example documents.
    """,
    creator_func=create_quick_start_agent,
    sample_queries=[
        "Help me set up IDP for processing auto insurance claims",
        "I have invoices with vendor, amount, and due date — get me started",
        "Bootstrap a config for employee paystubs and make some test documents",
        "Create a document type for medical discharge summaries",
    ],
)

# Register sample_calculator agent - COMMENTED OUT for production use
# Kept as reference pattern for developers
# agent_factory.register_agent(
#     agent_id="sample-calculator-dev-v1",
#     agent_name="Sample Calculator Agent",
#     agent_description="Simple development agent with calculator tool",
#     creator_func=create_sample_calculator_agent,
#     sample_queries=[
#         "Calculate 25 * 4 + 10",
#         "What is the square root of 144?",
#         "Help me solve 15% of 200",
#     ],
# )
