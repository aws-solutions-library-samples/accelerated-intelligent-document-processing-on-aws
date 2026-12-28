# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""``evaluation.semantic_method``: the SEMANTIC fields' embedding model and hook (#2609).

The mapper lays the setting under every SEMANTIC field's method config, a field's
own value winning, and an unset setting changes nothing. On the hook route each
distinct value is one ``embed`` request, metered under the hook's name and cached
per hook.
"""

from __future__ import annotations

import copy
import io
import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from idp_common.evaluation.stickler_backend import comparators
from idp_common.evaluation.stickler_backend.mapper import SticklerConfigMapper

pytestmark = pytest.mark.unit

HOOK = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-semantic"

_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "Invoice",
    "x-aws-idp-document-type": "Invoice",
    "type": "object",
    "properties": {
        "Vendor": {"type": "string", "x-aws-idp-evaluation-method": "SEMANTIC"},
        "Own": {
            "type": "string",
            "x-aws-idp-evaluation-method": "SEMANTIC",
            "x-aws-idp-evaluation-method-config": {
                "model_id": "amazon.titan-embed-text-v2:0"
            },
        },
        "Tags": {
            "type": "array",
            "items": {"type": "string", "x-aws-idp-evaluation-method": "SEMANTIC"},
        },
        "Total": {"type": "string", "x-aws-idp-evaluation-method": "EXACT"},
    },
}


def _field_configs(semantic_config: Any) -> dict:
    built = SticklerConfigMapper.build_stickler_model_config(
        copy.deepcopy(_SCHEMA), semantic_config=semantic_config
    )
    props = built["schema"]["properties"]
    return {
        name: props[name].get("x-aws-stickler-comparator-config")
        for name in ("Vendor", "Own", "Tags", "Total")
    }


def test_the_setting_is_laid_under_every_semantic_field_and_a_field_wins():
    configs = _field_configs({"model_id": "LambdaHook", "model_lambda_hook_arn": HOOK})
    assert configs["Vendor"] == {
        "model_id": "LambdaHook",
        "model_lambda_hook_arn": HOOK,
    }
    # A scalar array's items method is hoisted to the array with its config.
    assert configs["Tags"] == {"model_id": "LambdaHook", "model_lambda_hook_arn": HOOK}
    # The field's own model wins; the hook ARN is laid too but is read only when
    # the model is LambdaHook.
    assert configs["Own"]["model_id"] == "amazon.titan-embed-text-v2:0"
    assert configs["Total"] is None


@pytest.mark.parametrize(
    "semantic_config",
    [None, {}, {"model_id": "", "model_lambda_hook_arn": None}],
)
def test_an_unset_setting_changes_no_field(semantic_config):
    assert _field_configs(semantic_config) == _field_configs(None)
    assert _field_configs(None)["Vendor"] is None


def test_the_whole_config_path_reads_evaluation_semantic_method():
    configs = SticklerConfigMapper.build_all_stickler_configs(
        {
            "classes": [copy.deepcopy(_SCHEMA)],
            "evaluation": {
                "semantic_method": {
                    "model_id": "LambdaHook",
                    "model_lambda_hook_arn": HOOK,
                }
            },
        }
    )
    vendor = configs["invoice"]["schema"]["properties"]["Vendor"]
    assert vendor["x-aws-stickler-comparator-config"]["model_lambda_hook_arn"] == HOOK


class _Hook:
    def __init__(self) -> None:
        self.payloads: list[dict] = []

    def invoke(self, FunctionName: str, Payload: bytes, **_kw: Any) -> dict:
        payload = json.loads(Payload)
        self.payloads.append(payload)
        reply = {
            "protocolVersion": 2,
            "embeddings": [[1.0, 0.0] for _ in payload["inputs"]],
            "usage": {"inputTokens": 3},
        }
        return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(reply).encode())}


@pytest.fixture
def hook(monkeypatch):
    client = comparators._get_embedding_client()
    fake = _Hook()
    runtime = MagicMock(name="bedrock-runtime")
    monkeypatch.setattr(client, "_lambda_client", fake)
    monkeypatch.setattr(client, "_client", runtime)
    yield fake
    assert not runtime.mock_calls, "a SEMANTIC hook comparison called Bedrock"


def test_a_hooked_comparison_embeds_each_value_once_and_meters_the_hook(hook):
    comparator = comparators.IDPSemanticComparator(
        model_id="LambdaHook", model_lambda_hook_arn=HOOK
    )
    with (
        comparators.collect_evaluation_metering() as collector,
        comparators.cache_evaluation_embeddings(),
    ):
        assert comparator.compare("Acme", "ACME Corp") == 1.0
        assert comparator.compare("Acme", "ACME Corp") == 1.0
    assert [p["inputs"] for p in hook.payloads] == [
        [{"text": "Acme"}],
        [{"text": "ACME Corp"}],
    ]
    assert {p["context"] for p in hook.payloads} == {"Evaluation"}
    assert collector.snapshot() == {
        "Evaluation/lambda_hook/GENAIIDP-semantic": {
            "requests": 2,
            "inputTokens": 6,
            "totalTokens": 6,
        }
    }


def test_two_hooks_do_not_share_cached_vectors(hook):
    other = HOOK.replace("GENAIIDP-semantic", "GENAIIDP-other")
    with comparators.cache_evaluation_embeddings():
        comparators.embed_for_evaluation("Acme", "LambdaHook", HOOK)
        comparators.embed_for_evaluation("Acme", "LambdaHook", other)
        comparators.embed_for_evaluation("Acme", "LambdaHook", HOOK)
    assert len(hook.payloads) == 2


class _V1Hook(_Hook):
    """A hook written for protocol version 1: answers an embed request as Converse."""

    def invoke(self, FunctionName: str, Payload: bytes, **_kw: Any) -> dict:
        self.payloads.append(json.loads(Payload))
        reply = {
            "output": {"message": {"role": "assistant", "content": [{"text": "{}"}]}},
            "usage": {},
        }
        return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(reply).encode())}


@pytest.mark.parametrize(
    "arn, hook_cls, match",
    [
        (HOOK, _V1Hook, "reply was refused"),
        (None, _Hook, "is not configured"),
    ],
)
def test_a_refused_reply_or_missing_hook_fails_the_evaluation(
    arn, hook_cls, match, monkeypatch
):
    """In a profile that uses a hook, a SEMANTIC comparison whose hook broke the
    protocol, or has no ARN, raises ModelCallFailed instead of being scored as
    string equality, which would read as a valid evaluation."""
    client = comparators._get_embedding_client()
    fake = hook_cls()
    monkeypatch.setattr(client, "_lambda_client", fake)
    monkeypatch.setattr(client, "_client", MagicMock(name="bedrock-runtime"))
    comparator = comparators.IDPSemanticComparator(
        model_id="LambdaHook", model_lambda_hook_arn=arn
    )
    with (
        comparators.surface_model_call_errors(True),
        comparators.cache_evaluation_embeddings(),
    ):
        with pytest.raises(comparators.ModelCallFailed, match=match):
            comparator.compare("Acme", "Acme")
        # Asked again, the remembered failure raises again rather than scoring.
        with pytest.raises(comparators.ModelCallFailed):
            comparator.compare("Acme", "Acme")
    assert len(fake.payloads) == (1 if arn else 0), "not retried, not re-asked"


def test_outside_the_switch_a_refused_reply_keeps_the_fallback(monkeypatch):
    client = comparators._get_embedding_client()
    monkeypatch.setattr(client, "_lambda_client", _V1Hook())
    monkeypatch.setattr(client, "_client", MagicMock(name="bedrock-runtime"))
    comparator = comparators.IDPSemanticComparator(
        model_id="LambdaHook", model_lambda_hook_arn=HOOK
    )
    assert comparator.compare("Acme", "Acme") == 1.0
    assert comparator.compare("Acme", "Other") == 0.0


class _ListHook(_Hook):
    """A hook answering with a bare vector list instead of an object."""

    def invoke(self, FunctionName: str, Payload: bytes, **_kw: Any) -> dict:
        self.payloads.append(json.loads(Payload))
        return {"StatusCode": 200, "Payload": io.BytesIO(b"[[0.1, 0.2]]")}


def test_a_non_object_reply_fails_the_evaluation(monkeypatch):
    client = comparators._get_embedding_client()
    fake = _ListHook()
    monkeypatch.setattr(client, "_lambda_client", fake)
    monkeypatch.setattr(client, "_client", MagicMock(name="bedrock-runtime"))
    comparator = comparators.IDPSemanticComparator(
        model_id="LambdaHook", model_lambda_hook_arn=HOOK
    )
    with (
        comparators.surface_model_call_errors(True),
        comparators.cache_evaluation_embeddings(),
    ):
        with pytest.raises(comparators.ModelCallFailed, match="reply was refused"):
            comparator.compare("Acme", "Acme")
    assert len(fake.payloads) == 1
