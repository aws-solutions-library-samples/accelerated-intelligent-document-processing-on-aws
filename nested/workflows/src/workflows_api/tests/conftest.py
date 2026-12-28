# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Provenance guard for the Workflow API handler suite.

See `scripts/tests/first_party_provenance.py` for the rationale and for the
identity-versus-ancestry distinction the check turns on. The suite imports
`idp_common` directly (it patches `idp_common.cognito_id_token`'s key-set client
to verify locally minted ID tokens), so a run must use this checkout's copy.
"""

FIRST_PARTY_UNDER_TEST = ("idp_common",)


# Fail fast if a first-party package resolves outside this checkout. These tests import
# the library as an external dependency, so nothing puts its source on `sys.path` and the
# editable-install pointer alone decides which revision runs. On a machine sharing one
# interpreter between checkouts that pointer is rewritten by whoever last ran
# `make test-cicd`, and the wrong tree produces a green run describing other code.
#
# The imports sit inside the function deliberately: module-level imports in an appended
# block are an E402 lint failure.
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
