# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Run a live-test driver against a leased pool account.

``scripts/test_pool/lease.py acquire`` writes an AWS profile, ``idp-pool-<n>``,
that assumes the leased account's CI role. A driver started with
``IDP_TEST_ACCOUNT_PROFILE=idp-pool-<n>`` calls :func:`apply_pool_account_profile`
first thing in ``main()``, which makes that profile the one every boto3 client
and every ``aws``/``sam``/``idp-cli`` subprocess resolves:

* ``AWS_PROFILE`` and ``AWS_DEFAULT_PROFILE`` are set to it;
* the static credential variables (``AWS_ACCESS_KEY_ID`` and friends) are removed,
  because the SDK reads them before any profile, so a sandbox's ambient
  credentials would otherwise silently win and the run would land in another
  account.

With the variable unset nothing changes, and ``AWS_PROFILE`` keeps its usual
meaning. The lease profiles use ``source_profile`` or ``credential_source =
Ec2InstanceMetadata``/``EcsContainer``, never ``Environment``, so removing the
static variables cannot take away the base credentials the profile needs.
"""

from __future__ import annotations

import os
from typing import Callable, MutableMapping, Optional

ENV_VAR = "IDP_TEST_ACCOUNT_PROFILE"
STATIC_CREDENTIAL_VARS = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_SECURITY_TOKEN",
)


def apply_pool_account_profile(
    environ: Optional[MutableMapping[str, str]] = None,
    log: Callable[[str], None] = print,
) -> Optional[str]:
    """Point this process at ``$IDP_TEST_ACCOUNT_PROFILE``. Returns the profile, or None."""
    env = os.environ if environ is None else environ
    profile = (env.get(ENV_VAR) or "").strip()
    if not profile:
        return None
    env["AWS_PROFILE"] = profile
    env["AWS_DEFAULT_PROFILE"] = profile
    removed = [k for k in STATIC_CREDENTIAL_VARS if env.pop(k, None) is not None]
    note = f"; removed ambient {', '.join(removed)}" if removed else ""
    log(f"Using pool account profile {profile} ({ENV_VAR}){note}")
    return profile
