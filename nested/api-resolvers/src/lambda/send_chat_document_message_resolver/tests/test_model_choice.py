# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A document chat turn runs only on a model the chat panel offers.

The panel offers the configuration schema's ``chat.model`` enum and the document's
configured chat model. Any other ``modelId`` is refused with a ``ValueError``,
which the dispatcher maps to a 400, before the processor is invoked.
"""

from __future__ import annotations

import os
import sys
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from idp_common.chat_models import REFUSAL

pytestmark = pytest.mark.unit


@pytest.fixture
def index():
    sys.modules.pop("index", None)
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if here not in sys.path:
        sys.path.insert(0, here)
    import index as module

    yield module
    sys.modules.pop("index", None)


def _event(model_id: str) -> dict:
    claims = {"sub": "caller-sub", "email": "caller@example.com"}
    return {
        "arguments": {
            "sessionId": "s-1",
            "prompt": "hi",
            "s3Uri": "invoices/a.pdf",
            "modelId": model_id,
            "method": "chat",
        },
        "identity": {
            "sub": "caller-sub",
            "username": claims["email"],
            "claims": claims,
        },
    }


def _run(index, model_id, *, profile="lending", configured_model=""):
    owners = MagicMock()
    owners.get_item.return_value = {}
    owners.query.return_value = {"Items": []}
    tracking = MagicMock()
    tracking.get_item.return_value = {
        "Item": {"PK": "doc#invoices/a.pdf", "ConfigVersion": profile}
    }
    dyn = MagicMock()
    dyn.Table.side_effect = lambda name: (
        tracking if name == os.environ["TRACKING_TABLE_NAME"] else owners
    )
    lam = MagicMock()
    with (
        patch.object(index, "_dynamodb", dyn),
        patch.object(index, "_lambda", lam),
        patch(
            "idp_common.config.get_config",
            return_value={"chat": {"model": configured_model}},
        ) as get_config,
    ):
        result: Any
        try:
            result = index.handler(_event(model_id), None)
        except ValueError as exc:
            result = exc
    return result, lam, get_config, tracking


def test_a_model_the_schema_does_not_offer_is_refused_before_the_processor(index):
    result, lam, _, _ = _run(index, "qwen.qwen3-vl-235b-a22b")
    assert isinstance(result, ValueError) and str(result) == REFUSAL
    lam.invoke.assert_not_called()


def test_a_suffix_the_schema_does_not_list_is_refused(index):
    # The enum lists whole ids, suffixes included; a tier suffix appended to an
    # offered id is a different id.
    result, lam, _, _ = _run(index, "us.amazon.nova-pro-v1:0:priority")
    assert isinstance(result, ValueError)
    lam.invoke.assert_not_called()


def test_an_offered_model_is_served_without_reading_the_profile(index):
    result, lam, get_config, tracking = _run(index, "us.amazon.nova-pro-v1:0")
    assert result["status"] == "QUEUED"
    lam.invoke.assert_called_once()
    get_config.assert_not_called()
    tracking.get_item.assert_not_called()


def test_the_documents_configured_model_is_served_when_not_in_the_enum(index):
    result, lam, get_config, _ = _run(
        index, "custom.model-v1", configured_model="custom.model-v1"
    )
    assert result["status"] == "QUEUED"
    assert get_config.call_args.kwargs["version"] == "lending"
    lam.invoke.assert_called_once()


def test_an_empty_model_id_uses_the_profile_and_is_always_served(index):
    result, lam, get_config, _ = _run(index, "")
    assert result["status"] == "QUEUED"
    get_config.assert_not_called()
    lam.invoke.assert_called_once()


def test_a_retired_model_is_refused_even_when_the_schema_lists_it(
    index, _offered_chat_models
):
    from idp_common.config.retired_models import RETIRED_MODELS

    retired = next(iter(RETIRED_MODELS))
    _offered_chat_models.return_value = [retired]
    result, lam, _, _ = _run(index, retired)
    assert isinstance(result, ValueError)
    lam.invoke.assert_not_called()


def test_lambdahook_is_refused_for_a_profile_on_a_bedrock_model(
    index, _offered_chat_models
):
    """The schema lists LambdaHook, but it names no Bedrock model: a profile whose
    chat model is a Bedrock model has no hook to send the turn to, so the request
    is a 400 here rather than a processor refusal a polling client cannot see."""
    _offered_chat_models.return_value = ["LambdaHook", "us.amazon.nova-pro-v1:0"]
    result, lam, _, _ = _run(
        index, "LambdaHook", configured_model="us.amazon.nova-pro-v1:0"
    )
    assert isinstance(result, ValueError) and str(result) == REFUSAL
    lam.invoke.assert_not_called()


def test_lambdahook_is_served_for_a_profile_set_to_it(index, _offered_chat_models):
    _offered_chat_models.return_value = ["LambdaHook", "us.amazon.nova-pro-v1:0"]
    result, lam, _, _ = _run(index, "LambdaHook", configured_model="LambdaHook")
    assert result["status"] == "QUEUED"
    lam.invoke.assert_called_once()
