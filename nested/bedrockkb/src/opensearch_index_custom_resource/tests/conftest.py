# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Test config for the OpenSearch Serverless index custom resource.

The handler's third-party modules (``opensearch-py``, ``requests-aws4auth`` and
Powertools) are not test dependencies, and every call into them is replaced in the
suite, so each is a stand-in here; the handler directory goes on ``sys.path`` so its
sibling modules import as the function does.
"""

from __future__ import annotations

import os
import sys
import types

os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

_HANDLER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _HANDLER_DIR not in sys.path:
    sys.path.insert(0, _HANDLER_DIR)


class _Logger:
    def __init__(self, *args, **kwargs):
        pass

    def info(self, *args, **kwargs):
        pass

    def inject_lambda_context(self, **_kwargs):
        return lambda function: function


class NotFoundError(Exception):
    pass


class AuthorizationException(Exception):
    """opensearch-py's 403: the data access policy does not admit the caller."""


class ConnectionError(Exception):  # noqa: A001 - the name opensearch-py uses
    """opensearch-py's transport failure: the endpoint did not answer."""


_powertools = types.ModuleType("aws_lambda_powertools")
_powertools.Logger = _Logger  # type: ignore[attr-defined]
_opensearch = types.ModuleType("opensearchpy")
_opensearch.NotFoundError = NotFoundError  # type: ignore[attr-defined]
_opensearch.AuthorizationException = AuthorizationException  # type: ignore[attr-defined]
_opensearch.ConnectionError = ConnectionError  # type: ignore[attr-defined]
_opensearch.OpenSearch = object  # type: ignore[attr-defined]
_opensearch.RequestsHttpConnection = object  # type: ignore[attr-defined]
_aws4auth = types.ModuleType("requests_aws4auth")
_aws4auth.AWS4Auth = object  # type: ignore[attr-defined]
sys.modules["aws_lambda_powertools"] = _powertools
sys.modules["opensearchpy"] = _opensearch
sys.modules["requests_aws4auth"] = _aws4auth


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
