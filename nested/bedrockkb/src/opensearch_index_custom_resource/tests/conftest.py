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


_powertools = types.ModuleType("aws_lambda_powertools")
_powertools.Logger = _Logger  # type: ignore[attr-defined]
_opensearch = types.ModuleType("opensearchpy")
_opensearch.NotFoundError = NotFoundError  # type: ignore[attr-defined]
_opensearch.OpenSearch = object  # type: ignore[attr-defined]
_opensearch.RequestsHttpConnection = object  # type: ignore[attr-defined]
_aws4auth = types.ModuleType("requests_aws4auth")
_aws4auth.AWS4Auth = object  # type: ignore[attr-defined]
sys.modules["aws_lambda_powertools"] = _powertools
sys.modules["opensearchpy"] = _opensearch
sys.modules["requests_aws4auth"] = _aws4auth
