# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""CustomerManagedKmsKeyGrantCheckFunction: Custom::CustomerManagedKmsKeyCloudFrontGrantCheck.

The resource exists only with a supplied ``CustomerManagedKmsKeyArn``
(``Check: CloudFrontDecryptGrant``) and has a ``DistributionArn`` only with
``WebUIHosting=CloudFront``. ``WebUIBucket`` is encrypted with the deployment's key
and CloudFront reads it through origin access control, so the key policy must let
the distribution call ``kms:Decrypt``. The stack adds that statement to the key it
creates, but cannot edit a supplied key's policy, so this check reads the policy once
the distribution exists (its ARN is not known any earlier) and fails the stack
operation, naming the statement to add, when no statement grants it. It fails only
when it is sure: a policy it cannot read, or a statement with a condition it does not
model, passes with the reason logged at WARNING, because refusing a key that does
work would block a valid deployment. See :func:`cloudfront_grant_verdict`.

The creation-time key check (``CustomerManagedKmsKeyCheckG2``) is the
``kms-key-check`` mode of the image bootstrap, which exists before either key. This
check runs after the distribution, long after the key exists, so it is an image
function of its own and its log group is encrypted with the deployment's key.

Under the custom-resource contract (``idp_common.cfn.custom_resource``):

* Create and Update compute the verdict; a refusal fails the request with its
  reason. During an update's rollback the policy is not read again and the request
  passes, because a rollback restores what was accepted before.
* A Delete removes nothing in any stack status: the check holds no state.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
from typing import Any, Callable, Dict, List, Optional, Tuple

from botocore.exceptions import ClientError

from idp_common.cfn import custom_resource

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

SUCCESS = custom_resource.SUCCESS
FAILED = custom_resource.FAILED

#: ``Check`` property value of the CloudFront grant check.
CLOUDFRONT_GRANT_CHECK = "CloudFrontDecryptGrant"

CLOUDFRONT_GRANT_MISSING = (
    "CustomerManagedKmsKeyArn: the key policy of {key} does not let this "
    "stack's CloudFront distribution ({dist}) use kms:Decrypt. WebUIBucket is "
    "encrypted with this key, so the Web UI would answer 403. Add this "
    "statement to the key policy and deploy again: {statement} "
    "(docs/customer-managed-kms-key.md)."
)

CLOUDFRONT_GRANT_DENIED = (
    "CustomerManagedKmsKeyArn: the key policy of {key} denies this stack's "
    "CloudFront distribution ({dist}) kms:Decrypt (statement {sid}). WebUIBucket "
    "is encrypted with this key, so the Web UI would answer 403. Remove or narrow "
    "that statement (docs/customer-managed-kms-key.md)."
)

_YES, _NO, _UNKNOWN = "yes", "no", "unknown"


def cloudfront_statement(distribution_arn: str) -> Dict[str, Any]:
    """The key-policy statement the docs ask for, for this distribution's account.

    Scoped to the account's distributions rather than to this one: on a new
    stack a refusal rolls the distribution back, so its ARN is useless to the
    operator, and the next attempt creates a distribution with a new id. The
    bucket policy of ``WebUIBucket`` is what limits reads to this distribution.
    """
    parts = distribution_arn.split(":")
    partition = parts[1] if len(parts) > 1 else "aws"
    account = parts[4] if len(parts) > 4 else ""
    suffix = "amazonaws.com.cn" if partition == "aws-cn" else "amazonaws.com"
    return {
        "Sid": "Allow CloudFront to read the Web UI bucket",
        "Effect": "Allow",
        "Principal": {"Service": f"cloudfront.{suffix}"},
        "Action": "kms:Decrypt",
        "Resource": "*",
        "Condition": {
            "ArnLike": {
                "AWS:SourceArn": f"arn:{partition}:cloudfront::{account}:distribution/*"
            }
        },
    }


def _as_list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else [value]


def _principal(statement: Dict[str, Any]) -> str:
    if "NotPrincipal" in statement:
        return _UNKNOWN
    principal = statement.get("Principal")
    if principal == "*":
        return _YES
    if not isinstance(principal, dict):
        return _NO
    if "*" in _as_list(principal.get("AWS", [])):
        return _YES
    services = [str(v).lower() for v in _as_list(principal.get("Service", []))]
    return _YES if any(v.startswith("cloudfront.") for v in services) else _NO


def _matches_any(value: str, patterns: Any) -> bool:
    return any(
        fnmatch.fnmatchcase(value.lower(), str(p).lower()) for p in _as_list(patterns)
    )


def _action(statement: Dict[str, Any]) -> str:
    if "NotAction" in statement:
        return _NO if _matches_any("kms:Decrypt", statement["NotAction"]) else _YES
    return _YES if _matches_any("kms:Decrypt", statement.get("Action", [])) else _NO


def _resource(statement: Dict[str, Any], key_arn: str) -> str:
    if "NotResource" in statement:
        return _NO if _matches_any(key_arn, statement["NotResource"]) else _YES
    return _YES if _matches_any(key_arn, statement.get("Resource", [])) else _NO


def _condition(statement: Dict[str, Any], distribution_arn: str) -> str:
    """Whether the statement's conditions hold for a CloudFront read by
    ``distribution_arn``: only ``aws:SourceArn`` and ``aws:SourceAccount`` under
    the string and ARN operators are modelled; anything else is unknown."""
    condition = statement.get("Condition") or {}
    if not isinstance(condition, dict):
        return _UNKNOWN
    account = distribution_arn.split(":")[4] if distribution_arn.count(":") >= 5 else ""
    context = {"aws:sourcearn": distribution_arn, "aws:sourceaccount": account}
    verdict = _YES
    for operator, clauses in condition.items():
        op = str(operator)
        if op.endswith("IfExists"):
            op = op[: -len("IfExists")]
        if ":" in op or not isinstance(clauses, dict):
            return _UNKNOWN
        for key, expected in clauses.items():
            actual = context.get(str(key).lower())
            if actual is None:
                return _UNKNOWN
            values = [str(v) for v in _as_list(expected)]
            if op in ("StringEquals", "ArnEquals"):
                held = actual in values
            elif op == "StringEqualsIgnoreCase":
                held = actual.lower() in [v.lower() for v in values]
            elif op in ("StringLike", "ArnLike"):
                held = any(fnmatch.fnmatchcase(actual, v) for v in values)
            elif op in ("StringNotEquals", "ArnNotEquals"):
                held = actual not in values
            elif op in ("StringNotLike", "ArnNotLike"):
                held = not any(fnmatch.fnmatchcase(actual, v) for v in values)
            else:
                return _UNKNOWN
            if not held:
                verdict = _NO
    return verdict


def cloudfront_grant_verdict(
    policy: Dict[str, Any], key_arn: str, distribution_arn: str
) -> Tuple[str, str]:
    """``(SUCCESS | FAILED, reason)``: does ``policy`` let CloudFront, reading
    for ``distribution_arn``, call ``kms:Decrypt`` on ``key_arn``?

    Refuses only when sure. An unconditional matching ``Deny`` refuses; a
    matching ``Allow`` passes; a statement whose principal or conditions are
    not modelled passes with the reason saying so; no candidate refuses.
    """
    statements = [
        s for s in _as_list(policy.get("Statement", [])) if isinstance(s, dict)
    ]
    granted: List[str] = []
    possible: List[str] = []
    for i, statement in enumerate(statements):
        sid = str(statement.get("Sid", f"#{i + 1}"))
        parts = [
            _principal(statement),
            _action(statement),
            _resource(statement, key_arn),
            _condition(statement, distribution_arn),
        ]
        if statement.get("Effect") == "Deny":
            # An explicit deny wins over any allow, wherever it sits.
            if all(p == _YES for p in parts):
                return FAILED, CLOUDFRONT_GRANT_DENIED.format(
                    key=key_arn, sid=sid, dist=distribution_arn
                )
            continue
        if statement.get("Effect") != "Allow" or _NO in parts:
            continue
        (granted if all(p == _YES for p in parts) else possible).append(sid)
    if granted:
        return SUCCESS, f"The key policy grants CloudFront kms:Decrypt ({granted[0]})"
    if possible:
        return SUCCESS, (
            "Could not confirm that the key policy grants CloudFront kms:Decrypt: "
            f"statement(s) {', '.join(possible)} may, under conditions this check "
            "does not evaluate. If the Web UI answers 403, add the statement in "
            "docs/customer-managed-kms-key.md."
        )
    return FAILED, CLOUDFRONT_GRANT_MISSING.format(
        key=key_arn,
        dist=distribution_arn,
        statement=json.dumps(cloudfront_statement(distribution_arn)),
    )


def decide_cloudfront_grant(
    request_type: str,
    props: Dict[str, Any],
    stack_status: Callable[[], Optional[str]],
    get_key_policy: Callable[[str], Dict[str, Any]],
) -> Tuple[str, str]:
    """``(status, reason)`` for one Create or Update of the grant check.

    ``stack_status()`` is the owning stack's status, ``None`` when it cannot be
    read; ``get_key_policy(arn)`` returns the parsed default key policy and raises
    ``ClientError`` when it cannot be read.
    """
    key_arn = str(props.get("KeyArn") or "")
    distribution_arn = str(props.get("DistributionArn") or "")
    if not key_arn:
        return FAILED, "KeyArn is required"
    if not distribution_arn:
        # WebUIHosting=APIGateway: no distribution reads the bucket.
        return SUCCESS, "The Web UI is not served through CloudFront; nothing to check"
    if request_type == "Update":
        # An unreadable status is not a rollback, so the check runs.
        status = stack_status() or ""
        if "ROLLBACK" in status:
            # Never fail a rollback: it restores what was accepted before.
            return SUCCESS, f"Stack is {status}; not re-checking"
    try:
        policy = get_key_policy(key_arn)
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "error")
        return SUCCESS, (
            f"Could not read the key policy of {key_arn} ({code}), so the CloudFront "
            "grant was not checked. If the Web UI answers 403, add the statement in "
            "docs/customer-managed-kms-key.md."
        )
    return cloudfront_grant_verdict(policy, key_arn, distribution_arn)


def get_key_policy(key_arn: str, region: str) -> Dict[str, Any]:
    kms = custom_resource.client("kms", region)
    return json.loads(kms.get_key_policy(KeyId=key_arn, PolicyName="default")["Policy"])


def check(request: custom_resource.Request) -> custom_resource.Created:
    """Create and Update: the verdict, logged, and raised when it refuses."""
    props = request.properties
    region = custom_resource.region_of(request.event)
    status, reason = decide_cloudfront_grant(
        request.request_type,
        props,
        lambda: request.status,
        lambda arn: get_key_policy(arn, region),
    )
    # The verdict is the only record of why the check passed or failed: the
    # response body is not logged. Every verdict is logged at WARNING, because a
    # pass may mean "the policy could not be read" or "a condition was not
    # evaluated", and the stack's default LogLevel is WARN.
    logger.warning("%s: %s", status, reason)
    if status == FAILED:
        raise custom_resource.CustomResourceError(reason)
    stack = str(props.get("StackName") or request.stack_name or "stack")
    return custom_resource.Created(
        physical_id=f"{stack}-kms-key-cloudfront-grant-check",
        data={"KeyArn": str(props.get("KeyArn") or "")},
        reason=reason,
    )


def handler(event, context):
    props = event.get("ResourceProperties") or {}
    # Not the whole event: it carries the presigned ResponseURL.
    logger.info(
        "%s %s KeyArn=%r DistributionArn=%r",
        event.get("RequestType"),
        event.get("LogicalResourceId"),
        props.get("KeyArn", ""),
        props.get("DistributionArn", ""),
    )
    return custom_resource.run(event, context, create=check, remove_created=None)
