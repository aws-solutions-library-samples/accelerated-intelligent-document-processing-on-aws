# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Reveal protected values in review, and protect a reviewer's edits again.

A profile whose documents hold tokens in place of values (the PII Anonymization
extension's tokenize-and-restore mode) names a provider Lambda in its
``value_protection`` section. This resolver is the only route from the web UI to
that provider. It serves two operations:

``revealProtectedValues(objectKey, content, pageIds)``
    Returns ``content`` (the section JSON the review screen shows) with each token
    replaced by its value, plus short-lived URLs for the original page images.

``protectReviewEdits(objectKey, edits)``
    Converts values a reviewer typed in the real-values view back to tokens before
    the draft is saved, minting a token for a value the vault does not hold.

Both require, in this order, a role that reviews documents, the ``PiiRevealer``
group, the document in the caller's configuration scope (and, for a caller without
Test Studio, not a Test Studio run's), and a profile with value protection enabled. The provider records every reveal; nothing here logs a
value.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional

import boto3

from idp_common import document_scope
from idp_common.cognito_groups import groups_from_claim
from idp_common.config import get_config

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_dynamodb = boto3.resource("dynamodb")
_lambda = boto3.client("lambda")
_scope_cache: Dict[str, Any] = {}

#: The permission group, on top of a role group.
REVEAL_GROUP = "PiiRevealer"
#: The roles that can open a document in review.
REVIEW_ROLES = ("Admin", "Author", "Reviewer")
#: Upper bound on the page images one reveal signs.
MAX_PAGES = 200
#: A page id becomes part of an S3 key, so it is held to a plain identifier.
PAGE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
#: Upper bound on the edits one call converts.
MAX_EDITS = 500

_LAMBDA_ARN = re.compile(
    r"^arn:(?P<partition>[a-z-]+):lambda:(?P<region>[a-z0-9-]+):(?P<account>\d{12}):"
    r"function:[A-Za-z0-9_-]{1,140}$"
)


def _unauthorized(message: str) -> PermissionError:
    return PermissionError(f"Unauthorized: {message}")


def _groups(event: Dict[str, Any]) -> List[str]:
    claims = (event.get("identity") or {}).get("claims") or {}
    return groups_from_claim(claims.get("cognito:groups"))


def _caller(event: Dict[str, Any]) -> Dict[str, str]:
    identity = event.get("identity") or {}
    claims = identity.get("claims") or {}
    return {
        "sub": str(claims.get("sub") or identity.get("sub") or ""),
        "username": str(
            identity.get("username") or claims.get("cognito:username") or ""
        ),
    }


def _require_groups(event: Dict[str, Any]) -> None:
    groups = set(_groups(event))
    if not groups & set(REVIEW_ROLES):
        raise _unauthorized("revealing protected values needs a review role")
    if REVEAL_GROUP not in groups:
        logger.warning("Denied a reveal: the caller is not in %s", REVEAL_GROUP)
        raise _unauthorized(
            f"revealing protected values needs the {REVEAL_GROUP} group"
        )


def _tracking_table() -> Any:
    return _dynamodb.Table(os.environ["TRACKING_TABLE"])


def _provider_arn(object_key: str) -> Optional[str]:
    """The provider the document's profile names, or ``None`` when it names none."""
    version = document_scope.tracked_config_version(_tracking_table(), object_key)
    if document_scope.is_absent(version):
        raise _unauthorized("no tracked document has that key")
    config = get_config(version=version or None, as_model=False)
    section = config.get("value_protection") or {}
    if not section.get("enabled"):
        return None
    arn = str(section.get("arn") or "")
    match = _LAMBDA_ARN.match(arn)
    expected_region = os.environ.get("AWS_REGION", "")
    expected_account = os.environ.get("AWS_ACCOUNT_ID", "")
    if (
        not match
        or (expected_region and match.group("region") != expected_region)
        or (expected_account and match.group("account") != expected_account)
    ):
        # The IAM grant only reaches functions tagged idp:feature-id in this
        # account; refusing here keeps the error a clear one.
        logger.error(
            "value_protection.arn is not a Lambda function in this account and Region"
        )
        raise RuntimeError("The profile's value protection provider is misconfigured")
    return arn


def _invoke(arn: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    response = _lambda.invoke(
        FunctionName=arn,
        InvocationType="RequestResponse",
        Payload=json.dumps(payload).encode("utf-8"),
    )
    body = response["Payload"].read()
    if response.get("FunctionError"):
        logger.error(
            "The value protection provider failed (%s)", response["FunctionError"]
        )
        raise RuntimeError("The value protection provider failed")
    result = json.loads(body or b"{}")
    if not isinstance(result, dict):
        raise RuntimeError("The value protection provider returned no object")
    return result


def _parse_json(value: Any, name: str) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{name} must be JSON") from exc
    return value


def _enforce_document_scope(event: Dict[str, Any], object_key: str) -> None:
    """Refuse unless the caller may read the document.

    The document must be in the caller's configuration scope, and a caller without
    Test Studio is refused a document a Test Studio run submitted, as every other
    read of a document refuses it (``document_scope``), with the same message.
    """
    document_scope.require_document_scope(
        event,
        [object_key],
        users_table_name=os.environ.get("USERS_TABLE_NAME", ""),
        dynamodb=_dynamodb,
        tracking_table=_tracking_table,
        cache=_scope_cache,
    )
    document_scope.assert_not_hidden_test_run_document(
        document_scope.caller_claims(event), object_key, tracking_table=_tracking_table
    )


def reveal(event: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    # Authorization first, so a caller without the group or the document's scope is
    # refused as such, whatever the arguments, rather than getting a 400.
    _require_groups(event)
    object_key = str(args.get("objectKey") or "")
    if not object_key:
        raise ValueError("objectKey is required")
    _enforce_document_scope(event, object_key)
    content = _parse_json(args.get("content"), "content")
    requested = [str(p) for p in (args.get("pageIds") or [])]
    # Every id is checked, not only the first MAX_PAGES, so a bad one is refused
    # wherever it sits; the images are then capped and the answer says so.
    if not all(PAGE_ID_RE.match(p) for p in requested):
        raise ValueError("pageIds must be plain page identifiers")
    page_ids = requested[:MAX_PAGES]
    arn = _provider_arn(object_key)
    if arn is None:
        return {"status": "not_protected"}
    caller = _caller(event)
    result = _invoke(
        arn,
        {
            "action": "reveal",
            "documentId": object_key,
            "content": content,
            "pageIds": page_ids,
            "caller": caller,
        },
    )
    logger.info(
        "Revealed protected values for a document (caller sub %s)", caller["sub"]
    )
    return {
        "status": result.get("status", "error"),
        "content": result.get("content"),
        "pageImages": result.get("pageImages") or {},
        "detokenization": result.get("detokenization"),
        # Pages past MAX_PAGES get no original image; zero when none were cut.
        "pageImagesOmitted": max(0, len(requested) - MAX_PAGES),
    }


def protect_edits(event: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    _require_groups(event)
    object_key = str(args.get("objectKey") or "")
    if not object_key:
        raise ValueError("objectKey is required")
    _enforce_document_scope(event, object_key)
    edits = _parse_json(args.get("edits"), "edits")
    if not isinstance(edits, list) or len(edits) > MAX_EDITS:
        raise ValueError(f"edits must be a list of at most {MAX_EDITS} entries")
    cleaned = []
    for edit in edits:
        if not isinstance(edit, dict) or not isinstance(edit.get("value"), str):
            raise ValueError("each edit needs a string value")
        cleaned.append(
            {"value": edit["value"], "previous": str(edit.get("previous") or "")}
        )
    arn = _provider_arn(object_key)
    if arn is None:
        # No tokens: the edits are real values, and returning them in place of
        # tokens would put them into the saved working copy.
        return {"status": "not_protected"}
    result = _invoke(
        arn,
        {
            "action": "tokenize",
            "documentId": object_key,
            "edits": cleaned,
            "caller": _caller(event),
        },
    )
    if result.get("status") in ("expired", "unavailable"):
        return {"status": result["status"]}
    tokens = result.get("tokens")
    if not isinstance(tokens, list) or len(tokens) != len(cleaned):
        raise RuntimeError(
            "The value protection provider returned the wrong number of tokens"
        )
    return {"status": "ok", "tokens": tokens}


_OPERATIONS = {
    "revealProtectedValues": reveal,
    "protectReviewEdits": protect_edits,
}


def lambda_handler(event: Dict[str, Any], _context: Any) -> Dict[str, Any]:
    field = (event.get("info") or {}).get("fieldName")
    # Never the event itself, at any level: its arguments carry the section content
    # to reveal and the real values a reviewer typed.
    logger.debug(
        "Operation %s with arguments %s",
        field,
        sorted((event.get("arguments") or {}).keys()),
    )
    operation = _OPERATIONS.get(str(field))
    if operation is None:
        raise ValueError(f"Unknown operation {field!r}")
    return operation(event, event.get("arguments") or {})
