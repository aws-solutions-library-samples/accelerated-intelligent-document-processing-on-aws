# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Test config for the S3 Vectors custom-resource Lambda.

Sets fake AWS credentials and puts the handler directory on ``sys.path`` so
``import handler`` works from this ``tests/`` package. The autouse
``_no_response_put`` fixture replaces the contract's ``send`` in every test, so no
test can PUT to the event's ``ResponseURL``.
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

_HANDLER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _HANDLER_DIR not in sys.path:
    sys.path.insert(0, _HANDLER_DIR)


@pytest.fixture(autouse=True)
def _no_response_put(monkeypatch):
    """Replace the contract's ``send`` in every test, so nothing PUTs to the event's
    ``ResponseURL``; a suite that reads the response patches it again
    (``tests/legacy_send.py``)."""
    from idp_common.cfn import custom_resource

    monkeypatch.setattr(custom_resource, "send", lambda *_args, **_kwargs: None)
