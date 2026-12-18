# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Custom resource: build the DMN engine jar, once per source hash.

The jar is stored as ``dmn-engine/<BuildHash>.jar`` and that key is the resource's physical
id and its ``JarKey`` attribute, which the engine function's ``Code`` names. So

* an update that does not change the source finds the jar and builds nothing;
* an update that changes it gets a new physical id, so CloudFormation deletes the old
  resource, and with it the old jar, only after the update has succeeded;
* a rollback keeps, or rebuilds, the previous jar under its own key.

The wait is spread over polls: crhelper re-invokes this function from an EventBridge rule
every two minutes until the build settles, so the build has CloudFormation's hour for a
custom resource rather than Lambda's 15 minutes.
"""

from __future__ import annotations

import logging
import re
from os import getenv

import boto3
from botocore.exceptions import ClientError
from crhelper import CfnResource  # type: ignore[import-untyped]

from idp_common.cfn import custom_resource

LOGGER = logging.getLogger(__name__)
HELPER = CfnResource(json_logging=True, log_level=getenv("LOG_LEVEL", "INFO"))

try:
    CODEBUILD = boto3.client("codebuild")
    S3 = boto3.client("s3")
except Exception as init_exception:  # pylint: disable=broad-except
    HELPER.init_failure(init_exception)

BUILD_HASH = re.compile(r"^[0-9a-f]{16}$")


def jar_key(build_hash: str) -> str:
    if not BUILD_HASH.match(build_hash or ""):
        raise ValueError(
            f"BuildHash must be 16 lowercase hex characters, got {build_hash!r}"
        )
    return f"dmn-engine/{build_hash}.jar"


def jar_exists(bucket: str, key: str) -> bool:
    try:
        S3.head_object(Bucket=bucket, Key=key)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in (
            "404",
            "NoSuchKey",
            "NotFound",
        ):
            return False
        raise
    return True


@HELPER.create
@HELPER.update
def start_build(event, _context):
    """Start the build unless the jar for this source hash is already stored."""
    properties = event["ResourceProperties"]
    key = jar_key(properties["BuildHash"])
    HELPER.Data["JarKey"] = key
    if jar_exists(properties["BucketName"], key):
        LOGGER.info("jar %s already exists; not rebuilding", key)
        return key
    build_id = CODEBUILD.start_build(
        projectName=properties["ProjectName"],
        environmentVariablesOverride=[
            {"name": "JAR_KEY", "value": key, "type": "PLAINTEXT"}
        ],
    )["build"]["id"]
    LOGGER.info("started build %s for %s", build_id, key)
    HELPER.Data["build_id"] = build_id
    return key


@HELPER.poll_create
@HELPER.poll_update
def poll_build(event, _context):
    """The physical id once the jar is stored; None to poll again."""
    properties = event["ResourceProperties"]
    data = event.get("CrHelperData", {})
    key = jar_key(properties["BuildHash"])
    build_id = data.get("build_id")
    if not build_id:
        return key
    builds = CODEBUILD.batch_get_builds(ids=[build_id])["builds"]
    if not builds:
        raise RuntimeError(f"could not find build {build_id}")
    status = builds[0]["buildStatus"]
    LOGGER.info("build %s status: %s", build_id, status)
    if status == "IN_PROGRESS":
        return None
    if status != "SUCCEEDED":
        raise RuntimeError(
            f"the DMN engine build ended {status} (build {build_id}); the cause is in "
            "that build's log in the stack's EngineBuildProject log group"
        )
    if not jar_exists(properties["BucketName"], key):
        raise RuntimeError(f"the build {build_id} succeeded but stored no jar at {key}")
    return key


def delete(request):
    """Delete this resource's jar, so the bucket can be deleted with the stack.

    Called by the custom-resource contract on a real deletion, and when an update
    replaced the resource (a new ``BuildHash`` is a new key, so the old jar goes). A
    rollback Delete removes nothing (``remove_created=None``): the jar may be one the
    restored release's resource also names, since the key is a function of the hash.
    """
    key = request.physical_id
    bucket = request.properties.get("BucketName", "")
    if not bucket or not key.startswith("dmn-engine/"):
        return
    try:
        S3.delete_object(Bucket=bucket, Key=key)
    except ClientError as error:
        # A bucket already gone, or a key never written, leaves nothing to clean up.
        LOGGER.warning("could not delete %s/%s: %s", bucket, key, error)


def handler(event, context):
    """Lambda entry point: a Delete under the custom-resource contract, the rest crhelper."""
    if custom_resource.answer_delete(
        event, context, destroy=delete, remove_created=None
    ):
        return
    HELPER(event, context)
