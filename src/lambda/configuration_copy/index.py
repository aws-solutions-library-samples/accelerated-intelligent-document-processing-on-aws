# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""ConfigurationCopyFunction: copies listed files from the artifacts bucket into a stack bucket (CopyConfigurationFiles, CopySampleFiles).

Moved out of the template's inline code so it is linted, type-checked and
built into an image like every other handler.
"""

import json
import logging
import os

import boto3
import cfnresponse
from botocore.config import Config
from log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(logging.INFO)


def physical_id(event):
    # The id CloudFormation sent, else one fixed per stack and resource. A new
    # id on an Update reads as a replacement, and CloudFormation then sends a
    # Delete for the old one.
    parts = str(event.get("StackId", "")).split("/")
    stack = parts[1] if len(parts) > 2 else ""
    logical = event.get("LogicalResourceId", "")
    return event.get("PhysicalResourceId") or (
        f"{stack}-{logical}" if stack else logical
    )


def handler(event, context):
    # The ResponseURL is a presigned callback: kept out of the log.
    logger.info(
        json.dumps(sanitize_event_for_logging(event, extra_deny_keys=("responseurl",)))
    )

    try:
        source_bucket = event["ResourceProperties"]["SourceBucket"]
        source_prefix = event["ResourceProperties"]["SourcePrefix"]
        target_bucket = event["ResourceProperties"]["TargetBucket"]
        target_prefix = event["ResourceProperties"].get("TargetPrefix", "")

        file_list = event["ResourceProperties"].get("FileList", [])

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

        if event["RequestType"] == "Create" or event["RequestType"] == "Update":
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
            cfnresponse.send(
                event,
                context,
                cfnresponse.SUCCESS,
                {"CopiedFiles": copied_count},
                reason=f"Successfully copied {copied_count} configuration files",
                physicalResourceId=physical_id(event),
            )

        elif event["RequestType"] == "Delete":
            # For delete, we don't need to clean up the configuration files
            # as they may be needed by other resources
            logger.info("Delete request - no action needed for configuration files")
            cfnresponse.send(
                event,
                context,
                cfnresponse.SUCCESS,
                {},
                reason="Delete completed - configuration files retained",
                physicalResourceId=physical_id(event),
            )

    except Exception as e:
        logger.error(f"Error: {str(e)}")
        cfnresponse.send(
            event,
            context,
            cfnresponse.FAILED,
            {},
            reason=f"Error copying configuration files: {str(e)}",
            physicalResourceId=physical_id(event),
        )
