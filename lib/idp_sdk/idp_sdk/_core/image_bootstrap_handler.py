# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The image bootstrap: the custom resource that fills a stack's image repository.

This module and ``oci_ecr.py`` are the source of ``ImageBootstrapFunction``, the one
function in a stack that is inline ``ZipFile`` code rather than a container image: it
cannot be an image from the repository it fills. The publisher concatenates the two
files (``image_bootstrap_inline.build_inline_code``), dropping the import block
between the ``idp-inline`` markers below, because inline the names it imports are
defined earlier in the same file. So this module, like ``oci_ecr.py``, imports only
the standard library, boto3 and botocore.

One function serves every ``Custom::IdpImageBootstrap`` resource of its stack. The
``Mode`` property says what a resource does:

``preflight``
    Runs before anything else in the stack, so it has no dependencies of its own.
    On Create of a new stack it refuses a stack name longer than
    ``StackNameMaxLength``. On Create and Update it calls ``ListImports`` for each
    export named in ``ExportsChangingThisRelease`` and refuses while any stack
    imports one, naming the importers, because CloudFormation would otherwise find
    the export lock only at the end of the update. It also refuses an
    ``ExternalImageRepositoryUri`` naming the previous release's pattern-stack
    repository, which the upgrade's cleanup deletes with its images. On an update
    (an Update, or the Create of this resource that an upgrade makes) it reads the
    live ``TrackingTableLogicalId`` table with ``DescribeTable`` and refuses when it
    lacks more than one of ``TrackingTableIndexes``, because DynamoDB adds one index
    per update and the table would otherwise fail part-way through; the reason names
    the published release to update through first. ``TrackingTable`` waits for it.
``copy``
    Copies the images the image list names (``SourceBucket``, ``ManifestKey``,
    ``ManifestSha256``; see :func:`source_for`) from the published OCI layout into the stack's repository
    (``RepositoryUri``), byte for byte, skipping what is present. On Update it then
    deletes every image whose digest is in neither the new set nor the set the
    previous properties name, which keeps exactly two generations: the current one
    and the one a rollback returns to. If the previous manifest cannot be read,
    nothing is deleted.
``verify``
    For a customer-owned repository (``ExternalImageRepositoryUri``): checks that
    every image exists there, and fails naming the missing ones. It never writes
    to or deletes from that repository.
``kms-key-check``
    Keeps ``CustomerManagedKmsKeyArn`` (the ``KeyArn`` property) a creation-time
    choice, and checks a supplied key before anything uses it. An Update that
    changes the value, in either direction, is refused unless the stack is rolling
    back. A Create while the stack is being updated is the resource added or renamed
    by an upgrade, so it has no previous value to compare and reads the stack
    instead (``ListStackResources``): on a stack that holds its own key
    (``OwnKeyLogicalId``) a supplied key is refused; on one created with a supplied
    key an empty value is refused, and a key other than the one its tracking table
    (``KeyWitnessLogicalId``) is encrypted with, read with ``DescribeTable``, is
    refused. A Create with a key that passes, on a new stack or an upgraded one,
    checks that the key is an enabled, symmetric, encrypt/decrypt customer managed
    key in this account and Region. The empty default on a new stack reads only the
    stack's status, and under Terraform makes no call. ``KeyArn`` is
    echoed as the ``KeyArn`` attribute, which every reference to a supplied key
    reads, so a refused change fails before anything is re-encrypted. This runs on
    the bootstrap function rather than an image of its own because the image
    repository is encrypted with that key: an image function here would wait for
    the repository, which waits for the check.

Delete is a no-op in every mode and every stack status. On a stack delete the
repository's ``EmptyOnDelete`` removes the images; during a rollback, or when an
update replaces or renames the resource, the images must stay. The stack status is
still read and logged, so the two cases are told apart in the log (not under the
Terraform bridge, whose stack id names no stack). This is the most conservative row
of the custom-resource contract in ``idp_common/cfn/custom_resource.py``, which this
inline code cannot import: it carries its own status read instead, and
``tests/unit/test_image_bootstrap_handler.py::TestContract`` checks every Delete row.

Rollback. CloudFormation sends Update with the previous properties while the stack
is in ``UPDATE_ROLLBACK_IN_PROGRESS``, and the Deletes of resources the failed update
created in ``UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS``. During any
``UPDATE_ROLLBACK*`` status the preflight checks are skipped, and a copy or verify
error is logged and answered with success, because a failed rollback leaves the stack
in ``UPDATE_ROLLBACK_FAILED``; the previous generation's images are still in the
repository, kept by the garbage collection above.

Continuation. A copy that cannot finish before the invocation's deadline invokes this
function again asynchronously with the same event, and only the invocation that
finishes answers CloudFormation. Each invocation re-checks which blobs are present, so
a duplicated delivery costs time, not correctness. The chain's clock starts when the
first invocation does, and the copier's deadline is the earlier of the invocation's
and the chain's (the resource's ``ServiceTimeout`` less ``ANSWER_MARGIN``), so no blob
is started that would finish after CloudFormation stops waiting. The chain stops with
a named failure when too little of that time is left to start another invocation,
when an invocation makes no progress, or when the stack's status changes under it;
and garbage collection is skipped if the status changed during the final invocation.
Under Terraform the bridge waits for one invocation at most (its own 900 s), so a
copy that needs a second one fails the apply there and a re-run continues it.

IAM. The grants the copy needs are attached by a policy created just before the copy
resource, so an ``AccessDenied`` on a Create is retried for ``IAM_RETRY_SECONDS``
before it is reported, as the Terraform bridge does for its own role.

Terraform. The bridge that runs custom resources under Terraform passes a
``StackId`` naming no real stack (``arn:...:stack/<name>/terraform``). The handler
recognises it and makes no CloudFormation call for it, in any mode, so it also works
where every ``cloudformation:`` action is denied; it skips what needs a
CloudFormation stack (the import check, the status checks of a continuation) and
still checks the stack name on Create.

Stack lookups use ``DescribeStacks`` on the owning stack only; nothing here calls
``DescribeStackResources``, which truncates at 100 resources.
"""

import hashlib
import json
import logging
import os
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Set

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

# idp-inline: begin source-only imports
from idp_sdk._core.oci_ecr import (
    DEFAULT_BLOB_BYTES_PER_SECOND,
    DEFAULT_RESERVE_SECONDS,
    DEFAULT_WORKERS,
    MAX_BLOB_ESTIMATE_SECONDS,
    AccessDeniedError,
    Copier,
    OciEcrError,
    S3Source,
    default_ecr_client,
    garbage_collect,
    load_images_manifest,
    parse_repository_uri,
    require_lambda_image_host,
    select_images,
    split_manifest_key,
)

# idp-inline: end source-only imports

LOG = logging.getLogger()
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

MODES = ("preflight", "copy", "verify", "kms-key-check")
#: The last segment of the stack id the Terraform bridge sends
#: (``terraform/bridge/index.py``); a CloudFormation stack id ends in a UUID.
TERRAFORM_STACK_ID_SUFFIX = "/terraform"
KEY_CHANGE_REFUSED = (
    "CustomerManagedKmsKeyArn is fixed when the stack is created and cannot be "
    "changed on an existing stack (it was '{old}', this update asks for "
    "'{new}'). Data already written stays encrypted with the key it was written "
    "with, so switching keys would leave it unreadable to the application. "
    "Deploy this update with the parameter's previous value; to use a "
    "different key, deploy a new stack."
)
KEY_ADDED_ON_UPGRADE_REFUSED = (
    "CustomerManagedKmsKeyArn can only be set when a stack is created. This "
    "stack already exists and encrypts its data with the key it created, so it "
    "cannot be switched to '{new}' by an update. Deploy this update with the "
    "parameter empty; to use your own key, deploy a new stack."
)
KEY_CLEARED_ON_UPGRADE_REFUSED = (
    "CustomerManagedKmsKeyArn is fixed when the stack is created and cannot be "
    "changed on an existing stack. This stack was created with a key you supplied, "
    "and this update leaves the parameter empty, which would switch its data to a "
    "key the stack creates while what is already written stays encrypted with "
    "yours. Deploy this update with the parameter's previous value. Nothing was "
    "changed."
)
#: The previous release's pattern stack kept its images in a repository of its own,
#: which CloudFormation empties and deletes during the upgrade's cleanup.
PATTERN_REPOSITORY_REFUSED = (
    "ExternalImageRepositoryUri names {repo}, the image repository of this stack's "
    "previous pattern stack, which this update deletes with every image in it. Push "
    "the images to a repository of your own (idp-cli publish --ecr-repository), or "
    "leave ExternalImageRepositoryUri empty. Nothing was changed."
)
#: The releases an older stack updates through so that each update adds one tracking-
#: table index (``upgrade.INTERMEDIATE_RELEASES``), and the bucket each Region's
#: published templates are in (CHANGELOG.md's ``## Templates`` list of each).
INDEX_STEP_RELEASES = ("0.5.16", "0.6.16")
PUBLISHED_BUCKETS = {
    "us-west-2": "aws-ml-blog-us-west-2",
    "us-east-1": "aws-ml-blog-us-east-1",
    "eu-central-1": "aws-ml-blog-eu-central-1",
    "ca-central-1": "aws-bigdata-blog-replica-ca-central-1",
}
#: docs/migration-v0618-to-v070.md on the documentation site.
MIGRATION_PAGE = (
    "https://aws-solutions-library-samples.github.io/accelerated-intelligent-"
    "document-processing-on-aws/migration-v0618-to-v070/"
    "#from-v0613-or-earlier-two-updates"
)
CONTINUATION_KEY = "IdpImageBootstrapContinuation"
#: The resource's ServiceTimeout when its properties do not say (CloudFormation's
#: maximum, and what the template sets).
SERVICE_TIMEOUT_SECONDS = 3600
#: Kept free at the end of the chain for the last invocation to put the images,
#: verify them and answer.
ANSWER_MARGIN = 60
#: A backstop on the chain's length in invocations. Each invocation copies for at
#: most its 900 s less the copier's 120 s reserve, so an hour holds five.
MAX_INVOCATIONS = 5
#: Upload threads; the copier's default, a module constant so a test can pin one.
COPY_WORKERS = DEFAULT_WORKERS
#: The upload rate the deadline assumes per blob; the copier's default.
BLOB_BYTES_PER_SECOND = DEFAULT_BLOB_BYTES_PER_SECOND
#: How long an AccessDenied on a Create is retried while a new grant propagates.
IAM_RETRY_SECONDS = 60
IAM_RETRY_INTERVAL = 15
SUCCESS = "SUCCESS"
FAILED = "FAILED"
#: CloudFormation refuses a response body over 4096 bytes; the reason is kept short.
MAX_REASON = 1500
MANIFEST_NAME = "images.json"

_CLIENTS: Dict[str, Any] = {}


class BootstrapError(Exception):
    """A failure whose message is the reason CloudFormation shows."""


class Result:
    """What to answer CloudFormation."""

    def __init__(
        self,
        status: str,
        physical_id: str,
        reason: str,
        data: Optional[Dict[str, str]] = None,
    ):
        self.status = status
        self.physical_id = physical_id
        self.reason = reason
        self.data = data or {}

    def as_dict(self) -> Dict[str, Any]:
        return {
            "Status": self.status,
            "PhysicalResourceId": self.physical_id,
            "Reason": self.reason,
            "Data": self.data,
        }


# --- AWS clients ------------------------------------------------------------------


def region_of(event: Dict[str, Any]) -> str:
    """The stack's Region, from its ARN, else the function's own."""
    parts = str(event.get("StackId", "")).split(":")
    if len(parts) > 3 and parts[2] == "cloudformation" and parts[3]:
        return parts[3]
    return os.environ.get("AWS_REGION", "")


def client(service: str, region: str) -> Any:
    """A client per service, reused across warm invocations; tests replace this."""
    key = f"{service}:{region}"
    if key not in _CLIENTS:
        if service == "ecr":
            _CLIENTS[key] = default_ecr_client(region)
        else:
            # CloudFormation, Lambda and DynamoDB's DescribeTable answer quickly or not
            # at all: a short connect timeout turns a VPC with no route to them into a
            # prompt, named failure.
            fast = service in ("cloudformation", "lambda", "dynamodb")
            _CLIENTS[key] = boto3.client(
                service,
                region_name=region,
                config=Config(
                    connect_timeout=5 if fast else 20,
                    read_timeout=30 if fast else 120,
                    max_pool_connections=64,
                    retries={"mode": "standard", "max_attempts": 3 if fast else 10},
                ),
            )
    return _CLIENTS[key]


def now() -> float:
    return time.time()


# --- the stack ---------------------------------------------------------------------


class Stack:
    """The stack that owns the resource, and its status, read once per invocation."""

    def __init__(self, event: Dict[str, Any]):
        self.stack_id = str(event.get("StackId", ""))
        self.region = region_of(event)
        self._read = False
        self._status: Optional[str] = None
        self._updated = ""
        self.unreadable = False

    def operation(self) -> str:
        """The stack operation in progress, as ``<status>@<last updated time>``.

        Two forward updates both read ``UPDATE_IN_PROGRESS``; the time an update
        started is what tells them apart.
        """
        status = self.status(required=False)
        return f"{status}@{self._updated}" if status else ""

    def refresh(self) -> Optional[str]:
        """The status read again, best effort."""
        self._read = False
        return self.status(required=False)

    def status(self, required: bool = True) -> Optional[str]:
        """The stack status, or ``None`` when no CloudFormation stack has this id.

        With ``required=False`` an unreadable status is also ``None`` (for Delete,
        where it is only logged).

        The Terraform bridge's stack id names no stack, so it is answered as ``None``
        without a call: a Terraform deployment may run where a service control
        policy denies every ``cloudformation:`` action, the functions' roles
        included, and a refused read here would fail the preflight and with it the
        whole apply.
        """
        if self._read:
            return self._status
        if self.stack_id.endswith(TERRAFORM_STACK_ID_SUFFIX):
            self._status, self._updated, self.unreadable = None, "", False
            self._read = True
            return None
        try:
            response = client("cloudformation", self.region).describe_stacks(
                StackName=self.stack_id
            )
            stacks = response.get("Stacks") or []
            self._status = stacks[0].get("StackStatus") if stacks else None
            self._updated = (
                str(stacks[0].get("LastUpdatedTime") or "") if stacks else ""
            )
            self.unreadable = False
        except ClientError as error:
            message = str(error.response.get("Error", {}).get("Message", error))
            if "does not exist" in message:
                self._status = None
            elif required:
                raise BootstrapError(
                    f"cannot read the status of {self.stack_id}: {message}"
                ) from None
            else:
                LOG.warning("cannot read the stack status: %s", message)
                self._status = None
                self.unreadable = True
        except BotoCoreError as error:
            if required:
                raise BootstrapError(
                    f"cannot reach the CloudFormation API ({error}). In a VPC with no "
                    "route to the internet, add an interface endpoint for "
                    f"com.amazonaws.{self.region}.cloudformation."
                ) from None
            LOG.warning("cannot reach the CloudFormation API: %s", error)
            self._status = None
            self.unreadable = True
        self._read = True
        return self._status


def in_rollback(status: Optional[str]) -> bool:
    return bool(status and status.startswith("UPDATE_ROLLBACK"))


def classify_delete(status: Optional[str]) -> str:
    """Why a Delete arrived, read from the stack status, in words for the log."""
    if status is None:
        return (
            "no CloudFormation stack status (Terraform, or the status was unreadable)"
        )
    if status == "DELETE_IN_PROGRESS":
        return "the stack is being deleted; the repository's EmptyOnDelete removes the images"
    if status == "ROLLBACK_IN_PROGRESS":
        return "a failed stack create is rolling back"
    if in_rollback(status):
        return "an update is rolling back; the previous generation keeps its images"
    if status == "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS":
        return (
            "an update replaced or renamed this resource; its successor owns the images"
        )
    return f"unexpected stack status {status}"


# --- helpers ------------------------------------------------------------------------


def stable_physical_id(event: Dict[str, Any]) -> str:
    """The id CloudFormation sent, else one fixed per stack and resource."""
    if event.get("PhysicalResourceId"):
        return str(event["PhysicalResourceId"])
    parts = str(event.get("StackId", "")).split("/")
    stack = parts[1] if len(parts) > 2 else ""
    logical = str(event.get("LogicalResourceId", "image-bootstrap"))
    return f"{stack}-{logical}" if stack else logical


def generation_id(digests: Set[str]) -> str:
    """``images-<16 hex>``, a function of the set of image digests alone."""
    joined = "\n".join(sorted(digests)).encode()
    return "images-" + hashlib.sha256(joined).hexdigest()[:16]


def source_for(props: Dict[str, Any], region: str) -> Optional[S3Source]:
    """The layout named by ``SourceBucket`` and ``ManifestKey``, or ``None`` if empty.

    An empty ``ManifestKey`` means the release carries no image layout, which is the
    case while the publisher builds no images. ``ManifestKey`` is either the
    layout's ``images.json`` (a stack published before the content-addressed copy
    existed, and the ``OldResourceProperties`` of its first update since) or the
    content-addressed ``manifests/sha256-<hex>.json`` the publisher stamps now, which a
    re-publish of the same version cannot replace. The blobs are under the layout
    prefix in both cases.
    """
    key = str(props.get("ManifestKey") or "")
    if not key:
        return None
    bucket = str(props.get("SourceBucket") or "")
    if not bucket:
        raise BootstrapError("ManifestKey is set but SourceBucket is empty")
    split = split_manifest_key(key)
    if split is None:
        raise BootstrapError(
            f"ManifestKey {key!r} names neither an {MANIFEST_NAME} nor a "
            "manifests/sha256-<hex>.json"
        )
    prefix, name = split
    return S3Source(bucket, prefix, s3_client=client("s3", region), manifest_name=name)


def stack_name_of(stack_id: str) -> str:
    """``name`` from ``arn:...:stack/<name>/<uuid>``, else the id itself."""
    parts = stack_id.split("/")
    return parts[1] if len(parts) > 2 else stack_id


def selected_records(source: S3Source, props: Dict[str, Any]) -> List[Dict[str, Any]]:
    stacks = props.get("Stacks")
    if isinstance(stacks, str):
        stacks = [s for s in stacks.split(",") if s]
    records = select_images(
        load_images_manifest(source, props.get("ManifestSha256") or None),
        stacks=stacks or None,
    )
    if not records:
        raise BootstrapError(
            f"no image in {source.describe()}/{source.manifest_name} matches "
            f"Stacks {stacks}"
        )
    return records


def repository(props: Dict[str, Any], region: str) -> Any:
    ref = parse_repository_uri(str(props.get("RepositoryUri") or ""), region)
    suffix = str(props.get("UrlSuffix") or "")
    if not suffix:
        suffix = "amazonaws.com.cn" if region.startswith("cn-") else "amazonaws.com"
    require_lambda_image_host(ref, region, suffix)
    return ref


def chain_limit(props: Dict[str, Any]) -> float:
    """Seconds from the chain's start until its answer is due."""
    try:
        timeout = int(props.get("ServiceTimeout") or SERVICE_TIMEOUT_SECONDS)
    except (TypeError, ValueError):
        timeout = SERVICE_TIMEOUT_SECONDS
    return max(60, min(timeout, SERVICE_TIMEOUT_SECONDS)) - ANSWER_MARGIN


def chain_start(event: Dict[str, Any]) -> float:
    """When the chain's first invocation started (this one's, for the first)."""
    state = event.get(CONTINUATION_KEY) or {}
    return float(state.get("startedAt") or event.get("_idpInvocationStart") or now())


def deadline_of(context: Any, event: Dict[str, Any]) -> Any:
    """The seconds left: the invocation's, or the chain's when that is less."""
    end = chain_start(event) + chain_limit(event.get("ResourceProperties") or {})

    def left() -> float:
        chain = end - now()
        if context is None or not hasattr(context, "get_remaining_time_in_millis"):
            return chain
        return min(context.get_remaining_time_in_millis() / 1000.0, chain)

    return left


# --- the modes ----------------------------------------------------------------------


def preflight(event: Dict[str, Any], stack: Stack) -> Result:
    props = event.get("ResourceProperties") or {}
    physical = stable_physical_id(event)
    status = stack.status()
    if in_rollback(status):
        return Result(SUCCESS, physical, f"{status}: preflight checks skipped")
    checked = []
    if event["RequestType"] == "Create" and status in (None, "CREATE_IN_PROGRESS"):
        name = str(props.get("StackName") or stack_name_of(stack.stack_id))
        limit = int(props.get("StackNameMaxLength") or 0)
        if limit and len(name) > limit:
            raise BootstrapError(
                f"Stack Name ({name}) length ({len(name)}) too long - max length "
                f"{limit} - FAILED. Use a stack name of at most {limit} characters."
            )
        checked.append(f"stack name length under {limit}")
    if status is not None:
        importers = importing_stacks(
            props.get("ExportsChangingThisRelease") or [], stack
        )
        if importers:
            listed = "; ".join(
                f"{export} is imported by {', '.join(sorted(names))}"
                for export, names in sorted(importers.items())
            )
            raise BootstrapError(
                "This release changes the value of exports that other stacks import, "
                "and CloudFormation cannot update an export while it is imported. "
                f"{listed}. Update those stacks to this release first (for an "
                "extension, its update link or idp-cli deploy); a stack that is not "
                "an extension of this deployment must remove or replace its "
                "Fn::ImportValue of the export (idp-cli upgrade check names the "
                "remedy for each). Then "
                "update this stack. Nothing was changed."
            )
        checked.append("no importer of a changing export")
        # The old pattern stack's ECRRepository is named
        # <stack>-patternstack-<suffix>-ecrrepository-<suffix> (generated, lowercased).
        name = str(props.get("StackName") or stack_name_of(stack.stack_id)).lower()
        repo = str(props.get("ExternalImageRepositoryUri") or "").partition("/")[2]
        if repo.lower().startswith(name + "-patternstack-") and (
            "-ecrrepository-" in repo.lower()
        ):
            raise BootstrapError(PATTERN_REPOSITORY_REFUSED.format(repo=repo))
        if status.startswith("UPDATE"):
            missing, table = missing_indexes(props, stack)
            if len(missing) > 1:
                raise BootstrapError(index_refusal(missing, table, stack.region))
            checked.append(f"tracking-table indexes to add: {len(missing)}")
    return Result(SUCCESS, physical, "; ".join(checked) or "nothing to check")


def missing_indexes(props: Dict[str, Any], stack: Stack) -> Any:
    """``(indexes, table)``: the ``TrackingTableIndexes`` the stack's live table lacks.

    None are missing when the stack has no such table yet: this update creates it
    with every index. Any failure to read the table refuses the update.
    """
    declared = props.get("TrackingTableIndexes") or []
    if isinstance(declared, str):
        declared = [i for i in declared.split(",") if i]
    logical = str(props.get("TrackingTableLogicalId") or "")
    if not declared or not logical:
        return [], ""
    row = stack_resources(stack, "the tracking table's indexes").get(logical) or {}
    table = str(row.get("PhysicalResourceId") or "")
    if not table or row.get("ResourceStatus") in ("CREATE_FAILED", "DELETE_COMPLETE"):
        return [], table
    try:
        described = client("dynamodb", stack.region).describe_table(TableName=table)
        live = {
            str(i.get("IndexName"))
            for i in (described.get("Table") or {}).get("GlobalSecondaryIndexes") or []
        }
    except (ClientError, BotoCoreError) as error:
        raise BootstrapError(
            f"Could not read the indexes of this stack's {logical} ({table}) with "
            f"DescribeTable, to check that this update adds at most one ({error}; in "
            "a VPC, DynamoDB needs a gateway endpoint). Nothing was changed."
        ) from None
    return [i for i in declared if i not in live], table


def index_refusal(missing: List[str], table: str, region: str) -> str:
    """Why an update that would add several tracking-table indexes is refused."""
    step = INDEX_STEP_RELEASES[-1]
    bucket = PUBLISHED_BUCKETS.get(region)
    if len(missing) > 2:
        where = f"{INDEX_STEP_RELEASES[0]} and then to {step}, with their templates,"
    elif bucket:
        where = (
            f"{step} using https://s3.{region}.amazonaws.com/{bucket}/artifacts/"
            f"genai-idp/idp-main_{step}.yaml"
        )
    else:
        where = (
            f"{step} (the project publishes no template in {region}: publish "
            f"{step} yourself with idp-cli publish)"
        )
    return (
        f"This stack predates {'0.6.14' if len(missing) == 2 else '0.5.1'} (its "
        f"TrackingTable, {table}, lacks {len(missing)} of the indexes this release "
        f"declares: {', '.join(missing)}), and DynamoDB adds only one index per "
        f"update. Upgrade to {where} first, then to this release. See "
        f"{MIGRATION_PAGE}. Nothing was changed."
    )


def importing_stacks(exports: Any, stack: Stack) -> Dict[str, Set[str]]:
    """``export name -> importing stack names`` for every export that has one."""
    if isinstance(exports, str):
        exports = [e for e in exports.split(",") if e]
    found: Dict[str, Set[str]] = {}
    cfn = client("cloudformation", stack.region)
    for export in exports:
        token = None
        while True:
            params = {"ExportName": export}
            if token:
                params["NextToken"] = token
            try:
                response = cfn.list_imports(**params)
            except ClientError as error:
                message = str(error.response.get("Error", {}).get("Message", error))
                if "not imported" in message or "does not exist" in message:
                    break
                raise BootstrapError(
                    f"ListImports for {export} failed: {message}"
                ) from None
            except BotoCoreError as error:
                raise BootstrapError(
                    f"cannot reach the CloudFormation API to list the importers of "
                    f"{export} ({error})"
                ) from None
            names = response.get("Imports") or []
            if names:
                found.setdefault(export, set()).update(names)
            token = response.get("NextToken")
            if not token:
                break
    return found


def key_problem(
    meta: Dict[str, Any], key_arn: str, region: str, account: str
) -> Optional[str]:
    """Why the key ``meta`` describes cannot encrypt this stack, or None."""
    parts = key_arn.split(":")
    if len(parts) < 6 or parts[3] != region:
        return f"the key {key_arn} is not in this stack's Region ({region})"
    if meta.get("AWSAccountId") != account:
        return (
            f"the key {key_arn} belongs to account {meta.get('AWSAccountId')}, "
            f"not to this stack's account ({account})"
        )
    if meta.get("KeyManager") != "CUSTOMER":
        return f"the key {key_arn} is an AWS managed key; supply a customer managed key"
    if meta.get("KeySpec") != "SYMMETRIC_DEFAULT":
        return (
            f"the key {key_arn} is {meta.get('KeySpec')}; supply a symmetric "
            "(SYMMETRIC_DEFAULT) key"
        )
    if meta.get("KeyUsage") != "ENCRYPT_DECRYPT":
        return (
            f"the key {key_arn} has KeyUsage {meta.get('KeyUsage')}; it must be "
            "ENCRYPT_DECRYPT"
        )
    if meta.get("KeyState") != "Enabled":
        return f"the key {key_arn} is {meta.get('KeyState')}; it must be Enabled"
    return None


def stack_resources(
    stack: Stack, purpose: str = "CustomerManagedKmsKeyArn"
) -> Dict[str, Dict[str, Any]]:
    """``logical id -> resource summary`` for every resource ``ListStackResources`` lists."""
    cfn = client("cloudformation", stack.region)
    params = {"StackName": stack.stack_id}
    found: Dict[str, Dict[str, Any]] = {}
    while True:
        try:
            page = cfn.list_stack_resources(**params)
        except (ClientError, BotoCoreError) as error:
            raise BootstrapError(
                f"Could not list this stack's resources to check {purpose}: {error}"
            ) from None
        for resource in page.get("StackResourceSummaries") or []:
            found[str(resource.get("LogicalResourceId"))] = resource
        if not page.get("NextToken"):
            return found
        params["NextToken"] = page["NextToken"]


def has_own_key(props: Dict[str, Any], resources: Dict[str, Dict[str, Any]]) -> bool:
    """Whether the stack holds the key it creates when no key is supplied.

    A Create of this check during an update is either this resource being added or
    renamed by an upgrade, or a key being added to a stack that already encrypts with
    its own. The stack's own key resource, ``OwnKeyLogicalId``, exists only when the
    stack was created without a supplied key. Without that property the answer is
    yes, which refuses a supplied key as the check always has.
    """
    own = str(props.get("OwnKeyLogicalId") or "")
    if not own:
        return True
    resource = resources.get(own)
    return bool(resource) and resource.get("ResourceStatus") not in (
        "DELETE_COMPLETE",
        "DELETE_IN_PROGRESS",
    )


def created_with_key(
    props: Dict[str, Any], stack: Stack, resources: Dict[str, Dict[str, Any]]
) -> str:
    """The key a stack created with a supplied key encrypts with, read from its data.

    An upgrade that renames this check creates it, so there are no previous
    properties to compare with. The stack's tracking table (``KeyWitnessLogicalId``)
    has been encrypted with the supplied key since the parameter was introduced, and
    is changed only after this check answers, so its key is the value the stack was
    created with. Any failure to read it refuses the update.
    """
    witness = str(props.get("KeyWitnessLogicalId") or "")
    table = str((resources.get(witness) or {}).get("PhysicalResourceId") or "")
    key, why = "", f"no table {witness!r} in this stack"
    if table:
        try:
            described = client("dynamodb", stack.region).describe_table(TableName=table)
            sse = (described.get("Table") or {}).get("SSEDescription") or {}
            key, why = str(sse.get("KMSMasterKeyArn") or ""), f"{table} has no KMS key"
        except ClientError as error:
            why = f"DescribeTable {table}: {error}"
        except BotoCoreError as error:
            why = f"DynamoDB unreachable ({error}); a VPC needs its gateway endpoint"
    if not key:
        raise BootstrapError(
            "Could not read the key this stack was created with, to check that "
            f"CustomerManagedKmsKeyArn is unchanged ({why}). Nothing was changed."
        )
    return key


def kms_key_check(event: Dict[str, Any], stack: Stack, context: Any) -> Result:
    props = event.get("ResourceProperties") or {}
    new = str(props.get("KeyArn") or "")
    physical = str(
        event.get("PhysicalResourceId")
        or f"{props.get('StackName') or 'stack'}-kms-key-check"
    )
    data = {"KeyArn": new}
    # The bridge's stack id names no stack: answered without calling CloudFormation,
    # which a service control policy may deny outright under Terraform.
    terraform = stack.stack_id.endswith(TERRAFORM_STACK_ID_SUFFIX)
    if event["RequestType"] == "Update":
        old = str((event.get("OldResourceProperties") or {}).get("KeyArn") or "")
        if old == new:
            return Result(SUCCESS, physical, "CustomerManagedKmsKeyArn unchanged", data)
        # Fail closed: a change is allowed only while the stack rolls back.
        status = None if terraform else stack.status(required=False)
        if status and "ROLLBACK" in status:
            return Result(
                SUCCESS,
                physical,
                f"Stack is {status}; restoring the previous value",
                data,
            )
        raise BootstrapError(KEY_CHANGE_REFUSED.format(old=old, new=new))
    if not terraform:
        try:
            status = stack.status()
        except BootstrapError as error:
            raise BootstrapError(
                "Could not read this stack's status to check "
                f"CustomerManagedKmsKeyArn: {error}"
            ) from None
        # A Create while the stack is being updated: an existing stack, on which the
        # value was fixed when it was created. The upgrade that renamed this check
        # creates it, so the Update rule above cannot see the previous value; it is
        # read from the stack instead.
        if status and status.startswith("UPDATE"):
            resources = stack_resources(stack)
            if has_own_key(props, resources):
                if new:
                    raise BootstrapError(KEY_ADDED_ON_UPGRADE_REFUSED.format(new=new))
            elif not new:
                raise BootstrapError(KEY_CLEARED_ON_UPGRADE_REFUSED)
            else:
                old = created_with_key(props, stack, resources)
                if old != new:
                    raise BootstrapError(KEY_CHANGE_REFUSED.format(old=old, new=new))
    if not new:
        return Result(
            SUCCESS, physical, "The stack creates and manages its own key", data
        )
    try:
        meta = client("kms", stack.region).describe_key(KeyId=new)["KeyMetadata"]
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "error")
        raise BootstrapError(
            f"CustomerManagedKmsKeyArn: cannot describe {new} ({code}). The key must "
            "exist in this account and Region, and its key policy must allow this "
            "account's IAM principals to use it."
        ) from None
    arn = str(getattr(context, "invoked_function_arn", "") or stack.stack_id)
    account = arn.split(":")[4] if arn.count(":") >= 5 else ""
    problem = key_problem(meta, new, stack.region, account)
    if problem:
        raise BootstrapError(f"CustomerManagedKmsKeyArn: {problem}.")
    return Result(SUCCESS, physical, f"Using the supplied key {new}", data)


def verify(event: Dict[str, Any], stack: Stack) -> Result:
    props = event.get("ResourceProperties") or {}
    ref = repository(props, stack.region)
    source = source_for(props, stack.region)
    if source is None:
        return Result(
            SUCCESS,
            generation_id(set()),
            "this release publishes no image layout; nothing to verify",
            {"RepositoryUri": ref.uri, "ImageCount": "0"},
        )
    records = selected_records(source, props)
    copier = Copier(ref, source, ecr_client=client("ecr", stack.region), log=LOG.info)
    manifests = copier.read_manifests(records)
    result = copier.verify(manifests, {d: m.media_type for d, m in manifests.items()})
    if not result.ok:
        keys = {r["digest"]: r["key"] for r in records}
        missing = [f"{keys.get(d, '?')}@{d}" for d in result.missing]
        wrong = [f"{keys.get(d, '?')}@{d}" for d in result.media_type_mismatch]
        parts = []
        if missing:
            parts.append(f"{len(missing)} missing: {', '.join(missing[:8])}")
        if wrong:
            parts.append(
                f"{len(wrong)} with another media type: {', '.join(wrong[:8])}"
            )
        raise BootstrapError(
            f"ExternalImageRepositoryUri {ref.uri} does not hold this release's images "
            f"({'; '.join(parts)}). Push them with idp-cli publish --ecr-repository "
            f"{ref.uri}, or leave ExternalImageRepositoryUri empty."
        )
    digests = {r["digest"] for r in records}
    return Result(
        SUCCESS,
        generation_id(digests),
        f"{len(digests)} images present in {ref.uri}",
        {"RepositoryUri": ref.uri, "ImageCount": str(len(digests))},
    )


def copy(event: Dict[str, Any], context: Any, stack: Stack) -> Optional[Result]:
    """Copy the images; ``None`` when a continuation was started instead."""
    props = event.get("ResourceProperties") or {}
    ref = repository(props, stack.region)
    source = source_for(props, stack.region)
    if source is None:
        return Result(
            SUCCESS,
            generation_id(set()),
            "this release publishes no image layout; nothing to copy",
            {"RepositoryUri": ref.uri, "ImageCount": "0"},
        )
    records = selected_records(source, props)
    copier = Copier(
        ref,
        source,
        ecr_client=client("ecr", stack.region),
        workers=COPY_WORKERS,
        blob_bytes_per_second=BLOB_BYTES_PER_SECOND,
        deadline=deadline_of(context, event),
        log=LOG.info,
    )
    outcome = copier.copy(records)
    LOG.info("copy: %s", json.dumps(outcome.to_dict(), default=str))
    if not outcome.complete:
        chain_left = chain_start(event) + chain_limit(props) - now()
        if chain_left < DEFAULT_RESERVE_SECONDS + MAX_BLOB_ESTIMATE_SECONDS and (
            outcome.blobs_uploaded == 0
        ):
            raise BootstrapError(
                "the copy did not finish within the resource's ServiceTimeout; "
                f"{len(outcome.remaining_blobs)} blobs remain"
            )
        if outcome.blobs_uploaded == 0:
            raise BootstrapError(
                f"the copy into {ref.uri} made no progress in one invocation; "
                f"{len(outcome.remaining_blobs)} blobs remain"
            )
        start_continuation(event, context, stack)
        return None
    digests = {r["digest"] for r in records}
    collected = "no previous generation"
    state = event.get(CONTINUATION_KEY) or {}
    began = state.get("stackOperation") or stack.operation()
    unreadable_at_start = not began and stack.unreadable
    if event["RequestType"] == "Update":
        stack.refresh()
        now_operation = stack.operation()
        if stack.unreadable or unreadable_at_start:
            collected = "stack status unreadable before the collection, nothing deleted"
        elif began and now_operation and now_operation != began:
            # A newer operation owns the repository now; its generations are not
            # the ones this request knows about.
            collected = f"stack moved from {began} to {now_operation}, nothing deleted"
        else:
            collected = collect_garbage(
                copier, digests, event.get("OldResourceProperties"), stack.region
            )
    LOG.info("garbage collection: %s", collected)
    return Result(
        SUCCESS,
        generation_id(digests),
        f"{len(digests)} images in {ref.uri} ({outcome.blobs_uploaded} blobs, "
        f"{outcome.bytes_uploaded} bytes copied); {collected}",
        {"RepositoryUri": ref.uri, "ImageCount": str(len(digests))},
    )


def collect_garbage(copier: Copier, current: Set[str], old: Any, region: str) -> str:
    """Delete images in neither ``current`` nor the generation ``old`` names."""
    if not isinstance(old, dict) or not old:
        return "no previous generation"
    previous: Set[str] = set()
    if (old.get("Mode") or "copy") == "copy":
        try:
            old_source = source_for(old, region)
            if old_source is not None:
                previous = {r["digest"] for r in selected_records(old_source, old)}
        except (OciEcrError, BootstrapError, ValueError) as error:
            LOG.warning("previous manifest unreadable: %s", error)
            return f"previous manifest unreadable, nothing deleted ({error})"
    keep = current | previous
    if not keep:
        return "no image to keep, nothing deleted"
    try:
        result = garbage_collect(copier, keep)
    except OciEcrError as error:
        LOG.warning("garbage collection failed: %s", error)
        return f"garbage collection failed, nothing more deleted ({error})"
    for failure in result.failures:
        LOG.warning("BatchDeleteImage failure: %s", failure)
    return (
        f"{len(result.deleted)} images of older generations deleted, "
        f"{len(result.kept_foreign)} kept as not the bootstrap's"
    )


def start_continuation(event: Dict[str, Any], context: Any, stack: Stack) -> None:
    state = dict(event.get(CONTINUATION_KEY) or {})
    state["invocation"] = int(state.get("invocation", 1)) + 1
    state.setdefault("startedAt", chain_start(event))
    state.setdefault("stackStatus", stack.status(required=False))
    state.setdefault("stackOperation", stack.operation())
    left = (
        chain_start(event) + chain_limit(event.get("ResourceProperties") or {}) - now()
    )
    if left < DEFAULT_RESERVE_SECONDS:
        raise BootstrapError(
            "the copy did not finish within the resource's ServiceTimeout; "
            f"{int(left)} s were left, too few to start another invocation"
        )
    payload = {k: v for k, v in event.items() if k != "_idpInvocationStart"}
    payload[CONTINUATION_KEY] = state
    LOG.info("deadline reached; continuing in invocation %s", state["invocation"])
    try:
        client("lambda", stack.region).invoke(
            FunctionName=context.invoked_function_arn,
            InvocationType="Event",
            Payload=json.dumps(payload).encode(),
        )
    except (ClientError, BotoCoreError) as error:
        raise BootstrapError(
            f"cannot start the next copy invocation: {error}"
        ) from None


def check_continuation(event: Dict[str, Any], stack: Stack) -> None:
    """Refuse to go on with a chain that is too long or whose stack moved on."""
    state = event.get(CONTINUATION_KEY)
    if not state:
        return
    limit = chain_limit(event.get("ResourceProperties") or {})
    elapsed = now() - chain_start(event)
    if elapsed > limit - DEFAULT_RESERVE_SECONDS:
        raise BootstrapError(
            f"the copy did not finish within the resource's ServiceTimeout ({int(elapsed)}"
            f" s across {state.get('invocation')} invocations)"
        )
    if int(state.get("invocation", 1)) > MAX_INVOCATIONS:
        raise BootstrapError(
            f"the copy did not finish within the resource's ServiceTimeout: it took "
            f"more than {MAX_INVOCATIONS} invocations"
        )
    began = state.get("stackStatus")
    status = stack.status(required=False)
    if began and status and status != began:
        raise BootstrapError(
            f"the stack moved from {began} to {status} while the copy was running; "
            "stopping"
        )
    operation = state.get("stackOperation")
    if operation and stack.operation() and stack.operation() != operation:
        raise BootstrapError(
            f"a newer stack operation ({stack.operation()}) started while the copy "
            "was running; stopping"
        )


# --- the entry point -----------------------------------------------------------------


def handle(event: Dict[str, Any], context: Any) -> Optional[Result]:
    props = event.get("ResourceProperties") or {}
    mode = props.get("Mode")
    stack = Stack(event)
    request = event.get("RequestType")
    if request == "Delete":
        # First, whatever the properties say: a Delete that failed would wedge the
        # stack operation.
        # The bridge's stack id names no stack: classified without a call.
        terraform = stack.stack_id.endswith(TERRAFORM_STACK_ID_SUFFIX)
        why = classify_delete(None if terraform else stack.status(required=False))
        LOG.info("Delete of %s: %s; nothing to do", event.get("LogicalResourceId"), why)
        return Result(SUCCESS, stable_physical_id(event), f"nothing deleted: {why}")
    if mode not in MODES:
        raise BootstrapError(f"Mode {mode!r} is not one of {', '.join(MODES)}")
    if request not in ("Create", "Update"):
        raise BootstrapError(f"RequestType {request!r} is not Create, Update or Delete")
    if mode == "preflight":
        return preflight(event, stack)
    if mode == "kms-key-check":
        # The verdict is the only record of why the check passed or failed (the
        # response body is not logged); a refusal is logged at WARNING, visible at
        # the stack's default LogLevel of WARN.
        try:
            result = kms_key_check(event, stack, context)
        except BootstrapError as error:
            LOG.warning("%s: %s", FAILED, error)
            raise
        LOG.info("%s: %s", result.status, result.reason)
        return result
    event = dict(event)
    event.setdefault("_idpInvocationStart", now())
    status = stack.status(required=False)
    try:
        check_continuation(event, stack)
        return copy_or_verify(event, context, stack, mode)
    except (
        OciEcrError,
        BootstrapError,
        ClientError,
        BotoCoreError,
        ValueError,
    ) as error:
        if not in_rollback(status):
            raise
        LOG.warning("ignored during %s: %s", status, error)
        return Result(
            SUCCESS,
            stable_physical_id(event),
            f"{status}: {error}; ignored so that the rollback completes (the previous "
            "generation's images were kept)",
            {"RepositoryUri": str(props.get("RepositoryUri") or "")},
        )


def copy_or_verify(
    event: Dict[str, Any], context: Any, stack: Stack, mode: str
) -> Optional[Result]:
    """Run the mode, retrying an AccessDenied on a Create while IAM propagates."""
    started = now()
    while True:
        try:
            if mode == "verify":
                return verify(event, stack)
            return copy(event, context, stack)
        except AccessDeniedError as error:
            waited = now() - started
            # A Create, or an Update that changed the repository (and so the grant
            # attached in the same update), may meet a grant still propagating.
            props = event.get("ResourceProperties") or {}
            old = event.get("OldResourceProperties") or {}
            fresh_grant = event.get("RequestType") == "Create" or (
                props.get("RepositoryUri") != old.get("RepositoryUri")
            )
            if not fresh_grant or waited >= IAM_RETRY_SECONDS:
                raise
            LOG.warning("access denied after %d s, retrying: %s", waited, error)
            time.sleep(IAM_RETRY_INTERVAL)


def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    logged = {k: v for k, v in event.items() if k != "ResponseURL"}
    LOG.info("event: %s", json.dumps(logged, default=str))
    try:
        result = handle(event, context)
    except Exception as error:  # noqa: BLE001 - every failure must answer CloudFormation
        LOG.exception("failed")
        physical = (
            event.get("PhysicalResourceId")
            if event.get("RequestType") != "Create"
            else None
        ) or stable_physical_id(event)
        result = Result(FAILED, physical, f"{type(error).__name__}: {error}")
    if result is None:
        return {"Status": "CONTINUED"}
    send(event, result, context)
    return result.as_dict()


def send(event: Dict[str, Any], result: Result, context: Any = None) -> None:
    """PUT the response to the pre-signed ``ResponseURL``, retrying a few times."""
    url = str(event.get("ResponseURL") or "")
    if not url:
        LOG.info(
            "no ResponseURL; result %s (physical id %s, Data keys %s)",
            result.status,
            result.physical_id,
            sorted(str(key) for key in (result.data or {})),
        )
        return
    if not url.startswith("https://"):
        LOG.error("refusing a ResponseURL that is not https")
        return
    reason = result.reason
    if context is not None and getattr(context, "log_stream_name", None):
        reason = f"{reason} (log stream {context.log_stream_name})"
    if len(reason) > MAX_REASON:
        reason = reason[: MAX_REASON - 3] + "..."
    body = json.dumps(
        {
            "Status": result.status,
            "Reason": reason,
            "PhysicalResourceId": result.physical_id,
            "StackId": event.get("StackId"),
            "RequestId": event.get("RequestId"),
            "LogicalResourceId": event.get("LogicalResourceId"),
            "NoEcho": False,
            "Data": result.data,
        }
    ).encode()
    request = urllib.request.Request(  # nosec B310 - https only, checked above
        url,
        data=body,
        method="PUT",
        headers={"Content-Type": "", "Content-Length": str(len(body))},
    )
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # nosec B310
                LOG.info("response sent: %s %s", result.status, response.status)
                return
        except (urllib.error.URLError, OSError) as error:
            LOG.warning(
                "sending the response failed (attempt %s): %s", attempt + 1, error
            )
            time.sleep(2**attempt)
    LOG.error("could not send the response to CloudFormation")
