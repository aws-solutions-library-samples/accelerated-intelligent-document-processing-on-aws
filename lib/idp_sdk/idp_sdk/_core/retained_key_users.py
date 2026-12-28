# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What a deleted deployment left behind that is still encrypted with its KMS key.

A deployment's customer-managed key (``CustomerManagedEncryptionKey``) is retained
when the deployment is deleted, and so are several resources it encrypts: the
retained buckets of the main template, the nested ``FeaturePlatformStack``'s
``InstalledFeaturesTable`` and ``ExtensionTerraformStateBucket``, and the nested
workflows stack's tables. An extension
stack's retained bucket (the PII anonymizer's ``RestrictedBucket``) is encrypted
with the host's key too. Scheduling the key's deletion makes every one of them
unreadable once the waiting period ends; a DynamoDB table whose key is pending
deletion becomes ``INACCESSIBLE_ENCRYPTION_CREDENTIALS`` and AWS emails the account
about it.

So before ``delete`` prints the command that schedules the key's deletion, it asks
this module what still uses the key, and names those resources instead. The answer
is read from the resources themselves (a table's ``SSEDescription``, a bucket's
default encryption), not from the template, so it holds for a resource whose key
was changed after deployment and for one the cleanup failed to delete.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List, Optional, Set

logger = logging.getLogger(__name__)

TABLE = "DynamoDB table"
BUCKET = "S3 bucket"

_NOT_FOUND = {
    "ResourceNotFoundException",
    "NoSuchBucket",
    "ServerSideEncryptionConfigurationNotFoundError",
    "NotFoundException",
    "404",
}


def _error_code(exc: Exception) -> str:
    response = getattr(exc, "response", None) or {}
    return str((response.get("Error") or {}).get("Code") or "")


class KeyUsers:
    """Finds the tables and buckets still encrypted with one or more keys.

    ``dynamodb``, ``s3`` and ``kms`` are boto3 clients. Every lookup is cached, so
    checking several keys costs one listing of the account's tables and buckets.
    """

    def __init__(self, dynamodb: Any, s3: Any, kms: Any) -> None:
        self.dynamodb = dynamodb
        self.s3 = s3
        self.kms = kms
        self._key_ids: Dict[str, Optional[str]] = {}
        self._table_keys: Dict[str, Optional[str]] = {}
        self._bucket_keys: Dict[str, Optional[str]] = {}
        self._unreadable: Dict[str, str] = {}

    def _key_id(self, reference: str) -> Optional[str]:
        """The key id a key id, key ARN, alias name or alias ARN refers to."""
        if reference in self._key_ids:
            return self._key_ids[reference]
        key_id: Optional[str] = None
        if ":key/" in reference:
            key_id = reference.rsplit("/", 1)[-1]
        elif "alias/" not in reference and "/" not in reference:
            key_id = reference
        else:
            try:
                key_id = self.kms.describe_key(KeyId=reference)["KeyMetadata"]["KeyId"]
            except Exception as e:  # noqa: BLE001 - an alias that no longer exists
                logger.debug("Key %s not resolved: %s", reference, e)
        self._key_ids[reference] = key_id
        return key_id

    def _resolved(self, what: str, reference: str) -> Optional[str]:
        """:meth:`_key_id`, recording ``what`` as unreadable when the reference
        does not resolve: an alias deleted with its stack, or a DescribeKey the
        caller may not call, says nothing about which key it is."""
        key = self._key_id(reference)
        if key is None:
            self._unreadable[what] = f"its key {reference} could not be resolved"
        return key

    def _table_key(self, name: str) -> Optional[str]:
        if name not in self._table_keys:
            key: Optional[str] = None
            try:
                table = self.dynamodb.describe_table(TableName=name)["Table"]
                # DeleteTable returns before the table is gone, and describe
                # answers until it is, so a table the cleanup has just deleted
                # is DELETING here and uses no key any more.
                if table.get("TableStatus") != "DELETING":
                    arn = (table.get("SSEDescription") or {}).get("KMSMasterKeyArn")
                    key = self._resolved(f"{TABLE} {name}", arn) if arn else None
            except Exception as e:  # noqa: BLE001 - classified below
                if _error_code(e) not in _NOT_FOUND:
                    self._unreadable[f"{TABLE} {name}"] = str(e)
            self._table_keys[name] = key
        return self._table_keys[name]

    def _bucket_key(self, name: str) -> Optional[str]:
        if name not in self._bucket_keys:
            key: Optional[str] = None
            try:
                rules = self.s3.get_bucket_encryption(Bucket=name)[
                    "ServerSideEncryptionConfiguration"
                ].get("Rules", [])
                for rule in rules:
                    default = rule.get("ApplyServerSideEncryptionByDefault") or {}
                    reference = default.get("KMSMasterKeyID")
                    if reference:
                        key = self._resolved(f"{BUCKET} {name}", reference)
                        break
            except Exception as e:  # noqa: BLE001 - classified below
                if _error_code(e) not in _NOT_FOUND:
                    self._unreadable[f"{BUCKET} {name}"] = str(e)
            self._bucket_keys[name] = key
        return self._bucket_keys[name]

    def _prefixed_tables(self, prefix: str) -> List[str]:
        names: List[str] = []
        for page in self.dynamodb.get_paginator("list_tables").paginate():
            names.extend(n for n in page.get("TableNames", []) if n.startswith(prefix))
        return names

    def _prefixed_buckets(self, prefix: str) -> List[str]:
        names: List[str] = []
        token: Optional[str] = None
        while True:
            kwargs: Dict[str, Any] = {"ContinuationToken": token} if token else {}
            page = self.s3.list_buckets(**kwargs)
            names.extend(
                b["Name"]
                for b in page.get("Buckets", [])
                if b.get("Name", "").startswith(prefix)
            )
            token = page.get("ContinuationToken")
            if not token:
                return names

    def find(
        self,
        key_ids: Iterable[str],
        deployment_name: str,
        tables: Iterable[str] = (),
        buckets: Iterable[str] = (),
    ) -> Dict[str, Dict[str, List[str]]]:
        """What still uses each key, as ``{key: {"users": [...], "unchecked": [...]}}``.

        The candidates are ``tables`` and ``buckets`` (the deployment's own retained
        ones, from its resource list) and every table and bucket whose name begins
        with ``<deployment_name>-``, which takes in the nested stacks' resources and
        an extension stack's (``<deployment_name>-feature-<id>``). A candidate that
        belongs to another stack is harmless here: it is named only when it really
        is encrypted with the key, and then it is a reason to keep the key.

        ``users`` reads ``"DynamoDB table <name>"`` or ``"S3 bucket <name>"``.
        ``unchecked`` names what could not be read (an access-denied listing or
        describe), so the caller can say the answer is incomplete rather than that
        nothing uses the key.
        """
        wanted = {k: self._key_id(k) or k for k in key_ids}
        report: Dict[str, Dict[str, List[str]]] = {
            k: {"users": [], "unchecked": []} for k in wanted
        }
        if not wanted:
            return report
        table_names: List[str] = list(dict.fromkeys(t for t in tables if t))
        bucket_names: List[str] = list(dict.fromkeys(b for b in buckets if b))
        listing_errors: List[str] = []
        if deployment_name:
            try:
                table_names += [
                    t
                    for t in self._prefixed_tables(f"{deployment_name}-")
                    if t not in table_names
                ]
            except Exception as e:  # noqa: BLE001 - reported as unchecked
                listing_errors.append(f"the account's DynamoDB tables ({e})")
            try:
                bucket_names += [
                    b
                    for b in self._prefixed_buckets(f"{deployment_name.lower()}-")
                    if b not in bucket_names
                ]
            except Exception as e:  # noqa: BLE001 - reported as unchecked
                listing_errors.append(f"the account's S3 buckets ({e})")
        users: Dict[str, Set[str]] = {k: set() for k in wanted}
        for name in table_names:
            key = self._table_key(name)
            for k, k_id in wanted.items():
                if key and key == k_id:
                    users[k].add(f"{TABLE} {name}")
        for name in bucket_names:
            key = self._bucket_key(name)
            for k, k_id in wanted.items():
                if key and key == k_id:
                    users[k].add(f"{BUCKET} {name}")
        unchecked = listing_errors + sorted(self._unreadable)
        for k in wanted:
            report[k]["users"] = sorted(users[k])
            report[k]["unchecked"] = list(unchecked)
        return report


def key_users(
    region: Optional[str],
    key_ids: Iterable[str],
    deployment_name: str,
    tables: Iterable[str] = (),
    buckets: Iterable[str] = (),
) -> Dict[str, Dict[str, List[str]]]:
    """:meth:`KeyUsers.find` with clients for ``region``. Never raises: a failure
    to start is reported as every key's ``unchecked``."""
    keys = [k for k in key_ids if k]
    try:
        import boto3

        finder = KeyUsers(
            boto3.client("dynamodb", region_name=region),
            boto3.client("s3", region_name=region),
            boto3.client("kms", region_name=region),
        )
        return finder.find(keys, deployment_name, tables, buckets)
    except Exception as e:  # noqa: BLE001 - the caller must not schedule deletion
        logger.warning("Could not check what still uses %s: %s", keys, e)
        return {
            k: {"users": [], "unchecked": [f"the check itself ({e})"]} for k in keys
        }
