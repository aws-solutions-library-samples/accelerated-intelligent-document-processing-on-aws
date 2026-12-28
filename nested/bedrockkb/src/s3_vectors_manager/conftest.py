# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Test config for the S3 Vectors custom-resource Lambda, at directory scope.

``test_handler.py`` sits beside ``handler.py`` rather than under ``tests/``, and it
imports the handler directly. ``handler.py`` answers CloudFormation through
``idp_common.cfn.custom_resource``, whose ``send`` would PUT to a real URL, and it
builds boto3 clients, so the suite needs ``send`` replaced, a region and placeholder
credentials.

``tests/conftest.py`` does the same three things for the suites under ``tests/``. It
stays where it is: it is what makes ``pytest tests`` work from a directory other than
this one, and the ``setdefault`` calls and the same-named fixture make the overlap a
no-op.
"""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("AWS_SESSION_TOKEN", "testing")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

_HANDLER_DIR = os.path.dirname(os.path.abspath(__file__))
if _HANDLER_DIR not in sys.path:
    sys.path.insert(0, _HANDLER_DIR)


@pytest.fixture(autouse=True)
def _no_response_put(monkeypatch):
    """Replace the contract's ``send`` in every test, so nothing PUTs to the event's
    ``ResponseURL``; a suite that reads the response patches it again
    (``tests/legacy_send.py``)."""
    from idp_common.cfn import custom_resource

    monkeypatch.setattr(custom_resource, "send", lambda *_args, **_kwargs: None)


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
