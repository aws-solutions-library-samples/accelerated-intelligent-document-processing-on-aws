# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Document versions resolver.

Serves the document version-history API fields:

- ``listDocumentVersions(objectKey)`` — run records for a document, newest first
- ``getDocumentVersion(objectKey, runId)`` — one run record incl. pinned files
- ``compareDocumentVersions(objectKey, runIdA, runIdB)`` — section-level diff of
  two runs' extraction results (read via manifest-pinned S3 VersionIds)
- ``deleteDocumentVersion(objectKey, runId)`` — Admin-only; removes the run
  record, its manifest, and its pinned S3 object versions

and the document-attribute lookup fields (#1851), which read the same tracking
table and apply the same configuration scope:

- ``lookupDocumentsByAttribute(key, value, limit, nextToken)`` — the documents
  whose indexed attribute ``key`` holds ``value``, limited to the caller's scope
  (``idp_common.attribute_lookup.lookup_documents``)
- ``listIndexedAttributeKeys`` — the attribute keys the stack indexes

and the document's durable history (IDP-0015), under the same document scope and
Test Studio rule as the version fields:

- ``listDocumentHistory(objectKey, kind, limit, nextToken)`` — history entries,
  newest first, then the pre-upgrade (legacy) history
  (``idp_common.document_history.list_history``). ``HITL_TABLE_NAME`` names the
  review queues' table the legacy phase reads; without it (a headless stack) that
  part is skipped.

A "version" is an immutable record of one successful processing run: the
workflow tracker snapshots the S3 VersionId of every output object into a
per-run manifest (``<key>/runs/<run_id>/manifest.json``) and writes a run item
(``PK=doc#<key>, SK=run#<run_id>``) to the tracking table. Because the output
bucket is versioned, ``GetObject(key, VersionId)`` returns that run's exact
bytes even after later runs overwrite the objects.
"""

import json
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

import boto3

from idp_common import (
    attribute_lookup,
    document_history,
    document_scope,
    page_tokens,
    testrun_documents,
)
from idp_common.cognito_groups import groups_from_claim
from idp_common.docs_service import create_document_service
from idp_common.document_versions import (
    delete_run_artifacts,
    load_run_manifest,
    manifest_version_map,
)
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

s3_client = boto3.client("s3")
document_service = create_document_service()
_dynamodb = boto3.resource("dynamodb")
# Per-container cache of callers' configuration scopes (see config_scope).
_user_scope_cache: Dict[str, Any] = {}

output_bucket = os.environ.get("OUTPUT_BUCKET")
# Lists the documents stored beneath a key, whose object versions a version delete
# must leave alone (document_versions.nested_document_keys).
input_bucket = os.environ.get("INPUT_BUCKET")


def _caller_groups(event) -> List[str]:
    groups = groups_from_claim(
        (event.get("identity") or {}).get("claims", {}).get("cognito:groups")
    )
    return list(groups)


def _as_float(value: Any) -> Optional[float]:
    """Coerce a stored DynamoDB number to a GraphQL Float, preserving null.

    DynamoDB returns numbers as ``Decimal``, which this resolver's
    ``json.dumps(..., default=str)`` would emit as a quoted string — a Float
    field would then arrive at the UI as ``"0.85"``. ``None`` stays ``None``
    (not scored) rather than becoming 0.0.
    """
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _shape_processing_issues(section: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Shape a run section's stored issues to the GraphQL ProcessingIssue type.

    Only the displayed fields are returned; the stored ``details`` blob (a
    JSON string that can be large) is intentionally dropped — it is not part of
    the GraphQL type and the version panel never renders it.
    """
    return [
        {
            "stage": issue.get("stage"),
            "severity": issue.get("severity"),
            "code": issue.get("code"),
            "message": issue.get("message"),
            "rootCause": issue.get("rootCause"),
            # Written by `idp_common.models.serialize_issue_list` from the issue's
            # `details.lower_bound`: the issue's count is "at least N" (#772).
            "lowerBound": issue.get("lowerBound"),
            # Written the same way from `details.extracted_instance_count`: how
            # many records extraction returned for a records-missing issue (#753).
            "extractedCount": issue.get("extractedCount"),
        }
        for issue in section.get("ProcessingIssues") or []
    ]


def _shape_version(item: Dict[str, Any]) -> Dict[str, Any]:
    """Shape a run item into the GraphQL DocumentVersion type."""
    sections = [
        {
            "Id": s.get("Id"),
            "PageIds": s.get("PageIds", []),
            "Class": s.get("Class"),
            "OutputJSONUri": s.get("OutputJSONUri"),
            # Confidence in the section's CLASS. Coerced to float because
            # DynamoDB hands back a Decimal, which this resolver's
            # json.dumps(default=str) would emit as a quoted string for a
            # GraphQL Float field. None when the run was not scored.
            "Confidence": _as_float(s.get("Confidence")),
            # Per-section quality data snapshotted by create_document_run. The
            # UI's "Low Confidence Fields" count and section Status read these,
            # so dropping them here makes every historical section look clean.
            # Runs recorded before these were snapshotted have no such keys —
            # emit empty lists rather than null so the UI's Array.isArray()
            # checks behave the same as on the live document.
            "ConfidenceThresholdAlerts": s.get("ConfidenceThresholdAlerts") or [],
            # Snapshotted beside the alerts (#1527); same allow-list hazard.
            "MissingRequiredFields": s.get("MissingRequiredFields") or [],
            "ProcessingIssues": _shape_processing_issues(s),
            # Multi-instance count, snapshotted by create_document_run. This
            # allow-list is explicit, so a key omitted here is silently dropped
            # from every historical view — the same way the confidence alerts
            # were once lost (see CHANGELOG). Runs recorded before this existed
            # have no such key; 0 means "undetermined", matching the live doc.
            "InstanceCount": int(s.get("InstanceCount") or 0),
            # Exclusion flags, snapshotted by create_document_run. Same allow-list
            # hazard: omitted here, a historical excluded section loses its
            # "Skipped" badge and reads as an unexplained empty section.
            "Excluded": bool(s.get("Excluded", False)),
            "ExclusionReason": s.get("ExclusionReason"),
        }
        for s in item.get("Sections", []) or []
    ]
    pages = [
        {
            "Id": p.get("Id"),
            "Class": p.get("Class"),
            "ImageUri": p.get("ImageUri"),
            "ReviewImageUri": p.get("ReviewImageUri") or None,
            "TextUri": p.get("TextUri"),
            "OcrPageDataUri": p.get("OcrPageDataUri"),
            # Classification signals snapshotted by create_document_run. Like the
            # section allow-list above, an omitted key here is silently dropped
            # from every historical view.
            "ClassConfidence": _as_float(p.get("ClassConfidence")),
            "ClassReason": p.get("ClassReason") or None,
            "ClassCandidates": [
                {
                    "Class": c.get("Class"),
                    "Probability": _as_float(c.get("Probability")),
                }
                for c in p.get("ClassCandidates") or []
            ],
            "Boundary": p.get("Boundary") or None,
        }
        for p in item.get("Pages", []) or []
    ]
    return {
        "RunId": item.get("RunId") or item.get("SK", "").replace("run#", ""),
        "ObjectKey": item.get("ObjectKey"),
        "CompletionTime": item.get("CompletionTime"),
        "QueuedTime": item.get("QueuedTime"),
        "WorkflowStartTime": item.get("WorkflowStartTime"),
        "WorkflowExecutionArn": item.get("WorkflowExecutionArn"),
        "ConfigVersion": item.get("ConfigVersion"),
        "PageCount": item.get("PageCount"),
        "FileCount": item.get("FileCount"),
        "ManifestUri": item.get("ManifestUri"),
        "SummaryReportUri": item.get("SummaryReportUri"),
        "EvaluationReportUri": item.get("EvaluationReportUri"),
        "Metering": item.get("Metering"),
        "Sections": sections,
        "Pages": pages,
    }


def list_document_versions(object_key: str) -> List[Dict[str, Any]]:
    runs = document_service.list_document_runs(object_key)
    return [_shape_version(r) for r in runs]


def get_document_version(object_key: str, run_id: str) -> Optional[Dict[str, Any]]:
    run = document_service.get_document_run(object_key, run_id)
    if not run:
        return None
    version = _shape_version(run)
    # Include the manifest's pinned files so clients can fetch exact bytes.
    manifest = load_run_manifest(s3_client, output_bucket, object_key, run_id)
    if manifest:
        version["Files"] = [
            {
                "Key": f.get("key"),
                "VersionId": f.get("version_id"),
                "Size": f.get("size"),
            }
            for f in manifest.get("files", [])
        ]
    return version


def _load_section_results(
    object_key: str, run: Dict[str, Any], run_id: str
) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Load each section's extraction result for a run, pinned to the run's
    manifest VersionIds. Keyed by section id.

    Returns ``(results, unavailable)``. A section whose result object the run's
    manifest does not pin is UNAVAILABLE for that run and is never read: the
    current object at that key is whatever was written last, by a later run or an
    edit, so reading it would report another write as this run's output. An
    unversioned bucket's ``"null"`` VersionId is a pin like any other.
    """
    manifest = load_run_manifest(s3_client, output_bucket, object_key, run_id)
    version_map = manifest_version_map(manifest) if manifest else {}
    results: Dict[str, Dict[str, Any]] = {}
    unavailable: List[Dict[str, Any]] = []
    for section in run.get("Sections", []) or []:
        uri = section.get("OutputJSONUri") or ""
        if not uri.startswith("s3://"):
            continue
        bucket, _, key = uri[5:].partition("/")
        version_id = version_map.get(key)
        if not version_id:
            logger.warning(
                f"Section {section.get('Id')} of run {run_id} has no pinned result "
                f"version; reporting it unavailable rather than reading the current "
                f"object"
            )
            unavailable.append(
                {"id": str(section.get("Id")), "class": section.get("Class")}
            )
            continue
        get_kwargs: Dict[str, Any] = {"Bucket": bucket, "Key": key}
        if version_id != "null":
            get_kwargs["VersionId"] = version_id
        try:
            response = s3_client.get_object(**get_kwargs)
            data = json.loads(response["Body"].read().decode("utf-8"))
        except Exception as e:
            logger.warning(f"Could not load section result {uri} (run {run_id}): {e}")
            continue
        results[str(section.get("Id"))] = {
            "class": section.get("Class"),
            "result": data.get("inference_result", data),
        }
    return results, unavailable


def _diff_values(path: str, a: Any, b: Any, changes: List[Dict[str, Any]]) -> None:
    """Recursively diff two JSON values, appending leaf-level changes."""
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            child = f"{path}.{k}" if path else str(k)
            if k not in a:
                changes.append({"path": child, "type": "added", "b": b[k]})
            elif k not in b:
                changes.append({"path": child, "type": "removed", "a": a[k]})
            else:
                _diff_values(child, a[k], b[k], changes)
    elif isinstance(a, list) and isinstance(b, list):
        # Intentional shallow list handling: emit a single length_changed marker
        # and diff only the common prefix (zip stops at the shorter list). This
        # keeps the version-comparison summary concise; elements beyond the
        # shorter length are not itemized by design.
        if len(a) != len(b):
            changes.append(
                {"path": path, "type": "length_changed", "a": len(a), "b": len(b)}
            )
        for i, (av, bv) in enumerate(zip(a, b)):
            _diff_values(f"{path}[{i}]", av, bv, changes)
    elif a != b:
        changes.append({"path": path, "type": "changed", "a": a, "b": b})


def compare_document_versions(
    object_key: str, run_id_a: str, run_id_b: str
) -> Dict[str, Any]:
    """
    Compare the extraction results of two runs section-by-section.

    Sections are matched by classification (falling back to section id) since
    section ids/boundaries can differ between runs.
    """
    run_a = document_service.get_document_run(object_key, run_id_a)
    run_b = document_service.get_document_run(object_key, run_id_b)
    if not run_a or not run_b:
        missing = run_id_a if not run_a else run_id_b
        raise ValueError(f"Version not found: {missing}")

    results_a, unavailable_a = _load_section_results(object_key, run_a, run_id_a)
    results_b, unavailable_b = _load_section_results(object_key, run_b, run_id_b)
    # A section either run cannot account for is left out of the comparison, by its
    # match key, instead of being reported "only in" the other run or diffed
    # against bytes that are not that run's.
    unavailable_keys = {
        entry.get("class") or entry["id"] for entry in unavailable_a + unavailable_b
    }

    def by_match_key(results: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        keyed = {}
        for section_id, entry in results.items():
            match_key = entry.get("class") or section_id
            # First occurrence wins; duplicate classes fall back to class#id
            if match_key in keyed:
                match_key = f"{match_key}#{section_id}"
            keyed[match_key] = entry
        return keyed

    keyed_a = by_match_key(results_a)
    keyed_b = by_match_key(results_b)

    sections = []
    for match_key in sorted(set(keyed_a) | set(keyed_b)):
        if match_key in unavailable_keys or match_key.split("#", 1)[0] in (
            unavailable_keys
        ):
            continue
        entry_a = keyed_a.get(match_key)
        entry_b = keyed_b.get(match_key)
        if entry_a and not entry_b:
            sections.append(
                {"section": match_key, "status": "only_in_a", "changes": []}
            )
        elif entry_b and not entry_a:
            sections.append(
                {"section": match_key, "status": "only_in_b", "changes": []}
            )
        else:
            changes: List[Dict[str, Any]] = []
            _diff_values("", entry_a["result"], entry_b["result"], changes)
            sections.append(
                {
                    "section": match_key,
                    "status": "changed" if changes else "identical",
                    "changes": changes,
                }
            )

    return {
        "objectKey": object_key,
        "runIdA": run_id_a,
        "runIdB": run_id_b,
        "configVersionA": run_a.get("ConfigVersion"),
        "configVersionB": run_b.get("ConfigVersion"),
        "completionTimeA": run_a.get("CompletionTime"),
        "completionTimeB": run_b.get("CompletionTime"),
        "identical": not unavailable_keys
        and all(s["status"] == "identical" for s in sections),
        "sections": sections,
        # Sections left out because a run's manifest does not pin their result.
        "unavailableSections": {"a": unavailable_a, "b": unavailable_b},
    }


def delete_document_version(object_key: str, run_id: str) -> bool:
    run = document_service.get_document_run(object_key, run_id)
    if not run:
        raise ValueError(f"Version not found: {run_id}")

    # Guard against deleting the CURRENT (newest) version. Its manifest pins the
    # IsLatest S3 object versions — i.e. the live document's current outputs —
    # and delete_run_artifacts hard-deletes them (no delete marker), which would
    # destroy the document the detail page reads via plain GetObject. The UI
    # already disables this, but the mutation must enforce it server-side since a
    # direct API/SDK call bypasses the UI. run_id is timestamp-prefixed, so the
    # lexicographically-greatest run_id is the newest.
    runs = document_service.list_document_runs(object_key)
    if runs:
        newest_run_id = max(
            r.get("RunId") or r.get("SK", "").replace("run#", "") for r in runs
        )
        if run_id == newest_run_id:
            raise ValueError(
                "Cannot delete the current (most recent) version. Reprocess the "
                "document to create a newer version first, or delete the whole "
                "document instead."
            )

    # Without the input bucket the delete cannot tell this document's pinned
    # versions from those of a document stored beneath its key, and a version
    # delete is permanent, so refuse rather than fall back to the wider scope.
    if not input_bucket:
        raise RuntimeError("INPUT_BUCKET environment variable is not set")

    # Reclaim storage first (pinned object versions + manifest), then the record.
    delete_run_artifacts(
        s3_client, output_bucket, object_key, run_id, input_bucket=input_bucket
    )
    document_service.delete_document_run(object_key, run_id)
    return True


#: Groups that may look documents up by attribute: the groups whose document
#: list is the scope-filtered listing. A Reviewer or Annotator sees documents
#: through their review work rather than the list, so a lookup is not theirs.
_LOOKUP_GROUPS = frozenset({"Admin", "Author", "Viewer"})
_LOOKUP_PAGING_OPERATION = "lookupDocumentsByAttribute"


def _indexed_attribute_keys() -> List[str]:
    return attribute_lookup.load_indexed_keys(
        os.environ.get("CONFIGURATION_TABLE_NAME")
    )


def _list_indexed_attribute_keys(event) -> Dict[str, Any]:
    if not _caller_groups(event):
        logger.warning("Denied listIndexedAttributeKeys: caller has no group")
        raise PermissionError("Unauthorized: an assigned group is required")
    return {"keys": _indexed_attribute_keys()}


def _lookup_documents_by_attribute(event, args: Dict[str, Any]) -> Dict[str, Any]:
    groups = set(_caller_groups(event))
    if not groups & _LOOKUP_GROUPS:
        logger.warning(
            "Denied lookupDocumentsByAttribute: caller's groups %s", sorted(groups)
        )
        raise PermissionError(
            "Unauthorized: lookupDocumentsByAttribute requires the Admin, Author or "
            "Viewer group"
        )
    # The caller's configuration scope, failing closed (None for an Admin).
    scope = document_scope.resolve_caller_scope(
        document_scope.caller_claims(event),
        users_table_name=os.environ.get("USERS_TABLE_NAME", ""),
        dynamodb=_dynamodb,
        cache=_user_scope_cache,
    )
    key = args.get("key")
    raw_value = args.get("value")
    if not isinstance(key, str) or raw_value is None:
        raise ValueError("key and value are required")
    # AWSJSON: the value arrives JSON-encoded, so 1, "1" and true stay distinct.
    if isinstance(raw_value, str):
        try:
            value = json.loads(raw_value)
        except ValueError as e:
            raise ValueError("value must be a JSON string, number or boolean") from e
    else:
        value = raw_value
    # The token is sealed and bound to the caller and to this key and value: its
    # position is the last lookup item READ, which can be a document the scope
    # left out, so a readable token would name it.
    claims = document_scope.caller_claims(event)
    principal = page_tokens.principal_from_claims(claims)
    try:
        listing = {"key": key, "value": attribute_lookup.normalise_value(value)}
        start = None
        if args.get("nextToken"):
            try:
                start = page_tokens.unseal(
                    args["nextToken"],
                    operation=_LOOKUP_PAGING_OPERATION,
                    principal=principal,
                    listing=listing,
                ).get("k")
            except page_tokens.PageTokenRefused:
                raise ValueError("BAD_CURSOR: nextToken is not valid") from None
        page = attribute_lookup.lookup_documents(
            _dynamodb.Table(os.environ["TRACKING_TABLE"]),
            key,
            value,
            indexed_keys=_indexed_attribute_keys(),
            allowed_config_versions=scope,
            # A Viewer holding neither Admin nor Author has no Test Studio, so a
            # Test Studio run's document is left out of their lookup, as it is of
            # their document list.
            hide_test_run_documents=not testrun_documents.may_read_test_run_documents(
                groups
            ),
            limit=int(args.get("limit") or 50),
            exclusive_start_key=start,
        )
    except attribute_lookup.LookupValueError as e:
        # The message names the key or the problem, never the value.
        raise ValueError(str(e)) from e
    next_token = None
    if page.last_key:
        next_token = page_tokens.seal(
            {"k": page.last_key},
            operation=_LOOKUP_PAGING_OPERATION,
            principal=principal,
            listing=listing,
        )
    return {"documents": page.documents, "nextToken": next_token}


_HISTORY_PAGING_OPERATION = "listDocumentHistory"
# Per-container DynamoDB wrappers of the history read, by table name.
_history_clients: Dict[str, Any] = {}


def _history_client(table_name: str):
    client = _history_clients.get(table_name)
    if client is None:
        from idp_common.dynamodb.client import DynamoDBClient

        client = DynamoDBClient(table_name=table_name)
        _history_clients[table_name] = client
    return client


def list_document_history(event, object_key: str, args: Dict[str, Any]):
    """One page of the document's history. The caller's scope was checked first.

    Every group in scope reads every entry, review notes included. The token is
    sealed and bound to the caller, the document and the kind.
    """
    kind = document_history.HistoryKind.parse(args.get("kind"))
    principal = page_tokens.principal_from_claims(document_scope.caller_claims(event))
    listing = {"objectKey": object_key, "kind": kind.value}
    position = None
    if args.get("nextToken"):
        try:
            position = page_tokens.unseal(
                args["nextToken"],
                operation=_HISTORY_PAGING_OPERATION,
                principal=principal,
                listing=listing,
            )
        except page_tokens.PageTokenRefused:
            raise ValueError("BAD_CURSOR: nextToken is not valid") from None
    hitl_table = os.environ.get("HITL_TABLE_NAME")
    read = document_history.list_history(
        _history_client(os.environ["TRACKING_TABLE"]),
        object_key,
        kind,
        # Default 50, at most 200 (``reader.clamp_limit``).
        args.get("limit"),
        position,
        hitl=_history_client(hitl_table) if hitl_table else None,
        s3=s3_client,
    )
    next_token = None
    if read.next_position is not None:
        next_token = page_tokens.seal(
            read.next_position,
            operation=_HISTORY_PAGING_OPERATION,
            principal=principal,
            listing=listing,
        )
    return {
        "entries": [entry.to_api() for entry in read.entries],
        "nextToken": next_token,
    }


def handler(event, context):
    logger.info(
        "Document versions resolver invoked: %s",
        json.dumps(sanitize_event_for_logging(event, extra_deny_keys=("value",))),
    )
    field = event.get("info", {}).get("fieldName", "")
    args = event.get("arguments", {}) or {}
    if field == "listIndexedAttributeKeys":
        return _list_indexed_attribute_keys(event)
    if field == "lookupDocumentsByAttribute":
        return _lookup_documents_by_attribute(event, args)

    if not output_bucket:
        raise Exception("OUTPUT_BUCKET environment variable is not set")
    object_key = args.get("objectKey")
    if not object_key:
        raise ValueError("objectKey is required")

    # Every field here acts on one document's run history, and two of them return
    # the document's extracted values (a version's sections, and the per-field
    # changes between two runs), so the caller's configuration scope must cover the
    # document. Admins skip the lookup; a refusal is a 403.
    document_scope.require_document_scope(
        event,
        [object_key],
        users_table_name=os.environ.get("USERS_TABLE_NAME", ""),
        dynamodb=_dynamodb,
        tracking_table=lambda: _dynamodb.Table(os.environ["TRACKING_TABLE"]),
        cache=_user_scope_cache,
    )
    # A document a Test Studio run submitted is not shown to a caller without Test
    # Studio (a Viewer or Reviewer), so its run history is refused to them too.
    document_scope.assert_not_hidden_test_run_document(
        document_scope.caller_claims(event),
        object_key,
        tracking_table=lambda: _dynamodb.Table(os.environ["TRACKING_TABLE"]),
    )

    if field == "listDocumentHistory":
        return list_document_history(event, object_key, args)
    if field == "listDocumentVersions":
        return list_document_versions(object_key)
    if field == "getDocumentVersion":
        return get_document_version(object_key, args["runId"])
    if field == "compareDocumentVersions":
        result = compare_document_versions(object_key, args["runIdA"], args["runIdB"])
        # AWSJSON field: return as a JSON string
        return json.dumps(result, default=str)
    if field == "deleteDocumentVersion":
        # Destructive: permanently removes pinned S3 object versions. Admin only.
        if "Admin" not in _caller_groups(event):
            raise PermissionError(
                "Unauthorized: deleteDocumentVersion requires Admin group"
            )
        return delete_document_version(object_key, args["runId"])

    raise ValueError(f"Unknown field: {field}")
