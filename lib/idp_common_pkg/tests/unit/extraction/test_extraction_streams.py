# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Simple-mode extraction asks for a streamed Bedrock call.

A whole-document extraction can take longer to generate than the Bedrock client's
read timeout, which bounds a non-streaming ``converse`` response end to end, so
such a document timed out on every attempt. ``stream=True`` makes the timeout bound
only the gap between stream events; what streaming does is tested in
``tests/unit/bedrock/test_converse_stream.py``.
"""

from __future__ import annotations

import json

import pytest

from idp_common.extraction import structured_output as so_mod
from tests.unit.extraction.test_structured_output_service import (
    _config,
    _reply,
    _run,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _clear_rejections():
    """The structured-output retry below records a rejected schema; cleared so no
    other test in the worker inherits it, as the neighbouring file does."""
    so_mod._REJECTED_SCHEMAS.clear()
    yield
    so_mod._REJECTED_SCHEMAS.clear()


def test_every_simple_mode_extraction_call_is_streamed():
    reply = _reply(json.dumps({"invoice_number": "1", "total_amount": 2}))

    _, calls = _run(_config(enabled=False), [reply])

    assert calls, "extraction made no model call"
    assert all(call.get("stream") is True for call in calls)


def test_the_structured_output_call_and_its_retry_are_streamed_too():
    """The retry after a rejected schema reuses the same arguments."""
    from botocore.exceptions import ClientError

    rejected = ClientError(
        {"Error": {"Code": "ValidationException", "Message": "Invalid JSON schema"}},
        "Converse",
    )
    reply = _reply(json.dumps({"invoice_number": "1", "total_amount": 2}))

    _, calls = _run(_config(enabled=True), [rejected, reply])

    assert len(calls) == 2
    assert all(call.get("stream") is True for call in calls)
