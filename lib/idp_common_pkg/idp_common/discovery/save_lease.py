# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The per-profile lease that serialises discovery saves into one profile.

Both discovery flows save by reading the whole profile, changing it and writing it
back: classes discovery merges one discovered class into ``classes``, rules
discovery adds to ``policy_classes``. Several discovery jobs routinely save into one
profile at once (one per uploaded document, or one per cluster of a multi-document
run), and without coordination they collide on the profile's conditional write and
retry with backoff until one of them runs out of attempts.

The lease is one item in the configuration table, keyed by profile, created with a
conditional put that succeeds only when no unexpired lease exists and deleted on
exit only by its holder. Classes and rules discovery take the same item, so every
discovery save into a profile runs one at a time. A save that cannot take the lease
within :data:`DISCOVERY_SAVE_LEASE_WAIT_SECONDS` fails rather than writing
unguarded, and a holder that died is taken over once its lease is older than
:data:`DISCOVERY_SAVE_LEASE_SECONDS`.

The lease coordinates discovery jobs only. A person saving the profile in the web
UI, the CLI, and the upload resolver's Replace clear do not take it, which is why
each save under the lease is still conditional on the profile it read and retried
on a conflict.
"""

import contextlib
import logging
import secrets
import time
from typing import Any, Iterator

logger = logging.getLogger(__name__)

#: How long one discovery save may hold a profile's lease before another save may
#: take it over. A save is one configuration read and one write (plus its
#: revision), so this is far above what one needs; it bounds how long a save that
#: died while holding the lease can block the next one.
DISCOVERY_SAVE_LEASE_SECONDS = 300

#: How long a save waits for another discovery save into the same profile.
DISCOVERY_SAVE_LEASE_WAIT_SECONDS = 60

#: Longest wait between two attempts to take the lease.
_LEASE_POLL_CAP_SECONDS = 2.0


def discovery_save_lease_key(version: str) -> dict:
    """The configuration-table key of the lease item for profile ``version``."""
    return {"Configuration": f"DiscoverySaveLease#{version}"}


@contextlib.contextmanager
def discovery_save_lease(table: Any, version: str, job: str) -> Iterator[None]:
    """Hold profile ``version``'s discovery save lease for one read-modify-write.

    ``table`` is the configuration table (a boto3 ``Table``); ``job`` names the
    discovery flow ("Class Discovery", "Policy Discovery") in the error raised when
    the lease cannot be taken in time.
    """
    from botocore.exceptions import ClientError

    key = discovery_save_lease_key(version)
    token = secrets.token_hex(16)
    deadline = time.monotonic() + DISCOVERY_SAVE_LEASE_WAIT_SECONDS
    delay = 0.05
    while True:
        now = int(time.time())
        try:
            table.put_item(
                Item={
                    **key,
                    "LeaseToken": token,
                    "LeaseExpiresAt": now + DISCOVERY_SAVE_LEASE_SECONDS,
                },
                ConditionExpression=(
                    "attribute_not_exists(Configuration) OR LeaseExpiresAt < :now"
                ),
                ExpressionAttributeValues={":now": now},
            )
            break
        except ClientError as e:
            if (
                e.response.get("Error", {}).get("Code")
                != "ConditionalCheckFailedException"
            ):
                raise
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"Configuration profile '{version}' has been held by another "
                f"discovery save for over {DISCOVERY_SAVE_LEASE_WAIT_SECONDS}s, so "
                f"this {job} job's result was not saved. Either another job is "
                f"still saving, or one stopped while saving and its hold expires "
                f"{DISCOVERY_SAVE_LEASE_SECONDS}s after it began. Run the upload "
                f"again."
            )
        time.sleep(delay)
        delay = min(delay * 2, _LEASE_POLL_CAP_SECONDS)
    try:
        yield
    finally:
        try:
            table.delete_item(
                Key=key,
                ConditionExpression="LeaseToken = :token",
                ExpressionAttributeValues={":token": token},
            )
        except ClientError as e:
            # Expired and taken over by another save: that save owns it now.
            logger.warning(f"Could not release the discovery save lease: {e}")
