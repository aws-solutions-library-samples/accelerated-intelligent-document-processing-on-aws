# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Supply the region that ``handler.py`` needs at import time.

``start_ingestion_job_custom_resource/handler.py`` builds its bedrock-agent client
at module scope (``CLIENT = boto3.client('bedrock-agent')``), which is correct for
a Lambda — the runtime always sets ``AWS_REGION``. The suite's ``mock_client``
fixture imports that module, so it inherits the requirement: with no region
resolvable botocore raises ``NoRegionError`` and all nine tests error at setup.

The region is supplied here rather than by whatever starts pytest, so that no caller
has to know. ``make test`` and both CIs strip the machine's
AWS environment precisely so a suite that depends on an ambient one fails locally
instead of only on a CI runner; a pin in the caller would defeat that. See #988.

A conftest is the route here rather than a lazily-built client because building the
client lazily would be a change to a deployed Lambda handler, and what is wrong is
the test harness's assumption rather than the handler: the module-level client is
correct in production and a warm invocation reuses it. The region is what this suite
needs, so this suite is where it belongs. Nothing reaches AWS — ``handler.CLIENT`` is
replaced with a ``MagicMock`` before any call.

Scope note: this ``setdefault`` re-supplies a region for **everything** this
directory imports, not just ``handler``. ``handler`` is the only module here, and
it builds exactly one client.
"""

from __future__ import annotations

import os

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")


FIRST_PARTY_UNDER_TEST = ("idp_common",)


# Fail fast if a first-party package resolves outside this checkout. These tests import
# the library as an external dependency, so nothing puts its source on `sys.path` and the
# editable-install pointer alone decides which revision runs. On a machine sharing one
# interpreter between checkouts that pointer is rewritten by whoever last ran
# `make test-cicd`, and the wrong tree produces a green run describing other code.
#
# The imports sit inside the function deliberately: this block is appended after a
# module's own imports, and module-level imports there are an E402 lint failure.
#
# Rationale, and the identity-vs-ancestry distinction:
# scripts/tests/first_party_provenance.py
def _assert_first_party_provenance(packages):
    import pathlib as _pathlib
    import sys as _sys

    for ancestor in _pathlib.Path(__file__).resolve().parents:
        gate = ancestor / "scripts" / "tests" / "first_party_provenance.py"
        if not gate.is_file():
            continue
        _sys.path.insert(0, str(gate.parent))
        try:
            from first_party_provenance import assert_resolves_in

            for package in packages:
                assert_resolves_in(package, __file__)
        finally:
            # By value: assert_resolves_in puts this checkout's roots first on
            # sys.path, so position 0 is no longer the entry added above.
            _sys.path.remove(str(gate.parent))
        return


_assert_first_party_provenance(FIRST_PARTY_UNDER_TEST)
