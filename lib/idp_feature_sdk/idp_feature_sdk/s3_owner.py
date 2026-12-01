# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Confirm the owner of the per-account artifacts bucket.

The bucket ``ensure_artifacts_bucket`` resolves has a fixed name,
``idp-accelerator-artifacts-<account>-<region>``. S3 bucket names are global, so
the name alone does not establish which account owns a bucket that already
exists. These helpers confirm it: every request to that bucket carries the
caller's account id as ``ExpectedBucketOwner``, which S3 answers with 403 when
the bucket belongs to any other account.

This is a mirror of the bucket-ownership helpers in
``idp_sdk._core.s3_security``. This package is deliberately self-contained
(boto3 only, no ``idp_sdk`` dependency), the same reason
``pack.apply_enforce_ssl_only`` is a copy, so the logic is duplicated rather
than imported. Fix both copies together.
"""

from __future__ import annotations

from typing import Any, Optional

import boto3

DEFAULT_ARTIFACTS_BUCKET_PREFIX = "idp-accelerator-artifacts-"
_EXPECTED_OWNER_PARAM = "ExpectedBucketOwner"


class BucketNotOwnedError(RuntimeError):
    """An existing bucket is not owned by the caller's account."""

    def __init__(self, bucket: str, account_id: str, detail: str = "") -> None:
        self.bucket = bucket
        self.account_id = account_id
        message = (
            f"S3 bucket {bucket} is not owned by this account ({account_id}), so "
            "nothing is read from or written to it. S3 gives the same answer when "
            "this identity lacks s3:ListBucket on a bucket the account does own."
        )
        if detail:
            message = f"{message} ({detail})"
        super().__init__(message)


def default_artifacts_bucket(account_id: str, region: str) -> str:
    """The per-account artifacts bucket name for ``account_id`` in ``region``."""
    return f"{DEFAULT_ARTIFACTS_BUCKET_PREFIX}{account_id}-{region}"


def default_bucket_owner(
    bucket: str,
    region: str,
    *,
    account_id: Optional[str] = None,
    sts_client: Any = None,
) -> Optional[str]:
    """Return the account that must own ``bucket``, or None when no rule applies.

    The rule covers the caller's own default artifacts bucket: when ``bucket`` is
    ``idp-accelerator-artifacts-<caller account>-<region>``, the caller's account
    must own it. A bucket with any other name, however it was chosen, is the
    operator's choice and may be shared across accounts, so it returns None and
    is used as before. The rule is keyed on the name: ``--bucket-basename`` that
    produces this account's default name gets the check. STS is called only when
    the name has the default prefix.
    """
    if not bucket or not bucket.startswith(DEFAULT_ARTIFACTS_BUCKET_PREFIX):
        return None
    if account_id is None:
        sts = sts_client or boto3.client("sts", region_name=region)
        account_id = sts.get_caller_identity()["Account"]
    if bucket == default_artifacts_bucket(account_id, region):
        return account_id
    return None


def bind_expected_bucket_owner(s3_client: Any, bucket: str, account_id: str) -> None:
    """Send ``ExpectedBucketOwner=account_id`` on every request to ``bucket``.

    Applied to each operation of ``s3_client`` whose input accepts the parameter
    (``CreateBucket`` is the one used here that does not) and whose ``Bucket`` is
    ``bucket``, including the requests a managed transfer (``upload_file``,
    ``download_file``) and a paginator issue. A value the caller set explicitly is
    kept. Binding the same bucket twice registers one handler, so the first
    account bound wins. A client with no botocore event system (a test stub) is
    left as it is.
    """
    events = getattr(getattr(s3_client, "meta", None), "events", None)
    if events is None:
        return

    def _add_expected_owner(params, model, **_kwargs):
        if params.get("Bucket") != bucket:
            return
        if _EXPECTED_OWNER_PARAM not in model.input_shape.members:
            return
        params.setdefault(_EXPECTED_OWNER_PARAM, account_id)

    events.register(
        "provide-client-params.s3.*",
        _add_expected_owner,
        unique_id=f"idp-expected-bucket-owner-{bucket}",
    )


def is_forbidden(exc: BaseException) -> bool:
    """True when ``exc`` is an S3 403 (how a bucket-owner mismatch is answered)."""
    response = getattr(exc, "response", None) or {}
    code = str(response.get("Error", {}).get("Code", ""))
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code in ("403", "AccessDenied", "Forbidden") or status == 403


def confirm_bucket_owner(s3_client: Any, bucket: str, account_id: str) -> None:
    """Confirm with an owner-checked ``HeadBucket`` that ``account_id`` owns ``bucket``.

    Used before handing the bucket to a tool that uploads to it and cannot take
    ``ExpectedBucketOwner`` itself (``sam package``).

    Raises:
        BucketNotOwnedError: S3 answered 403.
        Exception: Any other S3 error, unchanged.
    """
    try:
        s3_client.head_bucket(Bucket=bucket, ExpectedBucketOwner=account_id)
    except Exception as exc:
        if is_forbidden(exc):
            raise BucketNotOwnedError(bucket, account_id) from exc
        raise
