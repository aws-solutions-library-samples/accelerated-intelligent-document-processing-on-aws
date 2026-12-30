# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Configuration for External MCP Agent.
"""

from typing import Any, Dict

from idp_common import deployment_env


def get_external_mcp_config() -> Dict[str, Any]:
    """
    Get configuration for External MCP Agent.

    Returns:
        Configuration dictionary with secret name and region
    """
    stack_name = deployment_env.getenv("AWS_STACK_NAME", "IDP")
    return {
        "secret_name": f"{stack_name}/external-mcp-agents/credentials",
        "region": deployment_env.getenv("AWS_REGION", "us-east-1"),
    }
