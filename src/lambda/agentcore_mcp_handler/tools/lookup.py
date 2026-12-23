# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Attribute lookup tool: the documents whose indexed attribute holds a value (#1851)."""

import logging
import os
from typing import Any, Dict

from .base import NO_CALLER, IDPTool

logger = logging.getLogger(__name__)

#: Most documents one call returns.
MAX_RESULTS = 100
#: Most index pages one call reads. Bounds the work a call can do when the
#: caller's scope leaves most hits out; ``more_available`` then says so.
MAX_INDEX_PAGES = 10


def _typed_value(value: Any, value_type: Any):
    """``(value as its declared type, None)``, or ``(None, problem)``."""
    kind = value_type or "string"
    if kind == "string":
        return (value if isinstance(value, str) else str(value)), None
    text = str(value).strip()
    if kind == "boolean":
        if text.lower() in ("true", "false"):
            return text.lower() == "true", None
        return None, "value_type boolean takes true or false"
    if kind == "number":
        try:
            return (int(text) if text.lstrip("-").isdigit() else float(text)), None
        except ValueError:
            return None, "value_type number takes a number, for example 42 or 12.5"
    return None, "value_type must be string, number or boolean"


class AttributeLookupTool(IDPTool):
    """Find documents by a caller-supplied attribute, within the caller's scope.

    Uses ``idp_common.attribute_lookup.lookup_documents``, the same answer the API
    operation and the SDK give, with the verified caller's configuration scope. A
    document a Test Studio run submitted is never returned
    (``hide_test_run_documents``), whatever the caller's role. It returns no page
    token: a resume position names the last item read, which can
    be a document outside the caller's scope. ``more_available`` says whether a
    narrower query is needed instead.
    """

    def execute(
        self,
        caller: Any = None,
        key: Any = None,
        value: Any = None,
        value_type: Any = None,
        limit: Any = None,
        **kwargs,
    ) -> Dict[str, Any]:
        if caller is None:
            return dict(NO_CALLER)
        from idp_common import attribute_lookup as al

        if not isinstance(key, str) or value is None:
            return {"success": False, "error": "key and value are required"}
        value, problem = _typed_value(value, value_type)
        if problem:
            return {"success": False, "error": problem}
        try:
            wanted = max(1, min(int(limit or 25), MAX_RESULTS))
        except (TypeError, ValueError):
            return {"success": False, "error": "limit must be an integer"}

        import boto3

        dynamodb = boto3.resource("dynamodb", region_name=os.environ.get("AWS_REGION"))
        tracking = dynamodb.Table(os.environ["TRACKING_TABLE_NAME"])
        documents = []
        start = None
        more = False
        try:
            indexed = al.IndexedKeysStore(
                dynamodb.Table(os.environ["CONFIGURATION_TABLE_NAME"])
            ).get()
            for _ in range(MAX_INDEX_PAGES):
                page = al.lookup_documents(
                    tracking,
                    key,
                    value,
                    indexed_keys=indexed,
                    allowed_config_versions=caller.scope,
                    # A Test Studio run's documents are left out for every MCP
                    # caller, whatever its role.
                    hide_test_run_documents=True,
                    limit=al.MAX_LOOKUP_PAGE,
                    exclusive_start_key=start,
                )
                documents.extend(page.documents)
                start = page.last_key
                if len(documents) >= wanted or not start:
                    break
            more = bool(start) or len(documents) > wanted
        except al.LookupValueError as e:
            # The message names the key or the problem, never the value.
            return {"success": False, "error": str(e)}
        # The MCP tools' shared scope rule, applied to what is returned, over the
        # profile each row already carries (no further reads). The lookup above
        # filtered by the same scope; this keeps the tool on the one predicate
        # every MCP document tool uses.
        from idp_common import mcp_access

        profiles = {row["ObjectKey"]: row.get("ConfigVersion") for row in documents}
        visible = set(
            mcp_access.document_keys_in_scope(
                caller, list(profiles), config_version_of=profiles.get
            )
        )
        documents = [row for row in documents if row["ObjectKey"] in visible]
        return {
            "success": True,
            "documents": [
                {
                    "document_id": row["ObjectKey"],
                    "status": row.get("ObjectStatus"),
                    "config_version": row.get("ConfigVersion"),
                    "initial_event_time": row.get("InitialEventTime"),
                    "completion_time": row.get("CompletionTime"),
                    "attributes": row.get("DocumentAttributes") or {},
                }
                for row in documents[:wanted]
            ],
            "more_available": more,
        }
