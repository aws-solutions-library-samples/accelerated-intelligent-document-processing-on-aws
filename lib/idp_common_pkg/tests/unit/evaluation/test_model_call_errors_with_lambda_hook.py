# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""In a profile that uses a LambdaHook, a failed evaluation model call is an error.

Issue #2603, criterion 5. Where every model call must go through a hook, direct
Bedrock calls may be denied by policy. The LLM judge used to turn such a denial
into a score of 0.0 and the SEMANTIC comparator into a comparison by string
equality, so a coverage gap read as a low accuracy. With any hookable setting on
``LambdaHook`` (``lambda_hook_coverage.profile_uses_lambda_hook``) both now raise
``ModelCallFailed``, which ``EvaluationService`` records as a failed section
evaluation. With no hookable setting on ``LambdaHook`` both keep the old
behaviour, and the tests below pin that half too.

Everything runs through the real service, Stickler and comparators, with S3
answered from memory and the model call (or the ``bedrock-runtime`` send)
replaced.
"""

import json
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import botocore.session
import pytest
from botocore.awsrequest import AWSResponse
from botocore.config import Config
from botocore.exceptions import ClientError

from idp_common.bedrock.client import BedrockClient
from idp_common.config.lambda_hook_coverage import profile_uses_lambda_hook
from idp_common.evaluation.service import EvaluationService
from idp_common.evaluation.stickler_backend.comparators import (
    IDPSemanticComparator,
    LLMComparator,
    ModelCallFailed,
    cache_evaluation_embeddings,
    surface_model_call_errors,
)
from idp_common.models import Document, Section

pytestmark = pytest.mark.unit

ARN = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-gateway"

#: A profile that sends extraction to a hook. Any hookable setting would do.
HOOKED = {
    "extraction": {"model": "LambdaHook", "model_lambda_hook_arn": ARN},
}

_EMBEDDING_CLIENT = (
    "idp_common.evaluation.stickler_backend.comparators._get_embedding_client"
)


def _denied() -> ClientError:
    return ClientError(
        {
            "Error": {"Code": "AccessDeniedException", "Message": "denied by policy"},
            "ResponseMetadata": {"HTTPStatusCode": 403},
        },
        "Converse",
    )


def _class(method: str) -> Dict[str, Any]:
    return {
        "$id": "Invoice",
        "type": "object",
        "x-aws-idp-document-type": "Invoice",
        "properties": {
            "Agency": {
                "type": "string",
                "description": "The agency placing the order",
                "x-aws-idp-evaluation-method": method,
            }
        },
    }


def _judged_by_the_hook() -> Dict[str, Any]:
    """A class whose one LLM-judged property names the hook as its judge."""
    schema = _class("LLM")
    schema["properties"]["Agency"]["x-aws-idp-evaluation-method-config"] = {
        "model": "LambdaHook"
    }
    return schema


def _document(side: str) -> Document:
    return Document(
        id="d",
        input_key="d.pdf",
        output_bucket="b",
        sections=[
            Section(
                section_id="1",
                classification="Invoice",
                page_ids=["1"],
                extraction_result_uri=f"s3://b/{side}.json",
            )
        ],
    )


_VALUES = {
    "s3://b/actual.json": {"inference_result": {"Agency": "Other Agency"}},
    "s3://b/expected.json": {"inference_result": {"Agency": "AnyCompany Media"}},
}


def _evaluate(method: str, profile: Optional[Dict[str, Any]]) -> Document:
    config = {"classes": [_class(method)], **(profile or {})}
    service = EvaluationService(region="us-east-1", config=config, max_workers=1)
    with patch("idp_common.s3.get_json_content", side_effect=_VALUES.__getitem__):
        return service.evaluate_document(
            _document("actual"), _document("expected"), store_results=False
        )


def _section(result: Document):
    assert result.evaluation_result is not None, result.errors
    (section,) = result.evaluation_result.section_results
    return section


# ---------------------------------------------------------------------------
# The switch
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "profile,expected",
    [
        ({}, False),
        ({"extraction": {"model": "us.amazon.nova-2-lite-v1:0"}}, False),
        (HOOKED, True),
        ({"evaluation": {"llm_method": {"model": "LambdaHook"}}}, True),
        ({"discovery": {"rules": {"model": "LambdaHook"}}}, True),
        (
            {
                "classes": [
                    {**_class("EXACT"), "x-aws-idp-extraction-model": "LambdaHook"}
                ]
            },
            True,
        ),
        ({"classes": [_class("EXACT")]}, False),
        ({"classes": [_judged_by_the_hook()]}, True),
    ],
)
def test_the_profile_uses_a_hook_when_any_hookable_setting_is_lambdahook(
    profile, expected
):
    from idp_common.config.models import IDPConfig

    assert profile_uses_lambda_hook(profile) is expected
    assert profile_uses_lambda_hook(IDPConfig(**profile)) is expected


def test_no_config_is_not_a_hook_profile():
    assert profile_uses_lambda_hook(None) is False


# ---------------------------------------------------------------------------
# The LLM judge
# ---------------------------------------------------------------------------


class TestLLMJudge:
    def test_with_a_hook_a_denied_judge_call_fails_the_section(self):
        with patch("idp_common.bedrock.invoke_model", side_effect=_denied()) as call:
            result = _evaluate("LLM", HOOKED)
        assert call.called
        section = _section(result)
        assert section.metrics["evaluation_failed"] is True
        assert section.metrics["failure_type"] == "model_call_failed"
        (attribute,) = section.attributes
        assert attribute.name == "__EVALUATION_FAILURE__"
        assert "AccessDeniedException" in attribute.reason

    def test_without_a_hook_a_denied_judge_call_still_scores_zero(self):
        with patch("idp_common.bedrock.invoke_model", side_effect=_denied()) as call:
            result = _evaluate("LLM", None)
        assert call.called
        section = _section(result)
        assert not section.metrics.get("evaluation_failed")
        assert [a.score for a in section.attributes] == [0.0]

    def test_with_a_hook_a_judge_error_that_is_not_a_denial_still_scores_zero(self):
        """Only a denied call is converted: a request Bedrock rejects as invalid,
        or a hook that fails, keeps the old score of 0.0."""
        invalid = ClientError(
            {
                "Error": {"Code": "ValidationException", "Message": "bad request"},
                "ResponseMetadata": {"HTTPStatusCode": 400},
            },
            "Converse",
        )
        for fault in (invalid, RuntimeError("LambdaHook function error: boom")):
            with patch("idp_common.bedrock.invoke_model", side_effect=fault):
                result = _evaluate("LLM", HOOKED)
            section = _section(result)
            assert not section.metrics.get("evaluation_failed"), fault
            assert [a.score for a in section.attributes] == [0.0]

    def test_a_denied_hook_invoke_is_named_as_such(self):
        """The judge on the hook, with lambda:InvokeFunction denied, is reported
        as a hook that could not be invoked, not as a direct model call."""
        denied_invoke = ClientError(
            {
                "Error": {"Code": "AccessDeniedException", "Message": "no invoke"},
                "ResponseMetadata": {"HTTPStatusCode": 403},
            },
            "Invoke",
        )
        comparator = LLMComparator(
            model="LambdaHook", model_lambda_hook_arn=ARN, attribute_name="Agency"
        )
        with (
            patch("idp_common.bedrock.invoke_model", side_effect=denied_invoke),
            surface_model_call_errors(True),
            pytest.raises(ModelCallFailed, match="could not invoke the LambdaHook"),
        ):
            comparator.compare("A", "B")

    def test_the_comparator_raises_only_inside_the_switch(self):
        comparator = LLMComparator(model="test-model", attribute_name="Agency")
        with patch("idp_common.bedrock.invoke_model", side_effect=_denied()):
            assert comparator.compare("A", "B") == 0.0
            with surface_model_call_errors(True), pytest.raises(ModelCallFailed):
                comparator.compare("A", "B")
            with surface_model_call_errors(False):
                assert comparator.compare("A", "B") == 0.0

    def test_with_a_hook_an_unparseable_reply_still_scores_zero(self):
        """The model answered: a reply that is not a verdict is not a call failure."""
        reply = {
            "output": {"message": {"content": [{"text": "not json"}]}},
            "metering": {},
        }
        comparator = LLMComparator(model="test-model", attribute_name="Agency")
        with (
            patch("idp_common.bedrock.invoke_model", return_value=reply),
            surface_model_call_errors(True),
        ):
            assert comparator.compare("A", "B") == 0.0


# ---------------------------------------------------------------------------
# SEMANTIC
# ---------------------------------------------------------------------------


class _Runtime:
    """A real ``bedrock-runtime`` client whose sends are answered in-process."""

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.texts: List[str] = []

    def client(self) -> Any:
        client = botocore.session.get_session().create_client(
            "bedrock-runtime",
            region_name="us-east-1",
            aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
            aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            config=Config(retries={"total_max_attempts": 1}),
        )
        client.meta.events.register(
            "before-send.bedrock-runtime.InvokeModel", self._send
        )
        return client

    def _send(self, request: Any, **_kwargs: Any) -> AWSResponse:
        self.texts.append(json.loads(request.body).get("inputText", ""))
        if self.mode == "denied":
            return self._answer(
                403, {"message": "denied"}, {"x-amzn-ErrorType": "AccessDenied"}
            )
        if self.mode == "throttled":
            return self._answer(
                429, {"message": "slow"}, {"x-amzn-ErrorType": "ThrottlingException"}
            )
        if self.mode == "zeros":
            return self._answer(200, {"embedding": [0.0] * 8})
        return self._answer(200, {"embedding": [1.0] * 8})

    @staticmethod
    def _answer(status: int, body: Any, headers: Optional[dict] = None) -> Any:
        import io

        class _Raw(io.BytesIO):
            def stream(self, *_a: Any, **_k: Any) -> Any:
                yield self.read()

        payload = json.dumps(body).encode()
        return AWSResponse(
            "https://bedrock-runtime.us-east-1.amazonaws.com",
            status,
            {"content-length": str(len(payload)), **(headers or {})},
            _Raw(payload),
        )


def _embedding_client(runtime: _Runtime) -> BedrockClient:
    client = BedrockClient(region="us-east-1", metrics_enabled=False, max_retries=0)
    client._client = runtime.client()
    return client


class TestSemantic:
    def test_with_a_hook_a_denied_embedding_fails_the_section(self):
        runtime = _Runtime("denied")
        with patch(_EMBEDDING_CLIENT, return_value=_embedding_client(runtime)):
            result = _evaluate("SEMANTIC", HOOKED)
        assert runtime.texts, "the embedding was never requested"
        section = _section(result)
        assert section.metrics["evaluation_failed"] is True
        assert section.metrics["failure_type"] == "model_call_failed"

    def test_without_a_hook_a_denied_embedding_still_falls_back_to_equality(self):
        runtime = _Runtime("denied")
        with patch(_EMBEDDING_CLIENT, return_value=_embedding_client(runtime)):
            result = _evaluate("SEMANTIC", None)
        assert runtime.texts
        section = _section(result)
        assert not section.metrics.get("evaluation_failed")
        # String equality on two different values.
        assert [a.score for a in section.attributes] == [0.0]

    def test_a_remembered_failure_raises_again_inside_the_switch(self):
        runtime = _Runtime("denied")
        comparator = IDPSemanticComparator()
        with (
            patch(_EMBEDDING_CLIENT, return_value=_embedding_client(runtime)),
            cache_evaluation_embeddings(),
            surface_model_call_errors(True),
        ):
            for _ in range(2):
                with pytest.raises(ModelCallFailed):
                    comparator.compare("Alpha", "Beta")
        assert runtime.texts == ["Alpha"], "a remembered failure was asked again"

    @pytest.mark.parametrize("mode", ["zeros", "throttled", "denied"])
    def test_the_switch_makes_no_extra_embedding_request(self, mode):
        """Inside the switch a comparison asks for no more embeddings than
        without it, whether the request succeeds, is throttled or is denied."""
        counts = []
        for enabled in (False, True):
            runtime = _Runtime(mode)
            comparator = IDPSemanticComparator()
            with (
                patch(_EMBEDDING_CLIENT, return_value=_embedding_client(runtime)),
                patch("idp_common.bedrock.client.time.sleep"),
                cache_evaluation_embeddings(),
                surface_model_call_errors(enabled),
            ):
                try:
                    comparator.compare("Alpha", "Beta")
                except ModelCallFailed:
                    assert enabled and mode == "denied"
            counts.append(len(runtime.texts))
        assert counts[1] == counts[0], counts

    @pytest.mark.parametrize("mode", ["zeros", "throttled"])
    def test_inside_the_switch_an_answer_or_a_throttle_keeps_the_fallback(self, mode):
        """An unusable vector is an answer, and a throttle is not a denial: both
        keep Stickler's string-equality fallback, as without a hook."""
        runtime = _Runtime(mode)
        comparator = IDPSemanticComparator()
        with (
            patch(_EMBEDDING_CLIENT, return_value=_embedding_client(runtime)),
            patch("idp_common.bedrock.client.time.sleep"),
            cache_evaluation_embeddings(),
            surface_model_call_errors(True),
        ):
            assert comparator.compare("Alpha", "Alpha") == 1.0
            assert comparator.compare("Alpha", "Beta") == 0.0


def test_the_report_says_how_to_fix_a_model_call_failure():
    from idp_common.evaluation.models import (
        AttributeEvaluationResult,
        DocumentEvaluationResult,
        SectionEvaluationResult,
    )

    report = DocumentEvaluationResult(
        document_id="d",
        section_results=[
            SectionEvaluationResult(
                section_id="1",
                document_class="Invoice",
                attributes=[
                    AttributeEvaluationResult(
                        name="__EVALUATION_FAILURE__",
                        expected=None,
                        actual=None,
                        matched=False,
                        score=0.0,
                        reason="A model call failed",
                        evaluation_method="N/A",
                    )
                ],
                metrics={
                    "evaluation_failed": True,
                    "failure_type": "model_call_failed",
                },
            )
        ],
        overall_metrics={},
    ).to_markdown()
    assert "**How to fix:**" in report
    assert "LambdaHook" in report
