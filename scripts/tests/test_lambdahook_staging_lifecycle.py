# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Copies a LambdaHook call stages in S3 expire after a day.

``BedrockClient`` uploads the image or document a LambdaHook call carries under a
fixed prefix of the working bucket (processing functions) or the discovery bucket
(discovery functions) and passes the hook an S3 reference. Nothing deletes the copy
after the call, and both buckets are versioned, so without a rule of their own the
copies were kept for the bucket's whole retention period (365 days by default for
the discovery bucket), and a retried call kept one more each time.

The prefix is read from the client's source, so a change there that this rule does
not follow fails here.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from gate_premises import load_template

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
CLIENT = REPO / "lib" / "idp_common_pkg" / "idp_common" / "bedrock" / "client.py"
STAGING_BUCKETS = ("WorkingBucket", "DiscoveryBucket")
MAX_DAYS = 1


def _staging_prefixes() -> set[str]:
    keys = re.findall(
        r'_key = f"([a-z0-9/_-]+/)\{uuid', CLIENT.read_text(encoding="utf-8")
    )
    return set(keys)


def test_the_client_stages_under_one_prefix():
    prefixes = _staging_prefixes()
    assert prefixes == {"temp/lambdahook/"}, (
        f"BedrockClient stages LambdaHook copies under {sorted(prefixes)}; update "
        f"the lifecycle rules in template.yaml and this test together"
    )


@pytest.mark.parametrize("bucket", STAGING_BUCKETS)
def test_staged_copies_expire_with_their_noncurrent_versions(bucket):
    (prefix,) = _staging_prefixes()
    body = load_template(REPO / "template.yaml")["Resources"][bucket]
    rules = body["Properties"]["LifecycleConfiguration"]["Rules"]
    matching = [
        r
        for r in rules
        if r.get("Status") == "Enabled"
        and (r.get("Prefix") or (r.get("Filter") or {}).get("Prefix")) == prefix
    ]
    assert matching, f"{bucket} has no enabled lifecycle rule for {prefix}"
    rule = matching[0]
    assert isinstance(rule.get("ExpirationInDays"), int)
    assert rule["ExpirationInDays"] <= MAX_DAYS
    noncurrent = (rule.get("NoncurrentVersionExpiration") or {}).get("NoncurrentDays")
    assert isinstance(noncurrent, int) and noncurrent <= MAX_DAYS, (
        f"{bucket} is versioned, so expiring the current version only adds a "
        f"delete marker; the {prefix} rule needs NoncurrentVersionExpiration too"
    )
    assert body["Properties"]["VersioningConfiguration"]["Status"] == "Enabled"
