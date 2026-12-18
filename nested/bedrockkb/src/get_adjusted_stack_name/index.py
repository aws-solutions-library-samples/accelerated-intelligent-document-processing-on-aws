# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Lower-case a name for the knowledge-base stack (``Custom::GetLowercase``).

Serves two custom resources in ``nested/bedrockkb/template.yaml``:

- ``AdjustedStackNameG2``: the stack name lower-cased and cut to 32 characters, for
  names that allow neither upper case nor more length.
- ``S3VectorBucketNameLowercaseG2`` (``ExactS3VectorBucketName: "true"``): the
  stack's own S3 vector bucket name exactly as the S3 Vectors handler derives it,
  so the IAM grant built from it matches that bucket. That handler's
  ``sanitize_bucket_name()`` changes a name only by collapsing ``--`` or by
  truncating one longer than 63 characters. A name with ``--`` becomes one no
  vector bucket can have (``_`` is not allowed); one longer than 63 characters
  already is one. Either way the grant built from it matches no bucket.

Answered through the custom-resource contract (``idp_common.cfn.custom_resource``):
the physical id is the one CloudFormation sent, else one fixed per stack and resource,
and a Delete removes nothing in any row, because nothing is created.
"""

import logging
import os

from idp_common.cfn import custom_resource

logger = logging.getLogger()
logger.setLevel(getattr(logging, os.environ.get("LOG_LEVEL", "INFO")))


def lowercase(properties: dict) -> str:
    """The ``OutputString`` for one resource's properties."""
    output = str(properties.get("InputString", "")).lower()
    if properties.get("ExactS3VectorBucketName") == "true":
        if "--" in output:
            output = "not_derivable"
    else:
        output = output[:32]
    return output


def compute(request):
    """Create and Update: the same pure computation."""
    return custom_resource.Created(data={"OutputString": lowercase(request.properties)})


def handler(event, context):
    logger.info("%s %s", event.get("RequestType"), event.get("LogicalResourceId"))
    return custom_resource.run(event, context, create=compute, remove_created=None)
