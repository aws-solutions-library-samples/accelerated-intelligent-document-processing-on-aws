# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Provenance guard for the starter's tests while they sit inside the accelerator.

When the starter is copied out of the repository no ancestor holds
scripts/tests/first_party_provenance.py, and the guard does nothing.
"""

FIRST_PARTY_UNDER_TEST = (
    "idp_common",
    "idp_sdk",
)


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


# Refuse a real AWS request from these tests, the control every suite in the
# accelerator loads (#1398): the starter's tests are offline, and pytest.ini anchors
# them here, so no conftest above this one reaches them. One definition, walked up to
# rather than copied: scripts/tests/no_outbound_aws.py. Copied out of the repository,
# there is no such file and this binds nothing; `make check` then runs the tests with
# AWS credentials removed instead.
def _no_outbound_aws_fixture():
    import pathlib as _pathlib
    import sys as _sys

    for ancestor in _pathlib.Path(__file__).resolve().parents:
        helper = ancestor / "scripts" / "tests"
        if not (helper / "no_outbound_aws.py").is_file():
            continue
        _sys.path.insert(0, str(helper))
        try:
            from no_outbound_aws import fixture

            return fixture()
        finally:
            _sys.path.pop(0)
    return None


no_outbound_aws = _no_outbound_aws_fixture()


# Reuse the data botocore parsed for one AWS session in the next one, so that creating a
# client in a test costs less (#3073), and fail the run if a test changed that data. See
# scripts/tests/shared_botocore_cache.py. Copied out of the repository, there is no such
# file and this does nothing.
def _share_botocore_cache():
    import pathlib as _pathlib
    import sys as _sys

    for ancestor in _pathlib.Path(__file__).resolve().parents:
        helper = ancestor / "scripts" / "tests"
        if not (helper / "shared_botocore_cache.py").is_file():
            continue
        _sys.path.insert(0, str(helper))
        try:
            from shared_botocore_cache import fixture, install

            install()
            return fixture()
        finally:
            _sys.path.pop(0)
    return None


shared_botocore_data = _share_botocore_cache()
