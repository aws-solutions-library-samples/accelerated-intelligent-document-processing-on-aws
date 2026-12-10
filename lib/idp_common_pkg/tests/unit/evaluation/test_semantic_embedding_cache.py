# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A SEMANTIC field embeds each distinct value once per evaluation, metered.

Stickler's ``SemanticComparator`` embeds both values on every ``compare`` call
and keeps nothing. Inside a structured list, Hungarian matching calls each item
field's comparator for every cell of the N_gt x N_pred matrix and again for the
matched pairs, so a SEMANTIC field made 2 x (N^2 + 2N) Bedrock embedding calls
where only 2N distinct values exist, through Stickler's own boto3 client: not
metered, not on the cross-account role, made one after another inside the
evaluation Lambda's timeout.

The Bedrock stub here is a real botocore ``bedrock-runtime`` client whose HTTP
send is answered by a ``before-send`` handler, so every request goes through the
real ``InvokeModel`` operation model (parameter validation, the streaming body,
the response headers the token count is read from) and is counted where it
would leave the process. Stickler's path builds its client with
``boto3.client``; IDP's path uses ``BedrockClient._client``. Both are given the
same stub, so the two paths can be compared request for request.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import logging
import math
import sys
import threading
import traceback
import urllib.parse
from contextlib import ExitStack
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import patch

import boto3
import botocore.session
import pytest
from botocore.awsrequest import AWSResponse
from botocore.config import Config
from moto import mock_aws

import idp_common.s3 as s3_module
from idp_common.bedrock.client import BedrockClient
from idp_common.bedrock.model_utils import metering_model_id
from idp_common.evaluation.service import EvaluationService, _format_evaluation_method
from idp_common.evaluation.stickler_backend import comparators
from idp_common.evaluation.stickler_backend.comparators import (
    IDPSemanticComparator,
    cache_evaluation_embeddings,
    register_idp_comparators,
)
from idp_common.evaluation.stickler_backend.mapper import SticklerConfigMapper
from idp_common.evaluation.stickler_backend.model_factory import get_stickler_model

pytestmark = pytest.mark.unit

# Where the comparator gets its BedrockClient; tests hand it a stubbed one.
_CLIENT_FACTORY = (
    "idp_common.evaluation.stickler_backend.comparators._get_embedding_client"
)

_BUCKET = "semantic-embedding-bucket"


class _RawBody(io.BytesIO):
    """The urllib3 response body interface botocore reads: ``read`` and ``stream``."""

    def stream(self, *_args: Any, **_kwargs: Any) -> Any:
        yield self.read()


class _EmbeddingStub:
    """A real ``bedrock-runtime`` client whose sends are answered in-process.

    ``mode`` selects the answer: an embedding derived from the request's text,
    or the error response Bedrock returns for a model the caller cannot use
    (403 ``AccessDeniedException``) or for throttling (429).
    """

    def __init__(self, mode: str = "ok") -> None:
        self.mode = mode
        self.texts: List[str] = []
        self.urls: List[str] = []

    def client(self, *_args: Any, **_kwargs: Any) -> Any:
        client = botocore.session.get_session().create_client(
            "bedrock-runtime",
            region_name="us-east-1",
            aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
            aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            # One HTTP attempt per call, so ``texts`` counts requests the
            # comparator made rather than botocore's own retries.
            config=Config(retries={"total_max_attempts": 1}),
        )
        client.meta.events.register(
            "before-send.bedrock-runtime.InvokeModel", self._send
        )
        return client

    def _send(self, request: Any, **_kwargs: Any) -> AWSResponse:
        body = json.loads(request.body)
        text = body.get("inputText", body.get("text", (body.get("texts") or [""])[0]))
        self.texts.append(text)
        self.urls.append(urllib.parse.unquote(request.url))
        if self.mode == "denied":
            return self._error(403, "AccessDeniedException", "no model access")
        if self.mode == "throttled" or (
            self.mode == "throttle-once" and len(self.texts) == 1
        ):
            return self._error(429, "ThrottlingException", "slow down")
        if self.mode == "empty":
            answer: Dict[str, Any] = {"embedding": []}
        elif self.mode == "zeros":
            answer = {"embedding": [0.0] * 16}
        elif self.mode == "cohere-v3":
            # Cohere Embed v3's response shape when called without
            # ``embedding_types``: a list of vectors under ``embeddings``.
            answer = {
                "id": "stub",
                "response_type": "embeddings_floats",
                "embeddings": [_vector(text)],
                "texts": [text],
            }
        else:
            answer = {"embedding": _vector(text)}
        payload = json.dumps(answer).encode()
        return AWSResponse(
            request.url,
            200,
            {
                "content-length": str(len(payload)),
                "x-amzn-bedrock-input-token-count": str(len(text.split())),
            },
            _RawBody(payload),
        )

    @staticmethod
    def _error(status: int, code: str, message: str) -> AWSResponse:
        payload = json.dumps({"message": message}).encode()
        return AWSResponse(
            "https://bedrock-runtime.us-east-1.amazonaws.com",
            status,
            {"x-amzn-ErrorType": code, "content-length": str(len(payload))},
            _RawBody(payload),
        )


def _vector(text: str) -> List[float]:
    """A deterministic bag-of-words vector, so similar texts score as similar."""
    vector = [0.0] * 16
    for word in text.lower().split():
        h = int(hashlib.sha256(word.encode()).hexdigest(), 16)
        vector[h % 16] += 1.0
        vector[(h >> 8) % 16] += 0.5
    return vector


def _schema() -> Dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "Statement",
        "x-aws-idp-document-type": "Statement",
        "type": "object",
        "properties": {
            "Transactions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "Description": {
                            "type": "string",
                            "x-aws-idp-evaluation-method": "SEMANTIC",
                        },
                        "Amount": {
                            "type": "number",
                            "x-aws-idp-evaluation-method": "NUMERIC_EXACT",
                        },
                    },
                },
            }
        },
    }


_MERCHANTS = [
    "ATM Withdrawal",
    "Grocery Store Purchase",
    "Payroll Deposit",
    "Coffee Shop",
    "Online Transfer to Savings",
    "Electric Utility Bill",
    "Gas Station",
    "Interest Payment",
]


def _rows(n: int, prefix: str = "") -> Tuple[List[Dict], List[Dict]]:
    expected = [
        {"Description": f"{prefix}{_MERCHANTS[i % 8]} {i}", "Amount": float(i)}
        for i in range(n)
    ]
    # Every predicted description differs from its expected one, so no pair is
    # decided by equality before an embedding is needed.
    actual = [
        {"Description": f"{prefix}{_MERCHANTS[i % 8].upper()} txn {i}", "Amount": i}
        for i in reversed(range(n))
    ]
    return expected, actual


def _distinct(texts: List[str]) -> int:
    return len({" ".join(t.split()) for t in texts})


def _model(comparator: Optional[str] = None, model_id: Optional[str] = None) -> Any:
    """The Stickler model the mapper builds, optionally naming another comparator
    or embedding model."""
    register_idp_comparators()
    schema = copy.deepcopy(_schema())
    if model_id is not None:
        schema["properties"]["Transactions"]["items"]["properties"]["Description"][
            "x-aws-idp-evaluation-method-config"
        ] = {"model_id": model_id}
    cfg = SticklerConfigMapper.build_stickler_model_config(
        schema, llm_config={"model": "m"}
    )
    description = cfg["schema"]["properties"]["Transactions"]["items"]["properties"][
        "Description"
    ]
    if comparator is not None:
        description["x-aws-stickler-comparator"] = comparator
    return get_stickler_model(
        "Statement", {"statement": cfg}, {}, set(), lambda *a, **k: None
    )


def _idp_client(stub: _EmbeddingStub, max_retries: int = 0) -> BedrockClient:
    client = BedrockClient(
        region="us-east-1", metrics_enabled=False, max_retries=max_retries
    )
    client._client = stub.client()
    return client


def _compare(
    model: Any, expected: Any, actual: Any, stub: _EmbeddingStub, *, scoped: bool
) -> Dict[str, Any]:
    """One full Stickler comparison with both embedding paths on ``stub``."""
    client = _idp_client(stub)
    with ExitStack() as stack:
        stack.enter_context(patch("boto3.client", side_effect=stub.client))
        stack.enter_context(patch(_CLIENT_FACTORY, return_value=client))
        if scoped:
            stack.enter_context(cache_evaluation_embeddings())
        return model.model_validate({"Transactions": expected}).compare_with(
            model.model_validate({"Transactions": actual})
        )


def test_the_mapper_routes_semantic_to_the_idp_comparator() -> None:
    cfg = SticklerConfigMapper.build_stickler_model_config(
        copy.deepcopy(_schema()), llm_config={"model": "m"}
    )
    items = cfg["schema"]["properties"]["Transactions"]["items"]["properties"]
    assert items["Description"]["x-aws-stickler-comparator"] == "IDPSemanticComparator"


@pytest.mark.parametrize("n_rows", [4, 9])
def test_a_list_embeds_each_distinct_value_once(n_rows: int) -> None:
    expected, actual = _rows(n_rows)
    stub = _EmbeddingStub()
    _compare(_model(), expected, actual, stub, scoped=True)
    assert len(stub.texts) == 2 * n_rows
    assert _distinct(stub.texts) == 2 * n_rows


@pytest.mark.parametrize("n_rows", [3, 6])
def test_scores_are_those_of_sticklers_own_comparator(n_rows: int) -> None:
    """Same requests, same vectors, same result — and far fewer calls.

    The reference is Stickler's ``SemanticComparator`` on the same model with the
    same stub; its call count is the quadratic one this change removes.
    """
    expected, actual = _rows(n_rows)
    theirs = _EmbeddingStub()
    reference = _compare(
        _model("SemanticComparator"), expected, actual, theirs, scoped=True
    )
    ours = _EmbeddingStub()
    result = _compare(_model(), expected, actual, ours, scoped=True)

    assert json.dumps(result, sort_keys=True, default=str) == json.dumps(
        reference, sort_keys=True, default=str
    )
    assert 0.0 < result["overall_score"] < 1.0
    assert set(ours.texts) == set(theirs.texts)
    assert len(theirs.texts) == 2 * (n_rows * n_rows + 2 * n_rows)
    assert len(ours.texts) == 2 * n_rows


def test_without_a_scope_every_compare_embeds_both_values() -> None:
    """The cache is the evaluation's; a bare comparison keeps Stickler's cost."""
    expected, actual = _rows(4)
    stub = _EmbeddingStub()
    _compare(_model(), expected, actual, stub, scoped=False)
    assert len(stub.texts) == 2 * (4 * 4 + 2 * 4)


def test_a_model_the_stack_cannot_call_is_asked_once_per_value() -> None:
    """A deterministic failure is remembered; the field falls back to equality."""
    expected, actual = _rows(5)
    stub = _EmbeddingStub("denied")
    result = _compare(_model(), expected, actual, stub, scoped=True)
    # The comparator embeds the expected value first; when that raises, the
    # predicted one is never asked for — on Stickler's own comparator too.
    assert stub.texts == [row["Description"] for row in expected]
    # Stickler's fallback is string equality, and no description is equal.
    assert result["field_scores"]["Transactions"] < 1.0


def test_a_transient_failure_is_asked_again() -> None:
    """A throttle is not remembered for the value: the next compare retries it."""
    expected, actual = _rows(3)
    stub = _EmbeddingStub("throttle-once")
    _compare(_model(), expected, actual, stub, scoped=True)
    assert stub.texts[0] == stub.texts[1] == expected[0]["Description"]
    assert len(stub.texts) == 2 * 3 + 1


def _factory_client(stub: _EmbeddingStub) -> BedrockClient:
    """The comparator's own client, as the factory builds it, on ``stub``."""
    with patch.object(comparators, "_embedding_client", None):
        client = comparators._get_embedding_client()
    client.metrics_enabled = False
    client._client = stub.client()
    return client


def test_the_comparator_client_keeps_the_assume_role_session() -> None:
    """Its Bedrock client comes from get_bedrock_session, like the shared one."""
    with patch.object(comparators, "_embedding_client", None):
        client = comparators._get_embedding_client()
    assert client.max_retries == comparators.EMBEDDING_MAX_RETRIES
    sentinel = object()
    with patch("idp_common.bedrock.client.get_bedrock_session") as session:
        session.return_value.client.return_value = sentinel
        assert client.client is sentinel
    assert session.return_value.client.call_args.args[0] == "bedrock-runtime"


@pytest.mark.parametrize("n_rows", [3, 8])
def test_sustained_throttling_costs_a_bounded_sleep_per_document(n_rows: int) -> None:
    """Sleeps are recorded, not slept. The bound does not grow with the list."""
    expected, actual = _rows(n_rows)
    stub = _EmbeddingStub("throttled")
    client = _factory_client(stub)
    sleeps: List[float] = []
    with (
        patch("boto3.client", side_effect=stub.client),
        patch(_CLIENT_FACTORY, return_value=client),
        patch("idp_common.bedrock.client.time.sleep", side_effect=sleeps.append),
        cache_evaluation_embeddings(),
    ):
        _model().model_validate({"Transactions": expected}).compare_with(
            _model().model_validate({"Transactions": actual})
        )
    cap = comparators.EMBEDDING_TRANSIENT_FAILURES_PER_EVALUATION
    retries = comparators.EMBEDDING_MAX_RETRIES
    assert len(stub.texts) == cap * (retries + 1)
    assert len(sleeps) == cap * retries
    # A fixed budget rather than one derived from the constants, so raising the
    # retries or the cap fails here: a few seconds per document, against the
    # shared client's 254-261 s ladder per request.
    assert sum(sleeps) <= 30.0
    # Each sleep is the capped backoff plus at most a second of jitter.
    assert max(sleeps) <= comparators.EMBEDDING_MAX_BACKOFF_SECONDS + 1.0
    assert sum(sleeps) <= cap * retries * (
        comparators.EMBEDDING_MAX_BACKOFF_SECONDS + 1
    )


def _semantic_log_sizes(caplog: Any, comparisons: int) -> List[int]:
    stub = _EmbeddingStub("denied")
    comparator = IDPSemanticComparator()
    client = _idp_client(stub)
    caplog.clear()
    with (
        caplog.at_level(logging.ERROR, logger="stickler.comparators.semantic"),
        patch(_CLIENT_FACTORY, return_value=client),
        cache_evaluation_embeddings(),
    ):
        for i in range(comparisons):
            comparator.compare("Coffee Shop", f"Gas Station {i}")
    assert len(stub.texts) == 1
    formatter = logging.Formatter()
    return [
        len(formatter.format(r))
        for r in caplog.records
        if r.name == "stickler.comparators.semantic"
    ]


def test_a_remembered_failure_does_not_grow_its_traceback(caplog: Any) -> None:
    """Each raise is a fresh exception, so what Stickler logs per compare is flat.

    Re-raising one stored exception object prepends frames to its traceback on
    every raise, and Stickler logs that traceback each time.
    """
    sizes = _semantic_log_sizes(caplog, 60)
    assert len(sizes) == 60
    # The first record carries the original Bedrock error; every later one is the
    # same fresh EmbeddingUnavailable raise.
    assert len(set(sizes[1:])) == 1
    assert sizes[-1] <= sizes[0]


def test_a_remembered_failure_is_a_fresh_exception_on_every_thread() -> None:
    import contextvars

    stub = _EmbeddingStub("denied")
    client = _idp_client(stub)
    seen: List[BaseException] = []

    def ask() -> None:
        for _ in range(20):
            try:
                comparators.embed_for_evaluation(
                    "Coffee Shop", "amazon.titan-embed-text-v2:0"
                )
            except Exception as e:  # noqa: BLE001 - recorded for the assertions
                seen.append(e)

    with patch(_CLIENT_FACTORY, return_value=client), cache_evaluation_embeddings():
        ctx = contextvars.copy_context()
        threads = [
            threading.Thread(target=ctx.copy().run, args=(ask,)) for _ in range(4)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert len(stub.texts) <= 4  # concurrent first misses only
    remembered = [e for e in seen if isinstance(e, comparators.EmbeddingUnavailable)]
    assert len(remembered) >= 4 * 20 - 4
    assert len({id(e) for e in remembered}) == len(remembered)
    assert max(len(traceback.extract_tb(e.__traceback__)) for e in remembered) <= 3


def _all_finite(value: Any) -> bool:
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(_all_finite(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return all(_all_finite(v) for v in value)
    return True


def _compare_with_deadline(model: Any, expected: Any, actual: Any, stub: Any) -> Any:
    """``_compare``, failing rather than hanging if matching does not terminate."""
    result: Dict[str, Any] = {}
    worker = threading.Thread(
        target=lambda: result.update(
            r=_compare(model, expected, actual, stub, scoped=True)
        ),
        daemon=True,
    )
    worker.start()
    worker.join(60)
    assert not worker.is_alive(), "list matching did not terminate"
    return result["r"]


@pytest.mark.parametrize("mode", ["empty", "zeros"])
def test_an_unusable_vector_falls_back_to_equality_and_never_scores_nan(
    mode: str,
) -> None:
    """No vector or an all-zero one: equality, not nan."""
    expected, actual = _rows(4)
    actual[0]["Description"] = expected[0]["Description"]
    schema_model = _model()
    result = _compare_with_deadline(
        schema_model, expected, actual, _EmbeddingStub(mode)
    )
    reference = _compare_with_deadline(
        _model(comparator="ExactComparator"),
        expected,
        actual,
        _EmbeddingStub(mode),
    )
    assert _all_finite(result)
    assert result["field_scores"] == reference["field_scores"]
    assert result["overall_score"] == reference["overall_score"]


def test_a_cohere_v3_field_scores_by_similarity() -> None:
    """Cohere v3 answers under ``embeddings``; its vectors are scored, not dropped.

    The stub returns the same vector for a text whichever shape it answers in, so
    a Cohere v3 field must score exactly as the Titan-shaped answer does, and not
    as the string-equality fallback an unreadable response falls back to.
    """
    expected, actual = _rows(4)
    actual[0]["Description"] = expected[0]["Description"]
    cohere = _compare_with_deadline(
        _model(model_id="cohere.embed-english-v3"),
        expected,
        actual,
        _EmbeddingStub("cohere-v3"),
    )
    titan = _compare_with_deadline(_model(), expected, actual, _EmbeddingStub())
    fallback = _compare_with_deadline(
        _model(model_id="cohere.embed-english-v3", comparator="ExactComparator"),
        expected,
        actual,
        _EmbeddingStub("cohere-v3"),
    )
    assert _all_finite(cohere)
    assert cohere["field_scores"] == titan["field_scores"]
    assert cohere["overall_score"] == titan["overall_score"]
    assert cohere["field_scores"] != fallback["field_scores"]


def test_the_model_is_part_of_the_cache_key() -> None:
    stub = _EmbeddingStub()
    client = _idp_client(stub)
    v1 = IDPSemanticComparator(model_id="amazon.titan-embed-text-v1")
    v2 = IDPSemanticComparator(model_id="amazon.titan-embed-text-v2:0")
    with patch(_CLIENT_FACTORY, return_value=client), cache_evaluation_embeddings():
        v1.embedding_function("Coffee Shop")
        v2.embedding_function("Coffee Shop")
        v1.embedding_function("Coffee Shop")
        v2.embedding_function("Coffee Shop")
    assert [url.split("/model/")[1] for url in stub.urls] == [
        "amazon.titan-embed-text-v1/invoke",
        "amazon.titan-embed-text-v2:0/invoke",
    ]


def test_an_explicit_default_threshold_counts_as_set() -> None:
    """``threshold: 0.7`` equals Stickler's default but is still the author's."""
    from stickler.structured_object_evaluator.models.comparator_registry import (
        create_comparator,
    )

    register_idp_comparators()
    assert create_comparator(
        "IDPSemanticComparator", {"threshold": 0.7}
    ).threshold_was_set
    assert not create_comparator("IDPSemanticComparator", {}).threshold_was_set


def test_whitespace_variants_are_one_request() -> None:
    stub = _EmbeddingStub()
    comparator = IDPSemanticComparator()
    with ExitStack() as stack:
        client = _idp_client(stub)
        stack.enter_context(patch(_CLIENT_FACTORY, return_value=client))
        stack.enter_context(cache_evaluation_embeddings())
        first = comparator.compare("Coffee  Shop", "Coffee Shop ")
        second = comparator.compare(" Coffee Shop", "Gas Station")
    assert first == pytest.approx(1.0)
    assert 0.0 <= second < 1.0
    assert stub.texts == ["Coffee Shop", "Gas Station"]


def test_empty_values_make_no_request() -> None:
    stub = _EmbeddingStub()
    comparator = IDPSemanticComparator()
    client = _idp_client(stub)
    with (
        patch(_CLIENT_FACTORY, return_value=client),
        cache_evaluation_embeddings(),
    ):
        assert comparator.embedding_function("") == []
        assert comparator.embedding_function(None) == []
        assert comparator.embedding_function(42) == []
    assert stub.texts == []


def test_the_registry_builds_it_from_field_config() -> None:
    from stickler.comparators.semantic import SemanticComparator
    from stickler.structured_object_evaluator.models.comparator_registry import (
        create_comparator,
    )

    register_idp_comparators()
    default = create_comparator("IDPSemanticComparator", {})
    assert default.model_id == SemanticComparator().model_id
    assert default.threshold == SemanticComparator().threshold
    configured = create_comparator(
        "IDPSemanticComparator",
        {"model_id": "amazon.titan-embed-text-v1", "threshold": 0.9},
    )
    assert configured.model_id == "amazon.titan-embed-text-v1"
    assert configured.threshold == 0.9

    stub = _EmbeddingStub()
    client = _idp_client(stub)
    with (
        patch(_CLIENT_FACTORY, return_value=client),
        cache_evaluation_embeddings(),
    ):
        configured.compare("Coffee Shop", "Gas Station")
    assert [url.split("/model/")[1] for url in stub.urls] == [
        "amazon.titan-embed-text-v1/invoke"
    ] * 2


def test_the_report_names_the_method_semantic() -> None:
    assert (
        _format_evaluation_method("IDPSemanticComparator", None, None, 0.7, 0.8)
        == _format_evaluation_method("SemanticComparator", None, None, 0.7, 0.8)
        == "Semantic (threshold: 0.70)"
    )


# ---------------------------------------------------------------------------
# Through EvaluationService.evaluate_document: the scope it opens, and metering.
# ---------------------------------------------------------------------------


def _put(s3: Any, key: str, rows: Any) -> str:
    inference = rows if isinstance(rows, dict) else {"Transactions": rows}
    s3.put_object(
        Bucket=_BUCKET,
        Key=key,
        Body=json.dumps({"inference_result": inference}),
    )
    return f"s3://{_BUCKET}/{key}"


def _document(s3: Any, sections: List[Any], side: str) -> Any:
    from idp_common.models import Document, Section

    return Document(
        id=f"{side}-doc",
        input_key="statement.pdf",
        output_bucket=_BUCKET,
        sections=[
            Section(
                section_id=str(i + 1),
                classification="Statement",
                page_ids=[str(i + 1)],
                extraction_result_uri=_put(s3, f"{side}/{i}.json", rows),
            )
            for i, rows in enumerate(sections)
        ],
        metering={},
    )


def _evaluate_document(
    sections: List[Tuple[Any, Any]],
    stub: _EmbeddingStub,
    schema: Optional[Dict[str, Any]] = None,
) -> Any:
    client = _idp_client(stub)
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=_BUCKET)
        with (
            patch.object(s3_module, "_s3_client", s3),
            patch(_CLIENT_FACTORY, return_value=client),
        ):
            expected = _document(s3, [e for e, _ in sections], "expected")
            actual = _document(s3, [a for _, a in sections], "actual")
            service = EvaluationService(
                region="us-east-1",
                config={"classes": [schema or _schema()]},
                max_workers=2,
            )
            return service.evaluate_document(actual, expected, store_results=False)


def test_evaluate_document_embeds_once_per_value_and_meters_it() -> None:
    """Two sections on the service's thread pool share one cache, and every
    request reaches the document's metering under ``Evaluation``."""
    first, second = _rows(6, "A "), _rows(5, "B ")
    stub = _EmbeddingStub()
    result = _evaluate_document([first, second], stub)

    assert not result.errors
    assert len(stub.texts) == _distinct(stub.texts) == 2 * (6 + 5)
    key = f"Evaluation/bedrock/{metering_model_id(IDPSemanticComparator().model_id)}"
    tokens = sum(len(t.split()) for t in stub.texts)
    assert result.metering == {
        key: {
            "requests": len(stub.texts),
            "inputTokens": tokens,
            "totalTokens": tokens,
        }
    }


def test_each_document_gets_its_own_cache() -> None:
    """The scope closes with the document, so a second one asks again."""
    rows = _rows(3)
    stub = _EmbeddingStub()
    _evaluate_document([rows], stub)
    _evaluate_document([rows], stub)
    assert len(stub.texts) == 2 * (2 * 3)


def test_results_report_the_comparator_under_sticklers_name() -> None:
    """``comparator_type`` stays ``SemanticComparator``, so a Test Studio diff
    across this change does not flag every SEMANTIC field."""
    schema = _schema()
    schema["properties"] = {
        "Memo": {"type": "string", "x-aws-idp-evaluation-method": "SEMANTIC"}
    }
    stub = _EmbeddingStub()
    result = _evaluate_document(
        [({"Memo": "Rent for March"}, {"Memo": "March rent payment"})], stub, schema
    )
    assert not result.errors
    (attribute,) = result.evaluation_result.section_results[0].attributes
    assert attribute.comparator_type == "SemanticComparator"
    assert attribute.evaluation_method.startswith("Semantic")
    assert len(stub.texts) == 2


@pytest.mark.parametrize("vector", [[], None, [0.0, 0.0], [1.0, float("nan")]])
def test_an_unscorable_vector_is_refused(vector: Any) -> None:
    """Each guard is pinned on its own; the list tests exercise them together."""
    with pytest.raises(ValueError):
        comparators._scorable(vector, "amazon.titan-embed-text-v2:0")


def test_a_non_finite_similarity_is_refused() -> None:
    similarity = IDPSemanticComparator().similarity_function
    assert similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    with pytest.raises(ValueError):
        similarity([0.0, 0.0], [1.0, 0.0])


@pytest.mark.parametrize("mode", ["ok", "throttled", "denied"])
def test_the_comparator_client_publishes_no_metrics_and_still_meters(
    mode: str,
) -> None:
    """No CloudWatch metric, so the outage alarm that pauses processing cannot be
    tripped by evaluation; the document's token metering is recorded regardless."""
    from idp_common.evaluation.stickler_backend.comparators import (
        collect_evaluation_metering,
    )

    stub = _EmbeddingStub(mode)
    with patch.object(comparators, "_embedding_client", None):
        client = comparators._get_embedding_client()
    client._client = stub.client()
    published: List[Any] = []
    with (
        patch(
            "idp_common.metrics.put_metric",
            side_effect=lambda *a, **k: published.append(a),
        ),
        patch(_CLIENT_FACTORY, return_value=client),
        patch("idp_common.bedrock.client.time.sleep"),
        collect_evaluation_metering() as collector,
        cache_evaluation_embeddings(),
    ):
        IDPSemanticComparator().compare("Coffee Shop", "Gas Station")
    assert stub.texts  # requests were made, so metrics had a chance to publish
    assert published == []
    if mode == "ok":
        key = (
            f"Evaluation/bedrock/{metering_model_id(IDPSemanticComparator().model_id)}"
        )
        assert collector.snapshot() == {
            key: {"requests": 2, "inputTokens": 4, "totalTokens": 4}
        }


def test_a_list_is_scored_by_similarity_where_scipy_is_absent() -> None:
    """The evaluation Lambdas install no scipy, and a SEMANTIC field still scores.

    stickler-eval 1.0.2 computed cosine similarity with scipy, so without it every
    SEMANTIC comparison raised inside Stickler's ``_compare`` and fell back to
    string equality after the embeddings had been requested. 1.1.0 computes it with
    numpy, so the result is the one a process with scipy gets, from the same
    one request per distinct value.
    """
    expected, actual = _rows(4)
    with_scipy = _EmbeddingStub()
    reference = _compare(_model(), expected, actual, with_scipy, scoped=True)
    without = _EmbeddingStub()
    with patch.dict(sys.modules, {"scipy": None, "scipy.spatial": None}):
        result = _compare(_model(), expected, actual, without, scoped=True)

    # Every predicted description differs from its expected one, so string
    # equality would score each of them 0 and the list well below this.
    assert result["overall_score"] > 0.9
    assert json.dumps(result, sort_keys=True, default=str) == json.dumps(
        reference, sort_keys=True, default=str
    )
    assert len(without.texts) == len(with_scipy.texts) == 2 * 4
