# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Review results tool: what reviewers submitted on a queue's questionnaire.

The tool holds no result logic. It checks who is asking, then invokes the stack's
review queues resolver, the one place results are read, with
``listDocumentReviewResults`` (every result of the document's current processing)
or ``getReviewResult`` (one review cycle's). The invoke carries no identity, which
the resolver runs as a system Admin, so the tool is admitted only to Admins
(``mcp_access.MCP_TOOL_POLICY``), as the REST operations are.

It only reads. Nothing here, or anywhere in the MCP server, answers a
questionnaire, completes or rejects an item; people do that in the web UI or
through the REST API, and the resolver refuses those operations from a direct
invoke.

A result's answers are what a person typed or chose. They are returned as data
under ``results``, which the handler's provenance envelope names, with a notice
that says so; this module never logs them.
"""

import json
import logging
import os
from typing import Any, Dict, Optional

from idp_common import mcp_access

from .base import NO_CALLER, IDPTool, document_id_from_ref

logger = logging.getLogger(__name__)

#: The tool's name in the MCP tool policy.
TOOL_NAME = "review_results"

#: The longest object key the resolver accepts.
MAX_OBJECT_KEY = 1024

# Created on first use and kept for the life of the container.
_lambda_client: Any = None


def _lambda() -> Any:
    global _lambda_client
    if _lambda_client is None:
        import boto3

        _lambda_client = boto3.client(
            "lambda", region_name=os.environ.get("AWS_REGION")
        )
    return _lambda_client


class ReviewResultFunctionError(Exception):
    """The review queues resolver raised; carries its class name and message."""

    def __init__(self, error_type: str, message: str):
        super().__init__(message)
        self.error_type = error_type


def _invoke(field: str, arguments: Dict[str, Any]) -> Any:
    """One read from the review queues resolver, by direct invoke (no identity)."""
    response = _lambda().invoke(
        FunctionName=os.environ["REVIEW_QUEUES_FUNCTION_ARN"],
        InvocationType="RequestResponse",
        Payload=json.dumps({"info": {"fieldName": field}, "arguments": arguments}),
    )
    body = response["Payload"].read()
    answer = json.loads(body) if body else None
    if response.get("FunctionError"):
        error = answer if isinstance(answer, dict) else {}
        raise ReviewResultFunctionError(
            str(error.get("errorType") or "Error"),
            str(error.get("errorMessage") or "the review queues function failed"),
        )
    # The fields are AWSJSON: the resolver returns them as JSON text.
    return json.loads(answer) if isinstance(answer, str) else answer


def _refusal(message: str) -> Dict[str, Any]:
    return {"success": False, "error": "review_results_failed", "message": message}


class ReviewResultsTool(IDPTool):
    """Read a document's review results, or one review cycle's result."""

    def execute(
        self,
        document_id: Optional[str] = None,
        cycle_id: Optional[str] = None,
        caller: Any = None,
        **kwargs,
    ) -> Dict[str, Any]:
        if caller is None:
            return dict(NO_CALLER)
        try:
            # The handler has made this check; the tool makes it again because it
            # is the component that does the work, and it must refuse before any
            # function is invoked.
            mcp_access.authorize_tool(caller, TOOL_NAME)
        except mcp_access.McpAccessRefused as e:
            return _refusal(str(e))

        if not isinstance(document_id, str) or not document_id.strip():
            return _refusal(
                "document_id is required: the document's object key, or its "
                "s3:// reference."
            )
        if cycle_id is not None and (not isinstance(cycle_id, str) or not cycle_id):
            return _refusal("cycle_id, when given, must be a review cycle id.")
        try:
            object_key = document_id_from_ref(document_id.strip())
        except ValueError as e:
            return _refusal(str(e))
        if not object_key or len(object_key) > MAX_OBJECT_KEY:
            return _refusal("document_id is not a document's object key.")

        try:
            if cycle_id:
                result = _invoke(
                    "getReviewResult", {"objectKey": object_key, "cycleId": cycle_id}
                )
                results = [] if result is None else [result]
            else:
                results = (
                    _invoke("listDocumentReviewResults", {"objectKey": object_key})
                    or []
                )
        except ReviewResultFunctionError as e:
            # The resolver's refusals name a code (BAD_ARGUMENT, ROLE, ...) and no
            # answer, so its message is safe to return.
            logger.warning(f"Review results refused: {e.error_type}")
            return _refusal(str(e))
        except Exception as e:  # noqa: BLE001 - reported to the client as a failure
            logger.error(f"Review results could not be read: {type(e).__name__}")
            return _refusal("The review results could not be read.")

        if not isinstance(results, list):
            logger.error("Review results: the resolver returned no list")
            return _refusal("The review results could not be read.")
        # Counts only: answers are never logged.
        logger.info(f"Review results read: count={len(results)}")
        return {
            "success": True,
            "cycle_id": cycle_id,
            "count": len(results),
            # Each result names its document (content[].key) inside `results`,
            # which the provenance envelope names.
            "results": results,
            "message": (
                f"Read {len(results)} review result(s), oldest first"
                if not cycle_id
                else (
                    "Read the review result"
                    if results
                    else "That review cycle saved no result"
                )
            ),
        }
