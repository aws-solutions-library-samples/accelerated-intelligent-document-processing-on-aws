# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Status tool: the processing status of a batch, or of documents named by id.

A batch is read with the SDK's ``batch.get_status``. Documents named by id, such
as the ones a ``reprocess`` by document id queued, which belong to no batch, are
read with ``batch.get_documents_status``, the path ``idp-cli status
--document-id`` and the CLI's reprocess monitor use. A document id is never read
as a batch id.
"""

import logging
import os
from typing import Any, Dict, List, Optional

from idp_common import mcp_access

from .base import (
    BATCH_NOT_FOUND,
    NO_CALLER,
    IDPTool,
    tool_error_text,
    tracking_rows,
)

logger = logging.getLogger(__name__)

# Version marker
TOOL_VERSION = "SDK-v3"
TOOL_UPDATED = "2026-12-24T00:00:00Z"

#: The answer to a call naming neither a batch nor documents, or both.
ONE_IDENTIFIER = {
    "success": False,
    "error": "missing_identifier",
    "message": (
        "Pass exactly one of batch_id or document_ids. Documents a reprocess by "
        "document id queued belong to no batch: pass the document_ids its answer "
        "returned."
    ),
}


def _review_result_fields(review) -> dict:
    """``review_result``, ``review_reason``, ``review_reason_label`` and
    ``review_target`` of a document's latest review result (all None without one)."""
    result = getattr(review, "review_result", None) if review is not None else None
    return {
        "review_result": getattr(result, "value", result),
        "review_reason": getattr(review, "review_reason", None) if result else None,
        "review_reason_label": (
            getattr(review, "review_reason_label", None) if result else None
        ),
        "review_target": getattr(review, "review_target", None) if result else None,
    }


def _named_documents(document_ids: Any) -> List[str]:
    """``document_ids`` as a list: a comma-separated string, or an array."""
    if document_ids is None:
        return []
    values = document_ids.split(",") if isinstance(document_ids, str) else document_ids
    return [str(value).strip() for value in values if str(value).strip()]


def _counts(status: Any) -> Dict[str, int]:
    return {
        "total": status.total,
        "completed": status.completed,
        "in_progress": status.in_progress,
        "failed": status.failed,
        "queued": status.queued,
        "awaiting_review": status.awaiting_review,
    }


def _response(
    identity: Dict[str, Any],
    counts: Dict[str, int],
    all_complete: bool,
    documents: List[Any],
    options: Dict[str, Any],
) -> Dict[str, Any]:
    """The tool's answer, the same shape for a batch and for named documents."""
    response = {
        "success": True,
        **identity,
        "status": counts,
        "progress": {
            "percentage": round(
                (counts["completed"] / counts["total"] * 100)
                if counts["total"] > 0
                else 0,
                2,
            )
        },
        "all_complete": all_complete,
    }
    if counts["awaiting_review"]:
        # Say in words that a person is the blocker: `all_complete` is true and
        # `percentage` stays below 100, which an agent reading only those two
        # fields cannot reconcile (#2022).
        response["message"] = (
            f"Processing finished; {counts['awaiting_review']} document(s) "
            "awaiting human review in the web UI's review queues. They have "
            "no final result until a reviewer completes or rejects them."
        )

    # Add detailed info if requested
    if options.get("detailed"):
        response["documents"] = [
            {
                "document_id": doc.document_id,
                "status": doc.status.value,
                "duration_seconds": doc.duration_seconds,
                # in_review / complete / rejected (review queues), or None
                "review_status": getattr(doc.review_status, "value", doc.review_status),
                # The latest review result. A listing carries no review note:
                # notes may hold personal data and are read per document
                # (status.json, document status).
                **_review_result_fields(getattr(doc, "review", None)),
            }
            for doc in documents
        ]
    return response


class BatchStatusTool(IDPTool):
    """Get processing status for a batch, or for documents named by id"""

    def __init__(self):
        """Initialize with stack name from environment"""
        # Try AWS_STACK_NAME first, then extract from Lambda function name
        self.stack_name = os.environ.get('AWS_STACK_NAME')
        if not self.stack_name:
            lambda_name = os.environ.get('AWS_LAMBDA_FUNCTION_NAME', '')
            # Extract stack name by removing -agentcore-analytics suffix
            if lambda_name.endswith('-agentcore-analytics'):
                self.stack_name = lambda_name.replace('-agentcore-analytics', '')
            else:
                self.stack_name = lambda_name
        logger.info(f"BatchStatusTool initialized with stack_name: {self.stack_name}")

    def execute(
        self,
        batch_id: Optional[str] = None,
        caller: Any = None,
        options: Optional[Dict[str, Any]] = None,
        region: Optional[str] = None,
        document_ids: Any = None,
        **kwargs
    ) -> Dict[str, Any]:
        """Get the status of a batch, or of the named documents, using the IDP SDK"""
        logger.info(f"=== Batch Status Tool ===")
        logger.info(f"Version: {TOOL_VERSION}")
        logger.info(f"Updated: {TOOL_UPDATED}")
        if caller is None:
            return dict(NO_CALLER)
        logger.info(
            f"Parameters: batch_id={batch_id}, document_ids={document_ids}, "
            f"region={region}"
        )

        options = options or {}
        named = _named_documents(document_ids)
        if bool(batch_id) == bool(named):
            return dict(ONE_IDENTIFIER)

        if named:
            return self._documents_status(
                self.stack_name, region, caller, named, options
            )

        try:
            from idp_sdk.client import IDPClient

            # Initialize SDK client
            client = IDPClient(stack_name=self.stack_name, region=region)

            # Call SDK batch.get_status() method
            status = client.batch.get_status(batch_id=batch_id)
            documents = list(getattr(status, "documents", None) or [])
            counts = _counts(status)
            all_complete = status.all_complete

            withholds = mcp_access.withholds_test_run_documents(caller)
            if caller.scope is not None or withholds:
                # Count and list only the documents the caller may see: those in
                # its scope, less a Test Studio run's documents for a caller with
                # no Test Studio role. A batch with none visible is answered
                # exactly as one that does not exist, so the answer does not say
                # whether it does.
                # One tracking-row read per document serves both checks.
                rows = tracking_rows()
                visible = mcp_access.document_keys_in_scope(
                    caller,
                    [doc.document_id for doc in documents],
                    config_version_of=rows.config_version_of,
                )
                if visible and withholds:
                    visible = mcp_access.document_keys_not_withheld(
                        caller,
                        visible,
                        tracking_table=rows.table,
                        item_of=rows.row,
                    )
                allowed = set(visible)
                documents = [d for d in documents if d.document_id in allowed]
                if not documents:
                    from idp_sdk.exceptions import IDPResourceNotFoundError

                    raise IDPResourceNotFoundError(BATCH_NOT_FOUND.format(batch_id=batch_id))
                buckets = [getattr(d.bucket, "value", d.bucket) for d in documents]
                counts = {
                    "total": len(documents),
                    "completed": buckets.count("completed"),
                    "in_progress": buckets.count("running"),
                    "failed": buckets.count("failed"),
                    "queued": buckets.count("queued"),
                    "awaiting_review": buckets.count("awaiting_review"),
                }
                # The SDK's rule, restated over the in-scope subset: settled once
                # nothing is queued or running. A document awaiting human review
                # counts as settled, or an agent polling this waits on a reviewer
                # with no bound (#2022).
                all_complete = (
                    counts["completed"] + counts["failed"] + counts["awaiting_review"]
                    == counts["total"]
                )

            return _response(
                {"batch_id": batch_id}, counts, all_complete, documents, options
            )

        except ValueError as e:
            # Handle NOT_FOUND validation error
            if "NOT_FOUND" in str(e):
                logger.info(f"Batch {batch_id} not yet tracked in system")
                return {
                    "success": True,
                    "batch_id": batch_id,
                    "status": {
                        "total": 0,
                        "completed": 0,
                        "in_progress": 0,
                        "failed": 0,
                        "queued": 0,
                        "awaiting_review": 0
                    },
                    "progress": {
                        "percentage": 0
                    },
                    "all_complete": False,
                    "message": "Batch not yet tracked in system"
                }
            return {
                "success": False,
                "error": tool_error_text(e, operation="MCP status"),
                "batch_id": batch_id
            }
        except Exception as e:
            return {
                "success": False,
                "error": tool_error_text(
                    e,
                    operation="MCP status",
                    caller_facing=[BATCH_NOT_FOUND.format(batch_id=batch_id)],
                ),
                "batch_id": batch_id
            }

    @staticmethod
    def _documents_status(
        stack_name: Optional[str],
        region: Optional[str],
        caller: Any,
        named: List[str],
        options: Dict[str, Any],
    ) -> Dict[str, Any]:
        """The status of the documents named by id, read with
        ``batch.get_documents_status``.

        For a scoped caller, and for one a Test Studio run's documents are withheld
        from, one named document that is not theirs refuses the whole request, as
        ``get_results`` and ``reprocess`` refuse a named document, with the one
        message an out-of-scope document and a missing one share. Leaving it out
        instead would answer for a set the caller did not name.
        """
        try:
            withholds = mcp_access.withholds_test_run_documents(caller)
            if caller.scope is not None or withholds:
                # One tracking-row read per document serves both checks.
                rows = tracking_rows()
                if caller.scope is not None:
                    mcp_access.require_document_keys_in_scope(
                        caller, named, config_version_of=rows.config_version_of
                    )
                if withholds:
                    # A Test Studio run's document, and a key no document is
                    # tracked under, refused as getDocument refuses them to a
                    # caller with no Test Studio role.
                    mcp_access.require_document_keys_not_withheld(
                        caller, named, tracking_table=rows.table, item_of=rows.row
                    )
            from idp_sdk.client import IDPClient

            client = IDPClient(stack_name=stack_name, region=region)
            status = client.batch.get_documents_status(document_ids=named)
            return _response(
                # The ids are the caller's own arguments, echoed so an agent
                # polling the answer can pass them again.
                {"batch_id": None, "document_ids": named},
                _counts(status),
                status.all_complete,
                list(getattr(status, "documents", None) or []),
                options,
            )
        except PermissionError as e:
            logger.warning(f"Document status refused: {e}")
            return {"success": False, "error": str(e), "document_ids": named}
        except Exception as e:
            return {
                "success": False,
                "error": tool_error_text(e, operation="MCP status"),
                "document_ids": named,
            }
