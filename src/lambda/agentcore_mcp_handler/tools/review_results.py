# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Review results tool: what reviewers submitted on a queue's questionnaire.

It checks who is asking (Admins only, as the REST operations,
``mcp_access.MCP_TOOL_POLICY``), then reads the results itself, read-only: the
document's result references from its tracking row and each result's row from
the review queue table. Which references are current is decided by
``idp_common.review_queues.results.current_refs``, the rule the service uses.

It reads rather than invoking the review queues resolver because a direct invoke
of that resolver can also answer, complete and administer reviews. The handler's
role may only ``GetItem`` document partitions of the review table, and only the
attributes this module projects, so it cannot read an answers draft, a section
draft or a history note, and it writes nothing. Nothing here, or anywhere in the
MCP server, answers a questionnaire, completes or rejects an item; people do that
in the web UI or through the REST API.

A result's answers are what a person typed or chose. They are returned as data
under ``results``, which the handler's provenance envelope names, with a notice
that says so; this module never logs them.
"""

import json
import logging
import os
from typing import Any, Dict, List, Optional

from idp_common import mcp_access
from idp_common.review_queues import keys
from idp_common.review_queues.results import current_refs

from .base import NO_CALLER, IDPTool, document_id_from_ref

logger = logging.getLogger(__name__)

#: The tool's name in the MCP tool policy.
TOOL_NAME = "review_results"

#: The longest object key the resolver accepts.
MAX_OBJECT_KEY = 1024

#: The attributes this tool reads. The role's IAM condition allows exactly these
#: (with the keys); a projection naming anything else is refused by DynamoDB.
RESULT_PROJECTION = "ResultJson"
ITEM_PROJECTION = "#s, ResultOutcome, CycleId, Queue"

# Created on first use and kept for the life of the container.
_dynamodb: Any = None


def _resource() -> Any:
    global _dynamodb
    if _dynamodb is None:
        import boto3

        _dynamodb = boto3.resource("dynamodb", region_name=os.environ.get("AWS_REGION"))
    return _dynamodb


def _get(table_name: str, key: Dict[str, str], projection: str, names=None) -> Any:
    kwargs: Dict[str, Any] = {
        "Key": key,
        "ProjectionExpression": projection,
        "ConsistentRead": True,
    }
    if names:
        kwargs["ExpressionAttributeNames"] = names
    return _resource().Table(table_name).get_item(**kwargs).get("Item")


def _result(object_key: str, cycle_id: str) -> Optional[Dict[str, Any]]:
    item = _get(
        os.environ["HITL_TABLE_NAME"],
        keys.result_key(object_key, cycle_id),
        RESULT_PROJECTION,
    )
    text = (item or {}).get("ResultJson")
    return json.loads(text) if text else None


def _document_results(object_key: str) -> List[Dict[str, Any]]:
    """The results of the document's current processing, oldest first."""
    row = _get(
        os.environ["TRACKING_TABLE_NAME"],
        {"PK": f"doc#{object_key}", "SK": "none"},
        "ReviewResults",
    )
    refs = [
        {"queue": str(r.get("Queue")), "cycle_id": str(r.get("CycleId"))}
        for r in ((row or {}).get("ReviewResults") or [])
        if isinstance(r, dict) and r.get("CycleId")
    ]
    item = _get(
        os.environ["HITL_TABLE_NAME"],
        keys.item_key(object_key),
        ITEM_PROJECTION,
        names={"#s": "State"},
    )
    results = []
    for ref in current_refs(refs, item):
        result = _result(object_key, ref["cycle_id"])
        if result is None:
            logger.warning("Review results: a referenced result is missing")
            continue
        results.append(result)
    return results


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

        if cycle_id and not keys.CYCLE_ID_RE.match(cycle_id):
            return _refusal("cycle_id, when given, must be a review cycle id.")
        try:
            if cycle_id:
                result = _result(object_key, cycle_id)
                results = [] if result is None else [result]
            else:
                results = _document_results(object_key)
        except Exception as e:  # noqa: BLE001 - reported to the client as a failure
            logger.error(f"Review results could not be read: {type(e).__name__}")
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
