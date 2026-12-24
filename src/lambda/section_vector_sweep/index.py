# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Daily deletion of the section vectors of expired documents (#2176).

A document past its tracking row's ``ExpiresAfter`` (``DataRetentionInDays``) is
removed by the S3 lifecycle rules and DynamoDB TTL, which never pass through the
delete path that removes its vectors. Each vector carries the same expiry as
``expires_at``, and a search already leaves out an expired one; this run deletes
them. It lists the index in :data:`SEGMENTS` parallel segments, stops before the
function's timeout, and says in its result whether it finished; an unfinished run
is repeated in full by the next day's.
"""

import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor

from idp_common import section_vectors

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

#: Seconds left for the final deletes after the listing stops.
SAFETY_MARGIN_SECONDS = 60
#: Parallel ListVectors segments (the service allows up to 16).
SEGMENTS = 8


def handler(event, context):
    remaining_ms = context.get_remaining_time_in_millis() if context else 900_000
    deadline = time.monotonic() + max(0.0, remaining_ms / 1000 - SAFETY_MARGIN_SECONDS)
    now = int(time.time())
    import boto3

    client = boto3.client("s3vectors")
    with ThreadPoolExecutor(max_workers=SEGMENTS) as pool:
        parts = list(
            pool.map(
                lambda i: section_vectors.sweep_expired(
                    client=client,
                    now=now,
                    deadline=deadline,
                    segment_index=i,
                    segment_count=SEGMENTS,
                ),
                range(SEGMENTS),
            )
        )
    result = {
        "scanned": sum(p["scanned"] for p in parts),
        "deleted": sum(p["deleted"] for p in parts),
        "complete": int(all(p["complete"] for p in parts)),
    }
    logger.info("Section vector sweep: %s", json.dumps(result))
    if not result["complete"]:
        logger.warning(
            "The sweep stopped before listing the whole index; the next run repeats it"
        )
    return result
