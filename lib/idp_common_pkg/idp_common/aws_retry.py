# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Retry settings for the AWS clients ``idp_common`` builds for document records,
configuration and document payloads.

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
``standard``, 6 attempts       100%        98%         86%          15 s median, 31 bound
=============================  ==========  ==========  ===========  ======================

So these clients use ``standard`` mode with six attempts for DynamoDB and five for
S3, the attempt count ``legacy`` gave every service other than DynamoDB.

``standard`` sleeps ``rand(0, 1) * min(2 ** i, 20)`` seconds before retry ``i`` of a
throttle, so six attempts sleep 15.5 s on average and at most 31 s (1 + 2 + 4 + 8 +
16), where ``legacy`` always slept 25.5 s. Sampled, 3% of calls throttled throughout
pass 25 s and 0.2% pass 28 s. For a processing step that is well inside its Lambda
timeout. ``DynamoDBClient`` also serves the API resolvers, whose dispatcher stops
waiting at 29 s: there a call throttled throughout ended in an error after 25.5 s
under ``legacy``, usually ends in one sooner now, and in about 0.2% of such calls
ends in the dispatcher's timeout instead. ``test_aws_retry`` computes the bound from
botocore's own backoff so it cannot drift from this text. The mode is stated rather
than inherited, so a later botocore default cannot change it unnoticed. The settings
apply to exactly these clients: ``DynamoDBClient`` (the tracking table, and the
review, history and notification stores built on it), ``ConfigurationManager``'s
table, ``s3.get_s3_client()``, the S3 clients ``Document`` builds, and
``ConfigRevisionStore``. They travel with ``idp_common``, so they hold in the
container images, which bundle botocore 1.44, and on the shared layers, which use the
Lambda runtime's botocore. Every other client, in ``idp_common`` and in the Lambda
handlers, takes botocore's default.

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
