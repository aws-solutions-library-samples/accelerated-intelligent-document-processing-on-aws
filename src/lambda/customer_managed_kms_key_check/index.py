# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Custom::CustomerManagedKmsKeyCheck — keep CustomerManagedKmsKeyArn a
creation-time choice, and check a supplied key before anything uses it.

The main template encrypts its data with one key: the one it creates
(``CustomerManagedEncryptionKey``) when ``CustomerManagedKmsKeyArn`` is empty,
or the supplied key otherwise. Changing that choice on an existing stack would
point every bucket, table, queue, topic, log group and secret at a different key
while the data already written stays encrypted with the old one, and the
application roles would lose their grant on the old one. So the choice is fixed
when the stack is created, and this handler refuses any later change:

* ``Update`` whose ``KeyArn`` differs from the previous value — a change in
  either direction, including clearing it — fails, unless the stack is rolling
  back (the rollback restores the value this resource last accepted).
* ``Create`` with a non-empty ``KeyArn`` while the stack is being *updated*
  fails: that is an existing stack, created before this resource existed with
  its own key, being given a supplied key on upgrade.
* ``Create`` with a non-empty ``KeyArn`` on a new stack checks the key exists,
  is enabled, is a symmetric encrypt/decrypt customer managed key, and is in
  this stack's account and Region, so a wrong ARN fails here with a reason
  instead of deep in a nested stack.

An empty ``KeyArn`` on ``Create`` makes no API call: that is every default
deployment, new or upgraded.

The same function also answers ``Custom::CustomerManagedKmsKeyCloudFrontGrantCheck``
(``Check: CloudFrontDecryptGrant``), which exists only with a supplied key and
has a ``DistributionArn`` only with ``WebUIHosting=CloudFront``. ``WebUIBucket`` is encrypted with the deployment's
key and CloudFront reads it through origin access control, so the key policy
must let the distribution call ``kms:Decrypt``. The stack adds that statement to
the key it creates, but cannot edit a supplied key's policy, so this check reads
the policy once the distribution exists (its ARN is not known any earlier) and
fails the stack operation, naming the statement to add, when no statement grants
it. It fails only when it is sure: a policy it cannot read, or a statement with a
condition it does not model, passes with the reason logged at WARNING, because
refusing a key that does work would block a valid deployment. See
:func:`cloudfront_grant_verdict`.

Under the Terraform custom-resource bridge there is no CloudFormation stack, and
the bridge says so in the stack id it sends (``.../stack/<name>/terraform``), so
the lookup answers ``NO_STACK`` without calling CloudFormation. That matters
where a service control policy denies ``cloudformation:*`` to every principal:
the call would fail with ``AccessDenied`` rather than "does not exist", and a
supplied key would be refused. The ``Update`` rule still
applies there; the "added to an existing stack" rule cannot be decided and is
skipped, and Terraform's own plan guard refuses the deletion of the
deployment's key that setting the variable on an existing module would plan.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
from typing import Any, Callable, Optional, Tuple

import boto3
import cfnresponse
from botocore.config import Config
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_RETRIES = Config(retries={"max_attempts": 8, "mode": "standard"})

SUCCESS = "SUCCESS"
FAILED = "FAILED"

#: The stack-status lookup's answer when there is no CloudFormation stack
#: (the Terraform bridge), as distinct from a lookup that failed.
NO_STACK = "NO_STACK"

#: The last segment of the stack id the Terraform bridge sends
#: (``terraform/bridge/index.py``). A CloudFormation stack id ends in a UUID.
TERRAFORM_STACK_ID_SUFFIX = "/terraform"

CHANGE_REFUSED = (
    "CustomerManagedKmsKeyArn is fixed when the stack is created and cannot be "
    "changed on an existing stack (it was '{old}', this update asks for "
    "'{new}'). Data already written stays encrypted with the key it was written "
    "with, so switching keys would leave it unreadable to the application. "
    "Deploy this update with the parameter's previous value; to use a "
    "different key, deploy a new stack."
)

ADDED_ON_UPGRADE_REFUSED = (
    "CustomerManagedKmsKeyArn can only be set when a stack is created. This "
    "stack already exists and encrypts its data with the key it created, so it "
    "cannot be switched to '{new}' by an update. Deploy this update with the "
    "parameter empty; to use your own key, deploy a new stack."
)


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
    "CloudFront distribution ({dist}) kms:Decrypt (statement {sid}). WebUIBucket is encrypted with this key, so "
    "the Web UI would answer 403. Remove or narrow that statement "
    "(docs/customer-managed-kms-key.md)."
)

_YES, _NO, _UNKNOWN = "yes", "no", "unknown"


def cloudfront_statement(distribution_arn: str) -> dict[str, Any]:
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
        "Sid": "Allow CloudFront to read the IDP Web UI bucket",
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


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def _principal(statement: dict[str, Any]) -> str:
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


def _action(statement: dict[str, Any]) -> str:
    if "NotAction" in statement:
        return _NO if _matches_any("kms:Decrypt", statement["NotAction"]) else _YES
    return _YES if _matches_any("kms:Decrypt", statement.get("Action", [])) else _NO


def _resource(statement: dict[str, Any], key_arn: str) -> str:
    if "NotResource" in statement:
        return _NO if _matches_any(key_arn, statement["NotResource"]) else _YES
    return _YES if _matches_any(key_arn, statement.get("Resource", [])) else _NO


def _condition(statement: dict[str, Any], distribution_arn: str) -> str:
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
    policy: dict[str, Any], key_arn: str, distribution_arn: str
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
    granted: list[str] = []
    possible: list[str] = []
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
    event: dict[str, Any],
    stack_status: Callable[[str], str],
    get_key_policy: Callable[[str], dict[str, Any]],
) -> Tuple[str, str]:
    """``(status, reason)`` for one CloudFront grant check request."""
    request = event["RequestType"]
    if request == "Delete":
        return SUCCESS, "Nothing to clean up"
    props = event.get("ResourceProperties", {})
    key_arn = props.get("KeyArn", "") or ""
    distribution_arn = props.get("DistributionArn", "") or ""
    if not key_arn:
        return FAILED, "KeyArn is required"
    if not distribution_arn:
        # WebUIHosting=APIGateway: no distribution reads the bucket.
        return SUCCESS, "The Web UI is not served through CloudFront; nothing to check"
    if request == "Update":
        try:
            status = stack_status(event["StackId"])
        except Exception as e:  # a rollback is the case to tell apart; else check
            logger.warning("Stack status lookup failed: %s", e)
            status = ""
        if "ROLLBACK" in status:
            # Never fail a rollback: it restores what was accepted before.
            return SUCCESS, f"Stack is {status}; not re-checking"
    try:
        policy = get_key_policy(key_arn)
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "error")
        return SUCCESS, (
            f"Could not read the key policy of {key_arn} ({code}), so the CloudFront "
            "grant was not checked. If the Web UI answers 403, add the statement in "
            "docs/customer-managed-kms-key.md."
        )
    return cloudfront_grant_verdict(policy, key_arn, distribution_arn)


def _key_problem(
    meta: dict[str, Any], key_arn: str, region: str, account: str
) -> Optional[str]:
    """Why the key described by ``meta`` cannot encrypt this stack, or None."""
    arn_parts = key_arn.split(":")
    if len(arn_parts) < 6 or arn_parts[3] != region:
        return f"the key {key_arn} is not in this stack's Region ({region})"
    if meta.get("AWSAccountId") != account:
        return (
            f"the key {key_arn} belongs to account {meta.get('AWSAccountId')}, "
            f"not to this stack's account ({account})"
        )
    if meta.get("KeyManager") != "CUSTOMER":
        return f"the key {key_arn} is an AWS managed key; supply a customer managed key"
    if meta.get("KeySpec") != "SYMMETRIC_DEFAULT":
        return f"the key {key_arn} is {meta.get('KeySpec')}; supply a symmetric (SYMMETRIC_DEFAULT) key"
    if meta.get("KeyUsage") != "ENCRYPT_DECRYPT":
        return f"the key {key_arn} has KeyUsage {meta.get('KeyUsage')}; it must be ENCRYPT_DECRYPT"
    if meta.get("KeyState") != "Enabled":
        return f"the key {key_arn} is {meta.get('KeyState')}; it must be Enabled"
    return None


def decide(
    event: dict[str, Any],
    stack_status: Callable[[str], str],
    describe_key: Callable[[str], dict[str, Any]],
    region: str,
    account: str,
) -> Tuple[str, str]:
    """``(status, reason)`` for one custom-resource request.

    ``stack_status(stack_id)`` returns the stack's status, or ``NO_STACK``;
    it raises when the lookup fails. ``describe_key(arn)`` returns
    ``KeyMetadata`` and raises ``ClientError`` when the key cannot be read.
    """
    request = event["RequestType"]
    if request == "Delete":
        return SUCCESS, "Nothing to clean up"

    new = event.get("ResourceProperties", {}).get("KeyArn", "") or ""

    if request == "Update":
        old = event.get("OldResourceProperties", {}).get("KeyArn", "") or ""
        if old == new:
            return SUCCESS, "CustomerManagedKmsKeyArn unchanged"
        try:
            status = stack_status(event["StackId"])
        except Exception as e:  # fail closed: a change is only allowed in a rollback
            logger.error("Stack status lookup failed: %s", e)
            status = ""
        if "ROLLBACK" in status:
            return SUCCESS, f"Stack is {status}; restoring the previous value"
        return FAILED, CHANGE_REFUSED.format(old=old, new=new)

    # Create
    if not new:
        return SUCCESS, "The stack creates and manages its own key"
    try:
        status = stack_status(event["StackId"])
    except Exception as e:
        return (
            FAILED,
            f"Could not read this stack's status to check CustomerManagedKmsKeyArn: {e}",
        )
    if status.startswith("UPDATE"):
        return FAILED, ADDED_ON_UPGRADE_REFUSED.format(new=new)
    try:
        meta = describe_key(new)
    except ClientError as e:
        return FAILED, (
            f"CustomerManagedKmsKeyArn: cannot describe {new} "
            f"({e.response.get('Error', {}).get('Code', 'error')}). The key must "
            f"exist in this account and Region, and its key policy must allow this "
            f"account's IAM principals to use it."
        )
    problem = _key_problem(meta, new, region, account)
    if problem:
        return FAILED, f"CustomerManagedKmsKeyArn: {problem}."
    return SUCCESS, f"Using the supplied key {new}"


def _stack_status(cfn: Any) -> Callable[[str], str]:
    def lookup(stack_id: str) -> str:
        if stack_id.endswith(TERRAFORM_STACK_ID_SUFFIX):
            return NO_STACK
        try:
            return cfn.describe_stacks(StackName=stack_id)["Stacks"][0]["StackStatus"]
        except ClientError as e:
            message = e.response.get("Error", {}).get("Message", "")
            if (
                e.response.get("Error", {}).get("Code") == "ValidationError"
                and "does not exist" in message
            ):
                return NO_STACK
            raise

    return lookup


def handler(event, context):
    request = event.get("RequestType")
    props = event.get("ResourceProperties", {})
    grant_check = props.get("Check") == CLOUDFRONT_GRANT_CHECK
    logger.info(
        "%s KeyArn=%r%s",
        request,
        props.get("KeyArn", ""),
        f" DistributionArn={props.get('DistributionArn', '')!r}" if grant_check else "",
    )
    status, reason = FAILED, "Unhandled error"
    try:
        region = os.environ["AWS_REGION"]
        account = context.invoked_function_arn.split(":")[4]
        stack_status = _stack_status(boto3.client("cloudformation", config=_RETRIES))
        if grant_check:
            status, reason = decide_cloudfront_grant(
                event,
                stack_status,
                lambda arn: json.loads(
                    boto3.client("kms", config=_RETRIES).get_key_policy(
                        KeyId=arn, PolicyName="default"
                    )["Policy"]
                ),
            )
        else:
            status, reason = decide(
                event,
                stack_status,
                lambda arn: boto3.client("kms", config=_RETRIES).describe_key(
                    KeyId=arn
                )["KeyMetadata"],
                region,
                account,
            )
    except Exception as e:  # report rather than leave CloudFormation waiting
        logger.exception("Check failed")
        reason = f"CustomerManagedKmsKeyArn check failed: {e}"
        if request == "Delete":
            status = SUCCESS
    # The verdict is the only record of why a check passed or failed: the
    # response body is not logged. A refusal, and every CloudFront grant verdict
    # (whose pass may mean "the policy could not be read" or "a condition was
    # not evaluated"), is logged at WARNING so it is visible at the stack's
    # default LogLevel of WARN.
    if grant_check or status == FAILED:
        logger.warning("%s: %s", status, reason)
    else:
        logger.info("%s: %s", status, reason)
    suffix = "kms-key-cloudfront-grant-check" if grant_check else "kms-key-check"
    physical_id = (
        event.get("PhysicalResourceId") or f"{props.get('StackName', 'stack')}-{suffix}"
    )
    cfnresponse.send(
        event,
        context,
        status,
        {"KeyArn": props.get("KeyArn", "")},
        physicalResourceId=physical_id,
        reason=reason,
    )
