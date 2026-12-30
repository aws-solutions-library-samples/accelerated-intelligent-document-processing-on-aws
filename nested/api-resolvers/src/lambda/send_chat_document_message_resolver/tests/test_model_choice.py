# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A document chat turn runs only on a model the chat panel offers.

The panel offers the configuration schema's ``chat.model`` enum and the document's
configured chat model. Any other ``modelId`` is refused with a ``ValueError``,
which the dispatcher maps to a 400, before the processor is invoked.
"""

from __future__ import annotations

import json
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


def _event(model_id: str, groups=("Author",), locale=None) -> dict:
    claims = {
        "sub": "caller-sub",
        "email": "caller@example.com",
        "cognito:groups": list(groups or ()),
    }
    return {
        "arguments": {
            "sessionId": "s-1",
            "prompt": "hi",
            "s3Uri": "invoices/a.pdf",
            "modelId": model_id,
            "method": "chat",
            **({} if locale is None else {"locale": locale}),
        },
        "identity": {
            "sub": "caller-sub",
            "username": claims["email"],
            "claims": claims,
        },
    }


def _run(
    index,
    model_id,
    *,
    profile="lending",
    configured_model="",
    groups=("Author",),
    row=None,
    locale=None,
):
    owners = MagicMock()
    owners.get_item.return_value = {}
    owners.query.return_value = {"Items": []}
    tracking = MagicMock()
    item = {"PK": "doc#invoices/a.pdf", "ConfigVersion": profile}
    if row is not None:
        item = row

    # Key-aware: the document's row for its key, nothing for any other (such as
    # the testrun# record a key's first folder could name). And projection-aware,
    # as DynamoDB is: only the attributes the read names come back.
    def get_item(Key, ProjectionExpression=None, ExpressionAttributeNames=None, **_kw):
        if not item or Key["PK"] != item["PK"]:
            return {}
        if ProjectionExpression is None:
            return {"Item": dict(item)}
        names = ExpressionAttributeNames or {}
        wanted = {
            names.get(part.strip(), part.strip())
            for part in ProjectionExpression.split(",")
        }
        return {"Item": {k: v for k, v in item.items() if k in wanted}}

    tracking.get_item.side_effect = get_item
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
            event = _event(model_id, groups, locale)
            if groups is None:
                # An invocation a transport verified no caller for.
                event["identity"] = None
            result = index.handler(event, None)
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


_RUN_ROW = {
    "PK": "doc#invoices/a.pdf",
    "ConfigVersion": "lending",
    "SubmissionSource": "test-studio",
}


@pytest.mark.parametrize("groups", [("Viewer",), ("Reviewer",)])
def test_a_withheld_documents_model_is_answered_as_a_missing_ones(index, groups):
    """For a role without Test Studio, a Test Studio run's document has no
    configured model: the request gets the answer a key that tracks nothing gets,
    so the refusal does not say that the document exists."""
    hidden, lam, get_config, _ = _run(
        index,
        "custom.model-v1",
        configured_model="custom.model-v1",
        groups=groups,
        row=_RUN_ROW,
    )
    missing, _, _, _ = _run(
        index,
        "custom.model-v1",
        configured_model="custom.model-v1",
        groups=groups,
        row={},
    )
    assert isinstance(hidden, ValueError) and str(hidden) == REFUSAL
    assert str(hidden) == str(missing)
    get_config.assert_not_called()
    lam.invoke.assert_not_called()


@pytest.mark.parametrize("groups", [("Author",), ("Admin",)])
def test_a_test_run_documents_model_is_served_to_a_role_with_test_studio(index, groups):
    result, lam, _, _ = _run(
        index,
        "custom.model-v1",
        configured_model="custom.model-v1",
        groups=groups,
        row=_RUN_ROW,
    )
    assert result["status"] == "QUEUED"
    lam.invoke.assert_called_once()


def test_the_processor_is_sent_the_callers_groups(index):
    # The processor withholds a run's document by the caller's groups, so they
    # travel with the turn.
    import json

    _, lam, _, _ = _run(index, "", groups=("Viewer",))
    payload = json.loads(lam.invoke.call_args.kwargs["Payload"].decode("utf-8"))
    assert payload["identity"]["claims"]["cognito:groups"] == ["Viewer"]


def test_an_identity_less_invocation_is_served_the_run_documents_model(index):
    # The processor serves an explicit null identity without the Test Studio
    # rule, so the check before it does too.
    result, lam, _, _ = _run(
        index,
        "custom.model-v1",
        configured_model="custom.model-v1",
        groups=None,
        row=_RUN_ROW,
    )
    assert result["status"] == "QUEUED"
    lam.invoke.assert_called_once()


@pytest.mark.parametrize(
    ("locale", "expected"),
    [("fr-CA", "fr-CA"), ("ko", "ko"), ("en", ""), ("fr-ca", ""), (None, ""), (3, "")],
)
def test_only_a_translated_ui_language_is_passed_to_the_processor(
    index, locale, expected
):
    _, lam, _, _ = _run(index, "", locale=locale)
    payload = json.loads(lam.invoke.call_args.kwargs["Payload"])
    assert payload["locale"] == expected
