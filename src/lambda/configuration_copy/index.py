# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""ConfigurationCopyFunction: copies listed files from the artifacts bucket into a stack bucket (CopyConfigurationFilesG2, CopySampleFilesG2).

Moved out of the template's inline code so it is linted, type-checked and
built into an image like every other handler. A Delete removes nothing in any
stack status (``idp_common.cfn.custom_resource``): the copied files may be
needed by other resources, and the bucket is the stack's to empty.
"""

import json
import logging
import os

import boto3
from botocore.config import Config

from idp_common.cfn import custom_resource
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))


def handler(event, context):
    # The ResponseURL is a presigned callback: kept out of the log.
    logger.info(
        json.dumps(sanitize_event_for_logging(event, extra_deny_keys=("responseurl",)))
    )
    return custom_resource.run(event, context, create=copy_files, remove_created=None)


def copy_files(request):
    """Create and Update: copy each listed file (an overwrite, so idempotent)."""
    props = request.properties
    try:
        source_bucket = props["SourceBucket"]
        source_prefix = props["SourcePrefix"]
        target_bucket = props["TargetBucket"]
        target_prefix = props.get("TargetPrefix", "")

        file_list = props.get("FileList", [])

        # Private-mode S3 client - virtual-host addressing ensures the
        # SigV4 host header matches the VPC interface endpoint DNS.
        s3_endpoint_url = os.environ.get("S3_ENDPOINT_URL") or None
        s3_addressing = "virtual" if s3_endpoint_url else "path"
        s3_client = boto3.client(
            "s3",
            endpoint_url=s3_endpoint_url,
            config=Config(
                signature_version="s3v4", s3={"addressing_style": s3_addressing}
            ),
        )
    except Exception as e:
        logger.error(f"Error: {str(e)}")
        raise custom_resource.CustomResourceError(
            f"Error copying configuration files: {str(e)}"
        ) from e

    # Copy files explicitly from the provided list
    copied_count = 0

    for relative_file_path in file_list:
        # Skip empty entries
        if not relative_file_path.strip():
            continue

        # Construct source key
        source_key = f"{source_prefix}/{relative_file_path}"

        # Construct target key with optional target prefix
        if target_prefix:
            target_key = f"{target_prefix}/{relative_file_path}"
        else:
            target_key = relative_file_path

        logger.info(
            f"Copying {source_bucket}/{source_key} to {target_bucket}/{target_key}"
        )

        try:
            copy_source = {"Bucket": source_bucket, "Key": source_key}
            s3_client.copy_object(
                CopySource=copy_source, Bucket=target_bucket, Key=target_key
            )
            copied_count += 1
        except Exception as copy_error:
            logger.warning(f"Failed to copy {source_key}: {str(copy_error)}")
            # Continue with other files instead of failing the entire operation

    logger.info(f"Successfully copied {copied_count} configuration files")
    return custom_resource.Created(
        data={"CopiedFiles": copied_count},
        reason=f"Successfully copied {copied_count} configuration files",
    )
