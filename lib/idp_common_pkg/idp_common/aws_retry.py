# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Retry settings for the AWS clients on the per-document path.

A boto3 client built with no ``retries`` setting takes botocore's default, and
botocore 1.44.0 changed that default from ``legacy`` to ``standard``. For the calls a
document makes on every step (tracking-table writes, configuration reads, document
payloads in S3), that shortens how long a throttle the client rides out before the
step fails. Step Functions then reruns the whole step, including the step's Bedrock
calls, which is the cost these settings avoid. (The Bedrock client itself is not
affected: it states its own retry settings.) Measured through a
real client on botocore 1.44.22, with every attempt throttled until a burst ends:

=============================  ==========  ==========  ===========  ======================
DynamoDB client                3 s burst   5 s burst   10 s burst   all attempts throttled
=============================  ==========  ==========  ===========  ======================
``legacy`` (before 1.44.0)     100%        100%        100%         25.5 s
``standard`` default (4)       58%         14%         0%           3.5 s median, 6.7 max
``standard``, 6 attempts       100%        98%         86%          15 s median, 27 max
=============================  ==========  ==========  ===========  ======================

So the per-document clients use ``standard`` mode with six attempts for DynamoDB,
whose worst case (about 27 s) matches the 25.5 s ``legacy`` spent, so no Lambda
timeout sized against today's behaviour gets tighter; and five for S3, the attempt
count ``legacy`` gave every service other than DynamoDB. The mode is stated rather
than inherited, so a later botocore default cannot change it unnoticed. The settings
travel with ``idp_common``, so they apply wherever its clients are built: in the
container images, which bundle botocore 1.44, and on the shared layers, which use the
Lambda runtime's botocore.

``standard`` mode also keeps a per-client retry quota: under sustained failure a
long-lived client stops retrying after a run of failed calls and starts again as
calls succeed. These settings do not change that; it is what stops a fleet of warm
Lambdas from amplifying an outage, and the state machine's ``Retry`` is what carries
the work past it. ``tests/unit/test_botocore_retry_defaults.py`` measures the
defaults and ``tests/unit/test_aws_retry.py`` measures these settings.
"""

from botocore.config import Config

#: DynamoDB calls on the per-document path (tracking, configuration).
DYNAMODB_RETRY_CONFIG = Config(retries={"mode": "standard", "total_max_attempts": 6})

#: S3 calls on the per-document path (shared client, document payloads, revisions).
S3_RETRY_CONFIG = Config(retries={"mode": "standard", "total_max_attempts": 5})

__all__ = ["DYNAMODB_RETRY_CONFIG", "S3_RETRY_CONFIG"]
