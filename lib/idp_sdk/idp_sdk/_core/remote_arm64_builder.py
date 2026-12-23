# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The remote arm64 builder: one image build in AWS CodeBuild, in the publisher's account.

``idp-cli publish`` builds a ``dockerfile``-recipe image here when the publishing
host cannot run its arm64 build steps natively (and the image is not declared safe
under QEMU), or when ``--remote-arm64-builder always`` is given; see
``idp_sdk/_core/images/remote.py`` for that decision and for the build's input and
result contract. Everything here is created in the account and Region the publish
runs in. Nothing is created in, or needed by, a deployed stack.

What it creates, once per account and Region, named from :attr:`name`
(``IDP_REMOTE_ARM64_BUILDER_NAME``, default ``idp-publish-arm64``):

* a CloudWatch Logs group ``/aws/codebuild/<name>`` with a retention of
  :data:`LOG_RETENTION_DAYS` days;
* an IAM role ``<name>-<region>`` that only CodeBuild can assume, and only for this
  project in this account (``aws:SourceAccount``, ``aws:SourceArn``). Its inline
  policies grant writing that log group and, per artifacts bucket it has been used
  with, reading ``<staging prefix>/*/input/*`` and writing
  ``<staging prefix>/*/output/*`` of that bucket. Two more are added when a build
  needs them and then kept: the bucket's customer managed KMS key through S3 only,
  when the bucket is encrypted with one, and ECR pull (with pull-through-cache
  import, and ``ecr:GetAuthorizationToken``, which takes no resource) on the
  private repositories a registry mirror points the build at. Nothing else: no
  push, no IAM, no other prefix. With ``IDP_REMOTE_ARM64_ROLE_ARN`` (the role
  ``iam-roles/publisher`` creates, with fixed policies), the builder creates and
  changes no role at all and makes no IAM call;
* a CodeBuild project ``<name>``: ``ARM_CONTAINER``, the pinned Amazon Linux arm64
  standard image, privileged (Docker runs BuildKit), no source and no artifacts of
  its own; the buildspec comes from ``remote.BUILDSPEC``.

Each carries the tag ``idp:remote-arm64-builder=<name>``. They are **kept and
reused**, not torn down after each build: they cost nothing while idle, the role
needs seconds to become assumable after it is created (so creating it per build
adds a wait and a retry to every build), and keeping the log group keeps the logs of
a failed build for :data:`LOG_RETENTION_DAYS` days, which is where its cause is. A
second publish updates them in place. If a project, role or log group of that name
exists without the tag, the builder refuses and changes nothing, so it never touches
a resource it did not create. :meth:`CodeBuildArm64Builder.delete` (``python -m
idp_sdk._core.remote_arm64_builder delete``) removes the three, again only when
tagged.

Per build: the input tarball is uploaded to
``s3://<bucket>/idp-remote-arm64-builds/<token>/input/``, the build is started with
the input's URI and SHA-256 and a timeout from the image's ``timeoutMinutes``
(within CodeBuild's limit of :data:`MAX_BUILD_MINUTES`), its log is streamed to the
caller as it arrives, and on success ``result.json`` and the OCI tarball are
downloaded from ``.../output/`` and checked. The staged objects are deleted whether
the build succeeded or not, and a build still running when the wait is interrupted
is stopped.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Mapping

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from idp_sdk._core.images import remote
from idp_sdk._core.images.tools import BuildError

DEFAULT_NAME = "idp-publish-arm64"
NAME_VARIABLE = "IDP_REMOTE_ARM64_BUILDER_NAME"
COMPUTE_VARIABLE = "IDP_REMOTE_ARM64_COMPUTE_TYPE"
#: 8 vCPUs and 16 GiB on arm64: the decider's former in-account build used it.
DEFAULT_COMPUTE_TYPE = "BUILD_GENERAL1_LARGE"
#: The curated CodeBuild image, pinned by its version.
BUILD_IMAGE = "aws/codebuild/amazonlinux-aarch64-standard:3.0"
#: CodeBuild's longest build timeout.
MAX_BUILD_MINUTES = 2160
MIN_BUILD_MINUTES = 5
QUEUED_TIMEOUT_MINUTES = 60
LOG_RETENTION_DAYS = 14
STAGING_PREFIX = "idp-remote-arm64-builds"
TAG_KEY = "idp:remote-arm64-builder"
POLL_SECONDS = 10
#: IAM is eventually consistent: a new role is not assumable for some seconds.
ROLE_PROPAGATION_ATTEMPTS = 12
ROLE_PROPAGATION_SECONDS = 5
LOG_TAIL_LINES = 25
#: How far back each log poll re-reads, so a line delivered late is not lost.
LOG_OVERLAP_MS = 10_000

_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,39}$")
_POLICY_ARN = re.compile(r"^arn:aws[a-z-]*:iam::(\d{12}|aws):policy/[\w+=,.@/-]+$")
#: An IAM managed policy ARN attached to the role as its permissions boundary,
#: for accounts whose policy requires one on every role created.
BOUNDARY_VARIABLE = "IDP_REMOTE_ARM64_PERMISSIONS_BOUNDARY"
#: The ARN of a service role created outside the publish (the RemoteBuilderRoleArn
#: output of iam-roles/publisher). Set, the builder uses it as it is and makes
#: no IAM call, so the publishing identity needs no IAM write permission.
ROLE_VARIABLE = "IDP_REMOTE_ARM64_ROLE_ARN"
_ROLE_ARN = re.compile(r"^arn:aws[a-z-]*:iam::\d{12}:role/[\w+=,.@/-]+$")
#: Random hex digits in each build's staging key. The role cannot list the bucket,
#: so another build's output key can only be guessed, which these make infeasible.
TOKEN_HEX_DIGITS = 32
#: ``expected_bucket_owner`` meaning "the account these credentials are in".
OWN_ACCOUNT = "self"

#: What the publishing identity needs, for the refusal when a call is denied.
PUBLISHER_PERMISSIONS = (
    "codebuild:BatchGetProjects, codebuild:CreateProject, codebuild:UpdateProject, "
    "codebuild:StartBuild, codebuild:BatchGetBuilds, codebuild:StopBuild; "
    "iam:GetRole, iam:CreateRole, iam:TagRole, iam:UpdateAssumeRolePolicy, "
    "iam:PutRolePolicy, iam:PutRolePermissionsBoundary (only with "
    f"{BOUNDARY_VARIABLE}), iam:PassRole (to codebuild.amazonaws.com); "
    "logs:CreateLogGroup, logs:TagResource, logs:ListTagsForResource, "
    "logs:PutRetentionPolicy, logs:FilterLogEvents; and s3:PutObject, s3:GetObject and "
    "s3:DeleteObject on the artifacts bucket's idp-remote-arm64-builds/ prefix, "
    "s3:GetEncryptionConfiguration on the bucket, and kms:DescribeKey when its "
    "default key is named by alias or id"
)
#: What the publish needs when the builder's role was created in advance and is
#: named with ``IDP_REMOTE_ARM64_ROLE_ARN``: no IAM write and no bucket-key lookup.
MANAGED_ROLE_PUBLISHER_PERMISSIONS = (
    "codebuild:BatchGetProjects, codebuild:CreateProject, codebuild:UpdateProject, "
    "codebuild:StartBuild, codebuild:BatchGetBuilds, codebuild:StopBuild; "
    "iam:PassRole of that role (to codebuild.amazonaws.com); "
    "logs:CreateLogGroup, logs:TagResource, logs:ListTagsForResource, "
    "logs:PutRetentionPolicy, logs:FilterLogEvents; and s3:PutObject, s3:GetObject and "
    "s3:DeleteObject on the artifacts bucket's idp-remote-arm64-builds/ prefix"
)
#: What ``delete`` needs besides the read calls above.
DELETE_PERMISSIONS = (
    "codebuild:DeleteProject; iam:ListRolePolicies, iam:DeleteRolePolicy, "
    "iam:DeleteRole; logs:DeleteLogGroup; and, with --bucket, s3:ListBucket, "
    "s3:ListBucketMultipartUploads and s3:AbortMultipartUpload"
)


def _error_code(error: Exception) -> str:
    if isinstance(error, ClientError):
        return str(error.response.get("Error", {}).get("Code", ""))
    return ""


class CodeBuildArm64Builder:
    """A :class:`remote.RemoteBuilder` backed by AWS CodeBuild ``ARM_CONTAINER``."""

    def __init__(
        self,
        region: str,
        bucket: str,
        *,
        expected_bucket_owner: str | None = None,
        session: boto3.session.Session | None = None,
        clients: Mapping[str, object] | None = None,
        name: str | None = None,
        compute_type: str | None = None,
        permissions_boundary: str | None = None,
        role_arn: str | None = None,
        environ: Mapping[str, str] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        poll_seconds: float = POLL_SECONDS,
    ):
        environ = os.environ if environ is None else environ
        self.region = region
        self.bucket = bucket
        self.expected_bucket_owner = expected_bucket_owner
        self.name = (name or environ.get(NAME_VARIABLE) or DEFAULT_NAME).strip()
        if not _NAME.match(self.name):
            raise BuildError(
                f"remote arm64 builder name {self.name!r} must start with a letter "
                "and hold at most 40 letters, digits, '-' or '_'"
            )
        self.compute_type = (
            compute_type or environ.get(COMPUTE_VARIABLE) or DEFAULT_COMPUTE_TYPE
        ).strip()
        boundary = (
            permissions_boundary
            if permissions_boundary is not None
            else environ.get(BOUNDARY_VARIABLE, "")
        ).strip()
        if boundary and not _POLICY_ARN.match(boundary):
            raise BuildError(
                f"{BOUNDARY_VARIABLE} {boundary!r} is not an IAM managed policy ARN "
                "(arn:<partition>:iam::<account>:policy/<name>)"
            )
        self.permissions_boundary = boundary or None
        managed = (
            role_arn if role_arn is not None else environ.get(ROLE_VARIABLE, "")
        ).strip()
        if managed and not _ROLE_ARN.match(managed):
            raise BuildError(
                f"{ROLE_VARIABLE} {managed!r} is not an IAM role ARN "
                "(arn:<partition>:iam::<account>:role/<name>)"
            )
        #: A service role created outside the publish, used as it is; ``None``
        #: means the builder creates and maintains its own.
        self.managed_role_arn = managed or None
        self._session = session
        self._clients = dict(clients or {})
        self._sleep = sleep
        self._clock = clock
        self._poll = poll_seconds
        self._lock = threading.Lock()
        self._cancelled = threading.Event()
        self._ready = False
        self._identity: tuple[str, str] | None = None

    # ------------------------------------------------------------------ names

    @property
    def role_name(self) -> str:
        # IAM names are global to the account, so the Region is part of it.
        return f"{self.name}-{self.region}"

    @property
    def log_group(self) -> str:
        return f"/aws/codebuild/{self.name}"

    def _client(self, service: str):
        if service not in self._clients:
            session = self._session or boto3.session.Session(region_name=self.region)
            self._clients[service] = session.client(service, region_name=self.region)
        return self._clients[service]

    def _account(self) -> tuple[str, str]:
        """``(account id, partition)`` of the publishing identity."""
        if self._identity is None:
            arn = self._client("sts").get_caller_identity()["Arn"]
            parts = arn.split(":")
            self._identity = (parts[4], parts[1])
        return self._identity

    def _arn(self, service: str, resource: str, region: str | None = None) -> str:
        account, partition = self._account()
        where = self.region if region is None else region
        return f"arn:{partition}:{service}:{where}:{account}:{resource}"

    @property
    def project_arn(self) -> str:
        return self._arn("codebuild", f"project/{self.name}")

    def _tags(self) -> dict[str, str]:
        return {TAG_KEY: self.name, "idp:created-by": "idp-publish"}

    def _owned(self, tags: Mapping[str, str], what: str) -> bool:
        """Whether a resource found by name is this builder's; refuse if it is not."""
        if tags.get(TAG_KEY) == self.name:
            return True
        role_hint = (
            "If it is a role created for the builder (iam-roles/publisher creates "
            f"one), set {ROLE_VARIABLE} to its ARN; otherwise choose"
            if what.startswith("the IAM role")
            else "Choose"
        )
        raise BuildError(
            f"{what} already exists and was not created by the remote arm64 builder "
            f"(it has no {TAG_KEY}={self.name} tag), so it is left alone. "
            f"{role_hint} another name with {NAME_VARIABLE}, or remove it"
        )

    def _denied(self, error: Exception, doing: str) -> BuildError:
        code = _error_code(error)
        detail = str(error)
        if (
            code
            in (
                "AccessDenied",
                "AccessDeniedException",
                "UnauthorizedOperation",
            )
            and self.managed_role_arn
        ):
            return BuildError(
                f"the remote arm64 builder could not {doing}: {detail}. With the "
                f"builder's role named by {ROLE_VARIABLE}, building in CodeBuild "
                f"needs, in the publishing account: {MANAGED_ROLE_PUBLISHER_PERMISSIONS} "
                "(iam-roles/publisher grants exactly these, for the bucket basename "
                "and builder name it was deployed with). Grant them, publish from an "
                "arm64 Linux host, or leave the dockerfile-recipe images out with "
                "IDP_SKIP_DOCKERFILE_IMAGES=1"
            )
        if code in ("AccessDenied", "AccessDeniedException", "UnauthorizedOperation"):
            return BuildError(
                f"the remote arm64 builder could not {doing}: {detail}. Building in "
                f"CodeBuild needs, in the publishing account: {PUBLISHER_PERMISSIONS}. "
                "Grant them; or, to publish with no IAM write permission, create the "
                "builder's role in advance (iam-roles/publisher does) and set "
                f"{ROLE_VARIABLE} to its ARN, after which the publish needs only "
                "iam:PassRole of it; or, where your account requires a permissions "
                f"boundary on new roles, set {BOUNDARY_VARIABLE}; or publish from an "
                "arm64 Linux host, or leave the dockerfile-recipe images out with "
                "IDP_SKIP_DOCKERFILE_IMAGES=1"
            )
        return BuildError(f"the remote arm64 builder could not {doing}: {detail}")

    # ------------------------------------------------------------ policies

    def trust_policy(self) -> dict:
        account, _ = self._account()
        return {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": {"Service": "codebuild.amazonaws.com"},
                    "Action": "sts:AssumeRole",
                    "Condition": {
                        "StringEquals": {"aws:SourceAccount": account},
                        "ArnLike": {"aws:SourceArn": self.project_arn},
                    },
                }
            ],
        }

    def logs_policy(self) -> dict:
        group = self._arn("logs", f"log-group:{self.log_group}")
        return {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "WriteOwnLogGroup",
                    "Effect": "Allow",
                    "Action": ["logs:CreateLogStream", "logs:PutLogEvents"],
                    "Resource": [group, f"{group}:*"],
                }
            ],
        }

    def staging_policy_name(self) -> str:
        return "staging-" + hashlib.sha256(self.bucket.encode()).hexdigest()[:16]

    def staging_policy(self, kms_key: str | None = None) -> dict:
        """The bucket's staging grants; with ``kms_key`` (the bucket's customer
        managed default key), the use of that key through S3 alone."""
        _, partition = self._account()
        objects = f"arn:{partition}:s3:::{self.bucket}/{STAGING_PREFIX}"
        key = (
            [
                {
                    "Sid": "UseTheBucketKeyThroughS3",
                    "Effect": "Allow",
                    "Action": ["kms:Decrypt", "kms:GenerateDataKey"],
                    "Resource": kms_key,
                    "Condition": {
                        "StringEquals": {
                            "kms:ViaService": f"s3.{self.region}.amazonaws.com"
                        }
                    },
                }
            ]
            if kms_key
            else []
        )
        return {
            "Version": "2012-10-17",
            "Statement": key
            + [
                {
                    "Sid": "ReadBuildInput",
                    "Effect": "Allow",
                    "Action": "s3:GetObject",
                    "Resource": f"{objects}/*/input/*",
                },
                {
                    "Sid": "WriteBuildOutput",
                    "Effect": "Allow",
                    "Action": "s3:PutObject",
                    "Resource": f"{objects}/*/output/*",
                },
            ],
        }

    def project_definition(self, role_arn: str) -> dict:
        return {
            "name": self.name,
            "description": (
                "Builds one arm64 container image for idp-cli publish (remote arm64 "
                "builder). Created and reused by the publisher; safe to delete."
            ),
            "source": {"type": "NO_SOURCE", "buildspec": remote.BUILDSPEC},
            "artifacts": {"type": "NO_ARTIFACTS"},
            "environment": {
                "type": "ARM_CONTAINER",
                "image": BUILD_IMAGE,
                "computeType": self.compute_type,
                "privilegedMode": True,
                "imagePullCredentialsType": "CODEBUILD",
            },
            "serviceRole": role_arn,
            "timeoutInMinutes": MAX_BUILD_MINUTES,
            "queuedTimeoutInMinutes": QUEUED_TIMEOUT_MINUTES,
            "logsConfig": {
                "cloudWatchLogs": {"status": "ENABLED", "groupName": self.log_group},
                "s3Logs": {"status": "DISABLED"},
            },
        }

    # ------------------------------------------------------------- ensure

    def ensure(self, log: Callable[[str], None] = print) -> None:
        """Create or update the log group, role and project; once per builder."""
        with self._lock:
            if self._ready:
                return
            self._ensure_log_group(log)
            if self.managed_role_arn:
                # Created outside the publish (iam-roles/publisher): no IAM call.
                role_arn = self.managed_role_arn
            else:
                role_arn = self._ensure_role(log)
            self._ensure_project(role_arn, log)
            self._ready = True

    def _ensure_log_group(self, log: Callable[[str], None]) -> None:
        logs = self._client("logs")
        try:
            logs.create_log_group(logGroupName=self.log_group, tags=self._tags())
            log(f"  remote arm64 builder: created log group {self.log_group}")
        except ClientError as error:
            if _error_code(error) != "ResourceAlreadyExistsException":
                raise self._denied(error, f"create log group {self.log_group}")
            try:
                tags = logs.list_tags_for_resource(
                    resourceArn=self._arn("logs", f"log-group:{self.log_group}")
                ).get("tags", {})
            except ClientError as inner:
                raise self._denied(inner, f"read the tags of {self.log_group}")
            self._owned(tags, f"the log group {self.log_group}")
        try:
            logs.put_retention_policy(
                logGroupName=self.log_group, retentionInDays=LOG_RETENTION_DAYS
            )
        except ClientError as error:
            raise self._denied(error, f"set the retention of {self.log_group}")

    def _existing_role(self) -> dict | None:
        """The role of this name if it exists and is ours; refuses if not ours."""
        try:
            role = self._client("iam").get_role(RoleName=self.role_name)["Role"]
        except ClientError as error:
            if _error_code(error) == "NoSuchEntity":
                return None
            raise self._denied(error, f"read the IAM role {self.role_name}")
        tags = {t["Key"]: t["Value"] for t in role.get("Tags", [])}
        self._owned(tags, f"the IAM role {self.role_name}")
        return role

    def _ensure_role(self, log: Callable[[str], None]) -> str:
        iam = self._client("iam")
        trust = json.dumps(self.trust_policy())
        role = self._existing_role()
        if role is None:
            boundary = (
                {"PermissionsBoundary": self.permissions_boundary}
                if self.permissions_boundary
                else {}
            )
            try:
                role = iam.create_role(
                    RoleName=self.role_name,
                    AssumeRolePolicyDocument=trust,
                    Description=(
                        "Service role of the idp-cli publish remote arm64 builder "
                        "(CodeBuild project "
                        f"{self.name}): its own log group and staging prefix only"
                    ),
                    MaxSessionDuration=3600,
                    Tags=[{"Key": k, "Value": v} for k, v in self._tags().items()],
                    **boundary,
                )["Role"]
                log(f"  remote arm64 builder: created IAM role {self.role_name}")
            except ClientError as error:
                if _error_code(error) != "EntityAlreadyExists":
                    raise self._denied(error, f"create the IAM role {self.role_name}")
                # Another publish created it in between; use it if it is ours.
                role = self._existing_role()
                if role is None:
                    raise self._denied(error, f"create the IAM role {self.role_name}")
        current = (role.get("PermissionsBoundary") or {}).get("PermissionsBoundaryArn")
        if self.permissions_boundary and current != self.permissions_boundary:
            try:
                iam.put_role_permissions_boundary(
                    RoleName=self.role_name,
                    PermissionsBoundary=self.permissions_boundary,
                )
            except ClientError as error:
                raise self._denied(
                    error, f"set the permissions boundary of {self.role_name}"
                )
        try:
            iam.update_assume_role_policy(RoleName=self.role_name, PolicyDocument=trust)
            iam.put_role_policy(
                RoleName=self.role_name,
                PolicyName="logs",
                PolicyDocument=json.dumps(self.logs_policy()),
            )
            iam.put_role_policy(
                RoleName=self.role_name,
                PolicyName=self.staging_policy_name(),
                PolicyDocument=json.dumps(self.staging_policy(self._bucket_key(log))),
            )
        except ClientError as error:
            if _error_code(error) == "LimitExceeded":
                # One inline policy per artifacts bucket; IAM caps their total size.
                raise BuildError(
                    f"the IAM role {self.role_name} has reached IAM's inline-policy "
                    "size limit (it keeps one staging policy per artifacts bucket it "
                    "was used with). Remove the builder with `python -m "
                    "idp_sdk._core.remote_arm64_builder delete --region "
                    f"{self.region}` and publish again: {error}"
                ) from None
            raise self._denied(error, f"set the policies of {self.role_name}")
        return role["Arn"]

    def _bucket_key(self, log: Callable[[str], None]) -> str | None:
        """The ARN of the bucket's customer managed default KMS key, if any.

        A bucket encrypted with the AWS managed ``aws/s3`` key, or with SSE-S3,
        needs no grant. One that cannot be read is assumed to need none, with a
        line saying so, since the build then fails naming KMS if it does.
        """
        try:
            rules = self._client("s3").get_bucket_encryption(
                Bucket=self.bucket, **self._s3_extra()
            )["ServerSideEncryptionConfiguration"]["Rules"]
        except ClientError as error:
            if _error_code(error) != "ServerSideEncryptionConfigurationNotFoundError":
                log(
                    "  remote arm64 builder: could not read the encryption of "
                    f"s3://{self.bucket} ({_error_code(error)}); granting no KMS key"
                )
            return None
        for rule in rules:
            default = rule.get("ApplyServerSideEncryptionByDefault") or {}
            key = default.get("KMSMasterKeyID")
            if default.get("SSEAlgorithm", "").startswith("aws:kms") and key:
                if key.startswith("arn:") and ":key/" in key:
                    return key
                try:  # a key id or an alias: the policy needs the key's ARN
                    return self._client("kms").describe_key(KeyId=key)["KeyMetadata"][
                        "Arn"
                    ]
                except ClientError as error:
                    raise self._denied(error, f"describe the bucket's KMS key {key}")
        return None

    def registry_policy(self, images: list[tuple[str, str, str, str]]) -> dict:
        """Pull (and pull-through-cache import) on exactly these repositories."""
        _, partition = self._account()
        repositories = sorted(
            {
                f"arn:{partition}:ecr:{region}:{account}:repository/{repo}"
                for _host, account, region, repo in images
            }
        )
        return {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "SignInToTheRegistry",
                    "Effect": "Allow",
                    "Action": "ecr:GetAuthorizationToken",
                    "Resource": "*",
                },
                {
                    "Sid": "PullTheBuildsImages",
                    "Effect": "Allow",
                    "Action": [
                        "ecr:BatchGetImage",
                        "ecr:GetDownloadUrlForLayer",
                        "ecr:BatchCheckLayerAvailability",
                        "ecr:BatchImportUpstreamImage",
                        "ecr:CreateRepository",
                    ],
                    "Resource": repositories,
                },
            ],
        }

    def _grant_registries(
        self, images: list[tuple[str, str, str, str]], log: Callable[[str], None]
    ) -> None:
        """Let the role pull the private ECR images this build names."""
        if not images:
            return
        document = json.dumps(self.registry_policy(images), sort_keys=True)
        name = "registry-" + hashlib.sha256(document.encode()).hexdigest()[:16]
        try:
            self._client("iam").put_role_policy(
                RoleName=self.role_name, PolicyName=name, PolicyDocument=document
            )
        except ClientError as error:
            raise self._denied(error, f"let {self.role_name} pull from ECR")
        repos = ", ".join(sorted({r for _h, _a, _r, r in images}))
        log(f"  remote arm64 builder: the build may pull from ECR repositories {repos}")

    def _note_registries(
        self, images: list[tuple[str, str, str, str]], log: Callable[[str], None]
    ) -> None:
        """With a role managed outside the publish, say what it must allow."""
        if images:
            repos = ", ".join(sorted({r for _h, _a, _r, r in images}))
            log(
                "  remote arm64 builder: the build pulls from ECR repositories "
                f"{repos}; {self.managed_role_arn} must allow it "
                "(RemoteArm64BuilderMirrorRepositoryArns in iam-roles/publisher)"
            )

    def _project_is_ours(self) -> bool:
        """Whether the project exists (and is ours); refuses if it is not ours."""
        try:
            found = (
                self._client("codebuild")
                .batch_get_projects(names=[self.name])
                .get("projects", [])
            )
        except ClientError as error:
            raise self._denied(error, f"read the CodeBuild project {self.name}")
        if not found:
            return False
        tags = {t["key"]: t["value"] for t in found[0].get("tags", [])}
        return self._owned(tags, f"the CodeBuild project {self.name}")

    def _ensure_project(self, role_arn: str, log: Callable[[str], None]) -> None:
        codebuild = self._client("codebuild")
        definition = self.project_definition(role_arn)

        def update() -> None:
            try:
                codebuild.update_project(**definition)
            except ClientError as error:
                raise self._denied(error, f"update the CodeBuild project {self.name}")

        if self._project_is_ours():
            update()
            return
        tags = [{"key": k, "value": v} for k, v in self._tags().items()]
        for attempt in range(ROLE_PROPAGATION_ATTEMPTS):
            try:
                codebuild.create_project(**definition, tags=tags)
                log(f"  remote arm64 builder: created CodeBuild project {self.name}")
                return
            except ClientError as error:
                if (
                    _error_code(error) == "ResourceAlreadyExistsException"
                    and self._project_is_ours()
                ):
                    update()  # another publish created it in between
                    return
                propagating = (
                    _error_code(error) == "InvalidInputException"
                    and "role" in str(error).lower()
                )
                if not propagating or attempt == ROLE_PROPAGATION_ATTEMPTS - 1:
                    raise self._denied(
                        error, f"create the CodeBuild project {self.name}"
                    )
                self._sleep(ROLE_PROPAGATION_SECONDS)

    # -------------------------------------------------------------- build

    def build(
        self,
        request: remote.RemoteBuildRequest,
        output: Path,
        log: Callable[[str], None],
    ) -> remote.RemoteBuildResult:
        self._raise_if_cancelled(request.key)
        self.ensure(log)
        if self.managed_role_arn:
            self._note_registries(request.ecr_images(), log)
        else:
            self._grant_registries(request.ecr_images(), log)
        token = re.sub(r"[^A-Za-z0-9-]+", "-", request.key).strip("-")[:60]
        token = f"{token}-{secrets.token_hex(TOKEN_HEX_DIGITS // 2)}"
        base = f"{STAGING_PREFIX}/{token}"
        input_key = f"{base}/input/build-input.tar.gz"
        output_prefix = f"{base}/output"
        staged = [
            input_key,
            f"{output_prefix}/image.oci.tar",
            f"{output_prefix}/result.json",
        ]
        build_id: str | None = None
        finished = False
        began = self._clock()
        try:
            with tempfile.TemporaryDirectory(dir=Path(output).parent) as scratch:
                staged_input = Path(scratch) / "build-input.tar.gz"
                input_sha = remote.stage_input(request, staged_input)
                size = staged_input.stat().st_size
                log(
                    f"  remote arm64 builder: uploading {size / 1e6:.1f} MB of build "
                    f"input to s3://{self.bucket}/{input_key}"
                )
                self._upload(staged_input, input_key)
            minutes = max(
                MIN_BUILD_MINUTES, min(MAX_BUILD_MINUTES, request.timeout_minutes)
            )
            # A cancel during the upload must not start a build at all.
            self._raise_if_cancelled(request.key)
            build_id = self._start(input_key, input_sha, output_prefix, minutes)
            log(
                f"  remote arm64 builder: CodeBuild build {build_id} started "
                f"({self.compute_type}, timeout {minutes} min)"
            )
            build, tail = self._wait(build_id, request.key, minutes, log)
            finished = True  # completed: nothing left to stop, whatever its status
            status = build.get("buildStatus")
            if status != "SUCCEEDED":
                raise BuildError(
                    _failure(build, request.key, status, tail, self.log_group)
                )
            self._raise_if_cancelled(request.key)
            result = self._collect(build, output_prefix, output, log)
            return remote.RemoteBuildResult(
                build_id=result.build_id,
                manifest_digest=result.manifest_digest,
                tar_sha256=result.tar_sha256,
                tar_bytes=result.tar_bytes,
                buildkit_version=result.buildkit_version,
                seconds=self._clock() - began,
                details={
                    "computeType": self.compute_type,
                    "buildSeconds": _build_seconds(build),
                    "logGroup": self.log_group,
                },
            )
        finally:
            if build_id and not finished:
                try:
                    self._client("codebuild").stop_build(id=build_id)
                    log(f"  remote arm64 builder: stopped CodeBuild build {build_id}")
                except (ClientError, BotoCoreError) as error:
                    # Said, not raised: the build's own outcome is the error to keep.
                    log(
                        f"  remote arm64 builder: could not stop CodeBuild build "
                        f"{build_id}, which may still be running and billing; stop "
                        f"it in the CodeBuild console or with `aws codebuild "
                        f"stop-build --id {build_id}`: {error}"
                    )
            self._delete_staged(staged)

    def cancel(self) -> None:
        """Stop every build this builder is running, from any thread.

        The engine runs each build on a worker thread, where an interrupt of the
        publish never arrives; it calls this instead, and each running build's
        wait wakes at once, stops its CodeBuild build and deletes its staged
        objects. A build not yet started refuses to start."""
        self._cancelled.set()

    def _raise_if_cancelled(self, key: str) -> None:
        if self._cancelled.is_set():
            raise BuildError(f"the remote build of {key} was cancelled")

    def _pause(self, seconds: float) -> None:
        if self._sleep is time.sleep:
            self._cancelled.wait(seconds)
        else:
            self._sleep(seconds)

    def _s3_extra(self) -> dict:
        owner = self.expected_bucket_owner
        if owner == OWN_ACCOUNT:
            owner = self._account()[0]
        if owner:
            return {"ExpectedBucketOwner": owner}
        return {}

    def _upload(self, path: Path, key: str) -> None:
        try:
            self._client("s3").upload_file(
                str(path), self.bucket, key, ExtraArgs=self._s3_extra() or None
            )
        except (ClientError, BotoCoreError) as error:
            raise self._denied(error, f"upload the build input to {key}")

    def _start(self, input_key: str, input_sha: str, output_prefix: str, minutes: int):
        environment = [
            ("IDP_INPUT_URI", f"s3://{self.bucket}/{input_key}"),
            ("IDP_INPUT_SHA256", input_sha),
            ("IDP_OUTPUT_URI", f"s3://{self.bucket}/{output_prefix}"),
        ]
        try:
            started = self._client("codebuild").start_build(
                projectName=self.name,
                timeoutInMinutesOverride=minutes,
                environmentVariablesOverride=[
                    {"name": n, "value": v, "type": "PLAINTEXT"} for n, v in environment
                ],
            )
        except ClientError as error:
            raise self._denied(error, f"start a build of {self.name}")
        return started["build"]["id"]

    def _wait(
        self,
        build_id: str,
        key: str,
        minutes: int,
        log: Callable[[str], None],
    ) -> tuple[dict, collections.deque]:
        """The completed build and its last log lines; raises if the wait ends first."""
        codebuild = self._client("codebuild")
        deadline = self._clock() + (minutes + QUEUED_TIMEOUT_MINUTES + 15) * 60
        tail: collections.deque[str] = collections.deque(maxlen=LOG_TAIL_LINES)
        cursor: dict = {}
        while True:
            try:
                builds = codebuild.batch_get_builds(ids=[build_id]).get("builds", [])
            except ClientError as error:
                raise self._denied(error, f"read CodeBuild build {build_id}")
            if not builds:
                raise BuildError(f"CodeBuild build {build_id} of {key} is not found")
            build = builds[0]
            self._tail_logs(build, cursor, tail, log, key)
            if build.get("buildComplete"):
                break
            if self._clock() > deadline:
                raise BuildError(
                    f"CodeBuild build {build_id} of {key} did not finish within "
                    f"{minutes + QUEUED_TIMEOUT_MINUTES + 15} minutes; stopping it"
                )
            self._pause(self._poll)
            self._raise_if_cancelled(key)
        self._tail_logs(build, cursor, tail, log, key)
        return build, tail

    def _tail_logs(
        self,
        build: dict,
        cursor: dict,
        tail: collections.deque,
        log: Callable[[str], None],
        key: str = "",
    ) -> None:
        """Print the build's new log lines; quiet until the stream exists.

        Each poll reads the stream from the last timestamp printed, less
        :data:`LOG_OVERLAP_MS`, and skips events already printed by their id, so
        a line that becomes visible after a later one, or shares its timestamp
        with lines already read, is still printed, and printed once.
        """
        stream = (build.get("logs") or {}).get("streamName")
        group = (build.get("logs") or {}).get("groupName") or self.log_group
        if not stream:
            return
        seen: set = cursor.setdefault("seen", set())
        start = max(0, int(cursor.get("timestamp", 0)) - LOG_OVERLAP_MS)
        try:
            pages = (
                self._client("logs")
                .get_paginator("filter_log_events")
                .paginate(logGroupName=group, logStreamNames=[stream], startTime=start)
            )
            for page in pages:
                for event in page.get("events", []):
                    event_id = event.get("eventId")
                    if event_id in seen:
                        continue
                    seen.add(event_id)
                    stamp = int(event.get("timestamp") or 0)
                    cursor["timestamp"] = max(int(cursor.get("timestamp", 0)), stamp)
                    message = str(event.get("message", "")).rstrip("\n")
                    for line in message.splitlines():
                        tail.append(line)
                        log(
                            f"  [codebuild {key}] {line}"
                            if key
                            else f"  [codebuild] {line}"
                        )
        except ClientError as error:
            if _error_code(error) == "ResourceNotFoundException":
                return
            if not cursor.get("warned"):
                cursor["warned"] = True
                log(f"  remote arm64 builder: cannot read the build log: {error}")

    def _collect(
        self,
        build: dict,
        output_prefix: str,
        output: Path,
        log: Callable[[str], None],
    ) -> remote.RemoteBuildResult:
        s3 = self._client("s3")
        build_id = build["id"]
        try:
            raw = s3.get_object(
                Bucket=self.bucket,
                Key=f"{output_prefix}/result.json",
                **self._s3_extra(),
            )["Body"].read()
        except ClientError as error:
            raise BuildError(
                f"CodeBuild build {build_id} succeeded but its result.json cannot be "
                f"read: {error}"
            ) from None
        result = remote.read_result(raw, build_id)
        log(
            f"  remote arm64 builder: downloading {result.tar_bytes / 1e6:.1f} MB "
            f"image {result.manifest_digest} from build {build_id}"
        )
        try:
            s3.download_file(
                self.bucket,
                f"{output_prefix}/image.oci.tar",
                str(output),
                ExtraArgs=self._s3_extra() or None,
            )
        except (ClientError, BotoCoreError) as error:
            raise BuildError(
                f"CodeBuild build {build_id} succeeded but its image cannot be "
                f"downloaded: {error}"
            ) from None
        remote.verify_download(output, result)
        return result

    def _delete_staged(self, keys: list[str], strict: bool = False) -> None:
        """Delete staged objects. After a build, a failure is ignored so that it
        never hides the build's own outcome (``delete --bucket`` sweeps later);
        with ``strict``, any key S3 did not delete is an error naming it."""
        try:
            answer = self._client("s3").delete_objects(
                Bucket=self.bucket,
                Delete={"Objects": [{"Key": k} for k in keys], "Quiet": True},
                **self._s3_extra(),
            )
        except (ClientError, BotoCoreError) as error:
            if strict:
                raise BuildError(
                    f"could not delete staged objects in s3://{self.bucket}: {error}"
                ) from None
            return
        failed = answer.get("Errors") or []
        if strict and failed:
            first = failed[0]
            raise BuildError(
                f"could not delete {len(failed)} staged object(s) in "
                f"s3://{self.bucket}, first {first.get('Key')}: {first.get('Code')} "
                f"{first.get('Message', '')}".rstrip()
            )

    def _abort_staged_uploads(self) -> int:
        """Abort multipart uploads left under the staging prefix; how many."""
        s3 = self._client("s3")
        aborted = 0
        for page in s3.get_paginator("list_multipart_uploads").paginate(
            Bucket=self.bucket, Prefix=f"{STAGING_PREFIX}/", **self._s3_extra()
        ):
            for upload in page.get("Uploads", []):
                s3.abort_multipart_upload(
                    Bucket=self.bucket,
                    Key=upload["Key"],
                    UploadId=upload["UploadId"],
                    **self._s3_extra(),
                )
                aborted += 1
        return aborted

    # ------------------------------------------------------------- delete

    def delete(
        self, log: Callable[[str], None] = print, sweep_bucket: bool = False
    ) -> list[str]:
        """Remove this builder's project, role and log group, where tagged as ours.

        With ``sweep_bucket``, also delete every object left under the staging
        prefix of :attr:`bucket` (an interrupted publish can leave some) and abort
        any unfinished multipart upload there; an object S3 does not delete is an
        error, not a line in the report. Needs :data:`DELETE_PERMISSIONS`.
        """
        removed: list[str] = []
        codebuild, iam, logs = (
            self._client("codebuild"),
            self._client("iam"),
            self._client("logs"),
        )
        # Every ownership check runs before anything is deleted, so a refusal
        # leaves all three as they were.
        projects = codebuild.batch_get_projects(names=[self.name]).get("projects", [])
        if projects:
            tags = {t["key"]: t["value"] for t in projects[0].get("tags", [])}
            self._owned(tags, f"the CodeBuild project {self.name}")
        role = None
        if not self.managed_role_arn:  # a managed role is not the builder's to delete
            try:
                role = iam.get_role(RoleName=self.role_name)["Role"]
            except ClientError as error:
                if _error_code(error) != "NoSuchEntity":
                    raise
        if role is not None:
            tags = {t["Key"]: t["Value"] for t in role.get("Tags", [])}
            self._owned(tags, f"the IAM role {self.role_name}")
        try:
            group_tags = logs.list_tags_for_resource(
                resourceArn=self._arn("logs", f"log-group:{self.log_group}")
            ).get("tags", {})
        except ClientError as error:
            if _error_code(error) != "ResourceNotFoundException":
                raise
            group_tags = None
        if group_tags is not None:
            self._owned(group_tags, f"the log group {self.log_group}")

        if projects:
            codebuild.delete_project(name=self.name)
            removed.append(f"CodeBuild project {self.name}")
        if role is not None:
            names = iam.list_role_policies(RoleName=self.role_name)["PolicyNames"]
            for policy in names:
                iam.delete_role_policy(RoleName=self.role_name, PolicyName=policy)
            iam.delete_role(RoleName=self.role_name)
            removed.append(f"IAM role {self.role_name}")
        if group_tags is not None:
            logs.delete_log_group(logGroupName=self.log_group)
            removed.append(f"log group {self.log_group}")
        if sweep_bucket:
            s3 = self._client("s3")
            keys: list[str] = []
            for page in s3.get_paginator("list_objects_v2").paginate(
                Bucket=self.bucket, Prefix=f"{STAGING_PREFIX}/", **self._s3_extra()
            ):
                keys += [o["Key"] for o in page.get("Contents", [])]
            for start in range(0, len(keys), 1000):
                self._delete_staged(keys[start : start + 1000], strict=True)
            if keys:
                removed.append(f"{len(keys)} staged objects in s3://{self.bucket}")
            aborted = self._abort_staged_uploads()
            if aborted:
                removed.append(
                    f"{aborted} unfinished staged uploads in s3://{self.bucket}"
                )
        for line in removed:
            log(f"removed {line}")
        return removed


def publish_remote_builder(
    mode: str,
    region: str,
    bucket: str | None,
    expected_bucket_owner: str | None = None,
) -> CodeBuildArm64Builder | None:
    """The remote arm64 builder a publish offers the image engine, or ``None``.

    ``None`` when ``mode`` is ``never`` or the publish has no bucket to stage the
    build's input and output in (``remote.remote_unavailable_reason`` says which).
    Constructing it calls no AWS API: its project, role and log group are created
    (or found and reused) only when an image first needs it. ``idp-cli publish``
    and ``idp-feature-cli publish`` both use it.
    """
    if mode == "never" or not bucket:
        return None
    return CodeBuildArm64Builder(
        region, bucket, expected_bucket_owner=expected_bucket_owner
    )


def _build_seconds(build: dict) -> float | None:
    start, end = build.get("startTime"), build.get("endTime")
    if start is None or end is None:
        return None
    try:
        return (end - start).total_seconds()
    except (TypeError, AttributeError):
        return None


def _failure(build: dict, key: str, status: object, tail, group: str) -> str:
    phase = next(
        (
            p
            for p in reversed(build.get("phases") or [])
            if p.get("phaseStatus") not in (None, "SUCCEEDED")
        ),
        None,
    )
    where = ""
    if phase:
        reasons = "; ".join(
            str(c.get("message") or c.get("statusCode") or "")
            for c in phase.get("contexts") or []
        ).strip("; ")
        where = f" in phase {phase.get('phaseType')}" + (
            f" ({reasons})" if reasons else ""
        )
    stream = (build.get("logs") or {}).get("streamName") or "?"
    lines = "\n    ".join(tail) if tail else "(no log lines were read)"
    return (
        f"CodeBuild build {build.get('id')} of image {key} ended {status}{where}. "
        f"Its log is in CloudWatch Logs group {group}, stream {stream}; the last "
        f"lines:\n    {lines}"
    )


# --------------------------------------------------------------------------- #
# python -m idp_sdk._core.remote_arm64_builder
# --------------------------------------------------------------------------- #


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m idp_sdk._core.remote_arm64_builder"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    delete = sub.add_parser(
        "delete",
        help="remove the remote arm64 builder's CodeBuild project, IAM role and log "
        "group in one Region (only resources it tagged as its own)",
    )
    delete.add_argument("--region", required=True)
    delete.add_argument(
        "--name", default=None, help=f"default: {NAME_VARIABLE} or {DEFAULT_NAME}"
    )
    delete.add_argument(
        "--bucket",
        default=None,
        help=f"also delete objects left under s3://<bucket>/{STAGING_PREFIX}/",
    )
    args = parser.parse_args(argv)
    try:
        # The sweep deletes objects, so the bucket must be this account's.
        builder = CodeBuildArm64Builder(
            args.region,
            args.bucket or "",
            name=args.name,
            expected_bucket_owner=OWN_ACCOUNT if args.bucket else None,
        )
        removed = builder.delete(sweep_bucket=bool(args.bucket))
    except (BuildError, ClientError, BotoCoreError) as error:
        print(f"remote arm64 builder: {error}", file=sys.stderr)
        return 1
    if not removed:
        print(f"nothing to remove: no {builder.name} builder in {args.region}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
