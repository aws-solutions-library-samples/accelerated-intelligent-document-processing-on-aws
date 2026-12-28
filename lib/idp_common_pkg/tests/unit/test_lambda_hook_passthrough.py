# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The LambdaHook reaches evaluation, rule validation, Z3, discovery and bootstrap.

Issues #2604, #2606 and #2607 give these model settings a ``model_lambda_hook_arn``
(an option, for bootstrap). ``BedrockClient.invoke_model`` already routes a
``LambdaHook`` model to that ARN, so what each call site owes is to pass it; a
call site that drops it raises ``model_lambda_hook_arn is required`` at run time,
or, for a non-hook model, the call goes to Bedrock. Every test here drives the
real call site and reads the ARN off the call the client receives.

The second half is the hook payload: a Converse ``document`` block (discovery sends
the sample PDF that way) must reach the hook as an S3 reference, since the payload
is JSON and inline bytes arrive as the text of a ``b'...'`` literal.
"""

import asyncio
import json
from unittest.mock import MagicMock, patch

import pytest

from idp_common.bedrock.client import LAMBDA_HOOK_MODEL_ID, BedrockClient
from idp_common.config.models import (
    AutoSplitModelConfig,
    DiscoveryModelConfig,
    EvaluationLLMMethodConfig,
    FactExtractionConfig,
    IDPConfig,
    MultiDocumentDiscoveryConfig,
    RuleDiscoveryConfig,
    RuleValidationOrchestratorConfig,
    Z3RuleTranslatorConfig,
    Z3ValueExtractionConfig,
)

pytestmark = pytest.mark.unit

ARN = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-gateway"


def _converse(text="{}"):
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
        "metering": {},
    }


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

HOOKABLE_CLASSES = [
    EvaluationLLMMethodConfig,
    FactExtractionConfig,
    RuleValidationOrchestratorConfig,
    Z3RuleTranslatorConfig,
    Z3ValueExtractionConfig,
    DiscoveryModelConfig,
    AutoSplitModelConfig,
    MultiDocumentDiscoveryConfig,
    RuleDiscoveryConfig,
]


@pytest.mark.parametrize("cls", HOOKABLE_CLASSES, ids=lambda c: c.__name__)
def test_each_setting_has_an_optional_hook_arn(cls):
    assert cls().model_lambda_hook_arn is None
    assert cls(model_lambda_hook_arn=ARN).model_lambda_hook_arn == ARN


# ---------------------------------------------------------------------------
# #2604 — evaluation, rule validation, Z3
# ---------------------------------------------------------------------------


class TestEvaluationJudge:
    def _judge(self, llm_config):
        from idp_common.evaluation.stickler_backend.comparators import compare_llm

        calls = []

        def invoker(**kwargs):
            calls.append(kwargs)
            return _converse('{"match": true, "score": 1.0, "reason": "ok"}')

        compare_llm(
            "A",
            "B",
            llm_config=llm_config,
            bedrock_invoker=invoker,
        )
        assert len(calls) == 1
        return calls[0]

    def test_the_hook_arn_reaches_the_client(self):
        call = self._judge(
            {"model": LAMBDA_HOOK_MODEL_ID, "model_lambda_hook_arn": ARN}
        )
        assert call["model_id"] == LAMBDA_HOOK_MODEL_ID
        assert call["model_lambda_hook_arn"] == ARN

    def test_without_a_hook_the_request_is_unchanged(self):
        call = self._judge({"model": "us.amazon.nova-2-lite-v1:0"})
        assert "model_lambda_hook_arn" not in call

    def test_the_comparator_built_from_llm_method_carries_it(self):
        # SticklerConfigMapper hands evaluation.llm_method to the comparator as
        # keyword arguments, so the comparator must keep the key.
        from idp_common.evaluation.stickler_backend.comparators import (
            LLMComparator,
            create_llm_comparator_from_config,
        )

        config = {"model": LAMBDA_HOOK_MODEL_ID, "model_lambda_hook_arn": ARN}
        assert LLMComparator(**config).llm_config["model_lambda_hook_arn"] == ARN
        built = create_llm_comparator_from_config(config)
        assert built.llm_config["model_lambda_hook_arn"] == ARN
        assert "model_lambda_hook_arn" not in LLMComparator().llm_config


def _rule_config():
    return IDPConfig(
        rule_validation={
            "fact_extraction": {
                "model": LAMBDA_HOOK_MODEL_ID,
                "model_lambda_hook_arn": ARN,
                "task_prompt": "{rule} {DOCUMENT_TEXT}",
                "system_prompt": "s",
            },
            "rule_validation_orchestrator": {
                "model": LAMBDA_HOOK_MODEL_ID,
                "model_lambda_hook_arn": ARN + "-summary",
                "task_prompt": "{rule} {extracted_evidence} {policy_class}",
                "system_prompt": "s",
            },
        }
    )


class TestRuleValidation:
    def test_fact_extraction_sends_the_fact_extraction_hook(self):
        from idp_common.rule_validation import service as service_mod

        config = _rule_config()
        svc = service_mod.RuleValidationService(config=config)
        with patch.object(
            service_mod.bedrock, "invoke_model", return_value=_converse()
        ) as invoke:
            asyncio.run(svc._process_rule_question("r", "history", "pt", config))
        assert invoke.call_args.args[0] == LAMBDA_HOOK_MODEL_ID
        assert invoke.call_args.kwargs["model_lambda_hook_arn"] == ARN

    def test_summarization_sends_the_orchestrator_hook(self):
        from idp_common.rule_validation import orchestrator as orch_mod

        config = _rule_config()
        orch = orch_mod.RuleValidationOrchestratorService(config=config)
        responses = {"pt": [{"rule": "r", "rule_id": "pt.r"}]}
        with patch.object(
            orch_mod.bedrock, "invoke_model", return_value=_converse()
        ) as invoke:
            asyncio.run(orch._summarize_responses(responses, config))
        assert invoke.call_count == 1
        assert invoke.call_args.kwargs["model_lambda_hook_arn"] == ARN + "-summary"

    def test_z3_value_extraction_sends_the_fact_extraction_hook(self):
        from idp_common.rule_validation import orchestrator as orch_mod

        orch = orch_mod.RuleValidationOrchestratorService(config=_rule_config())
        with patch.object(
            orch_mod.bedrock,
            "invoke_model",
            return_value=_converse('<response>{"values": {"a": 1}}</response>'),
        ) as invoke:
            asyncio.run(
                orch._extract_z3_values_from_facts(
                    {"parameters": [{"name": "a", "type": "Int"}]},
                    [{"fact": "a is 1"}],
                    "a must be 1",
                )
            )
        assert invoke.call_args.kwargs["model_lambda_hook_arn"] == ARN

    def test_without_a_hook_the_client_gets_none(self):
        from idp_common.rule_validation import service as service_mod

        config = IDPConfig(
            rule_validation={
                "fact_extraction": {"task_prompt": "{rule}", "system_prompt": "s"}
            }
        )
        svc = service_mod.RuleValidationService(config=config)
        with patch.object(
            service_mod.bedrock, "invoke_model", return_value=_converse()
        ) as invoke:
            asyncio.run(svc._process_rule_question("r", "history", "pt", config))
        assert invoke.call_args.kwargs["model_lambda_hook_arn"] is None


class TestZ3RuleTranslator:
    @staticmethod
    def _translator(model_id, hook=None):
        from idp_common.rule_validation.z3.config_loader import (
            TranslatorConfig,
            ValueExtractionConfig,
        )
        from idp_common.rule_validation.z3.rule_translator import RuleTranslator

        common = {
            "temperature": 0.0,
            "max_tokens": 512,
            "system_prompt": "SYS",
            "model_lambda_hook_arn": hook,
        }
        with patch("idp_common.rule_validation.z3.rule_translator.boto3.client"):
            return RuleTranslator(
                translator_config=TranslatorConfig(
                    model_id=model_id,
                    task_prompt_template="{rule} {data_example}",
                    **common,
                ),
                extraction_config=ValueExtractionConfig(
                    model_id=model_id,
                    task_prompt_template=(
                        "{rule_description} {natural_language_rule} "
                        "{parameters_json} {data_type} {data}"
                    ),
                    **common,
                ),
            )

    @pytest.mark.parametrize(
        "use_extraction_config,context",
        [(False, "Z3RuleTranslation"), (True, "Z3ValueExtraction")],
    )
    def test_a_hook_model_goes_through_the_shared_client(
        self, use_extraction_config, context
    ):
        translator = self._translator(LAMBDA_HOOK_MODEL_ID, ARN)
        shared = MagicMock()
        shared.invoke_model.return_value = _converse("OUT")
        shared.extract_text_from_response.return_value = "OUT"
        translator._shared_bedrock_client = shared

        out = translator._invoke_bedrock(
            "PROMPT", use_extraction_config=use_extraction_config
        )

        assert out == "OUT"
        translator.bedrock_client.invoke_model.assert_not_called()
        kwargs = shared.invoke_model.call_args.kwargs
        assert kwargs["model_id"] == LAMBDA_HOOK_MODEL_ID
        assert kwargs["model_lambda_hook_arn"] == ARN
        assert kwargs["content"] == [{"text": "PROMPT"}]
        assert kwargs["context"] == context

    def test_the_shared_client_is_built_once_for_the_translators_region(self):
        translator = self._translator(LAMBDA_HOOK_MODEL_ID, ARN)
        translator.region = "eu-central-1"
        with patch("idp_common.bedrock.client.BedrockClient") as client_cls:
            first = translator._bedrock_client_for_hook()
            second = translator._bedrock_client_for_hook()

        assert first is second is client_cls.return_value
        client_cls.assert_called_once_with(region="eu-central-1")

    def test_a_failed_hook_call_is_a_translation_error(self):
        from idp_common.rule_validation.z3.exceptions import TranslationError

        translator = self._translator(LAMBDA_HOOK_MODEL_ID, ARN)
        translator._shared_bedrock_client = MagicMock()
        translator._shared_bedrock_client.invoke_model.side_effect = RuntimeError(
            "hook down"
        )

        with pytest.raises(TranslationError, match="LambdaHook invocation failed"):
            translator._invoke_bedrock("PROMPT", rule_id="r1")
        translator.bedrock_client.invoke_model.assert_not_called()

    def test_a_hook_reply_with_no_text_is_refused(self):
        from idp_common.rule_validation.z3.exceptions import TranslationError

        translator = self._translator(LAMBDA_HOOK_MODEL_ID, ARN)
        shared = MagicMock()
        shared.invoke_model.return_value = _converse("")
        shared.extract_text_from_response.return_value = ""
        translator._shared_bedrock_client = shared

        with pytest.raises(TranslationError, match="contained no text"):
            translator._invoke_bedrock("PROMPT", rule_id="r1")

    def test_a_bedrock_model_keeps_its_invoke_model_request(self):
        translator = self._translator("us.anthropic.claude-sonnet-4-6")
        translator._shared_bedrock_client = MagicMock()
        body = MagicMock()
        body.read.return_value = json.dumps(
            {"content": [{"text": "OUT"}], "usage": {}}
        ).encode()
        translator.bedrock_client.invoke_model.return_value = {"body": body}

        assert translator._invoke_bedrock("PROMPT") == "OUT"
        translator._shared_bedrock_client.invoke_model.assert_not_called()

    def test_the_idp_config_sections_carry_the_hook_to_the_engine(self):
        from idp_common.rule_validation.z3_engine import (
            _build_extraction_config,
            _build_translator_config,
        )

        tr = _build_translator_config(
            Z3RuleTranslatorConfig(
                model=LAMBDA_HOOK_MODEL_ID,
                model_lambda_hook_arn=ARN,
                system_prompt="s",
                task_prompt="{rule} {data_example}",
            )
        )
        ex = _build_extraction_config(
            Z3ValueExtractionConfig(
                model=LAMBDA_HOOK_MODEL_ID,
                model_lambda_hook_arn=ARN,
                system_prompt="s",
                task_prompt=(
                    "{rule_description} {natural_language_rule} "
                    "{parameters_json} {data_type} {data}"
                ),
            )
        )
        assert tr.model_lambda_hook_arn == ARN
        assert ex.model_lambda_hook_arn == ARN


# ---------------------------------------------------------------------------
# #2606 — discovery
# ---------------------------------------------------------------------------

_DISCOVERY_HOOKS = {
    "without_ground_truth": {
        "model_id": LAMBDA_HOOK_MODEL_ID,
        "model_lambda_hook_arn": ARN + "-1",
    },
    "with_ground_truth": {
        "model_id": LAMBDA_HOOK_MODEL_ID,
        "model_lambda_hook_arn": ARN + "-2",
    },
    "auto_split": {
        "model_id": LAMBDA_HOOK_MODEL_ID,
        "model_lambda_hook_arn": ARN + "-3",
    },
    "rules": {"model": LAMBDA_HOOK_MODEL_ID, "model_lambda_hook_arn": ARN + "-4"},
}


@pytest.fixture
def classes_discovery():
    from idp_common.discovery.classes_discovery import ClassesDiscovery

    with (
        patch("boto3.resource"),
        patch("idp_common.bedrock.BedrockClient"),
        patch("idp_common.discovery.classes_discovery.ConfigurationReader") as reader,
        patch("idp_common.discovery.classes_discovery.ConfigurationManager"),
        patch.dict("os.environ", {"CONFIGURATION_TABLE_NAME": "t"}),
    ):
        reader.return_value.get_merged_configuration.return_value = IDPConfig(
            discovery=_DISCOVERY_HOOKS
        )
        svc = ClassesDiscovery(
            input_bucket="b", input_prefix="d.pdf", region="us-east-1", version="v1"
        )
    svc.bedrock_client = MagicMock()
    svc.bedrock_client.invoke_model.return_value = _converse("not json")
    return svc


class TestDiscovery:
    def _hook_of_last_call(self, client):
        return client.invoke_model.call_args.kwargs["model_lambda_hook_arn"]

    def test_class_discovery_without_ground_truth(self, classes_discovery):
        try:
            classes_discovery._extract_data_from_document(
                b"%PDF-1.4", "pdf", max_retries=1
            )
        except Exception:
            pass  # the reply is not a schema; only the request matters here
        assert self._hook_of_last_call(classes_discovery.bedrock_client) == ARN + "-1"

    def test_class_discovery_with_ground_truth(self, classes_discovery):
        try:
            classes_discovery._extract_data_from_document_with_ground_truth(
                b"%PDF-1.4", "pdf", {"a": "b"}, max_retries=1
            )
        except Exception:
            pass
        assert self._hook_of_last_call(classes_discovery.bedrock_client) == ARN + "-2"

    def test_auto_split(self, classes_discovery):
        with patch("idp_common.bedrock.extract_text_from_response", return_value="[]"):
            try:
                classes_discovery.auto_detect_sections(
                    input_bucket="b", input_prefix="d.pdf", file_bytes=b"%PDF-1.4"
                )
            except Exception:
                pass
        assert self._hook_of_last_call(classes_discovery.bedrock_client) == ARN + "-3"

    def test_rule_discovery(self):
        from idp_common.discovery.rules_discovery import RulesDiscovery

        d = RulesDiscovery(
            input_bucket="b",
            input_prefix="p.pdf",
            config=IDPConfig(discovery=_DISCOVERY_HOOKS),
        )
        d.bedrock_client = MagicMock()
        d.bedrock_client.invoke_model.return_value = _converse("not json")
        try:
            d._extract_rules(b"%PDF-1.4", "pdf", max_retries=1)
        except Exception:
            pass
        assert self._hook_of_last_call(d.bedrock_client) == ARN + "-4"

    def test_discovery_stages_documents_in_the_discovery_bucket(self, monkeypatch):
        from idp_common.discovery.lambda_hook import (
            discovery_lambda_hook_staging_bucket,
        )

        monkeypatch.delenv("WORKING_BUCKET", raising=False)
        monkeypatch.setenv("DISCOVERY_BUCKET", "disc")
        assert discovery_lambda_hook_staging_bucket() == "disc"
        monkeypatch.setenv("WORKING_BUCKET", "work")
        assert discovery_lambda_hook_staging_bucket() == "work"

    def test_the_multi_document_reflection(self):
        from idp_common.discovery.discovery_agent import DiscoveryAgent
        from idp_common.discovery.multi_document_discovery import (
            MultiDocumentDiscovery,
        )

        client = MagicMock()
        client.region = "us-east-1"
        client.invoke_model.return_value = _converse("report")
        client.extract_text_from_response.return_value = "report"
        discovery = MultiDocumentDiscovery(
            region="us-east-1",
            config={
                "analysis_model_id": LAMBDA_HOOK_MODEL_ID,
                "model_lambda_hook_arn": ARN,
            },
            bedrock_client=client,
        )
        assert isinstance(discovery.discovery_agent, DiscoveryAgent)
        discovery.discovery_agent.reflect([])
        kwargs = client.invoke_model.call_args.kwargs
        assert kwargs["model_id"] == LAMBDA_HOOK_MODEL_ID
        assert kwargs["model_lambda_hook_arn"] == ARN


# ---------------------------------------------------------------------------
# #2606 — document blocks in the hook payload
# ---------------------------------------------------------------------------


def _hook_client(staging_bucket=None):
    client = BedrockClient(
        region="us-east-1", lambda_hook_staging_bucket=staging_bucket
    )
    client._s3_client = MagicMock()
    lam = MagicMock()
    payload = MagicMock()
    payload.read.return_value = json.dumps(_converse("ok")).encode()
    lam.invoke.return_value = {"StatusCode": 200, "Payload": payload}
    client._lambda_client = lam
    client._put_metric = MagicMock()
    return client


def _document_content():
    return [
        {
            "document": {
                "format": "pdf",
                "name": "document_messages",
                "source": {"bytes": b"%PDF-1.4 sample"},
            }
        },
        {"text": "describe this"},
    ]


class TestDocumentBlocksReachTheHookByReference:
    def test_a_document_block_becomes_an_s3_reference(self, monkeypatch):
        monkeypatch.delenv("WORKING_BUCKET", raising=False)
        client = _hook_client("staging")

        client.invoke_model(
            model_id=LAMBDA_HOOK_MODEL_ID,
            system_prompt="s",
            content=_document_content(),
            model_lambda_hook_arn=ARN,
            max_retries=1,
        )

        put = client._s3_client.put_object.call_args.kwargs
        assert put["Bucket"] == "staging"
        assert put["Key"].startswith("temp/lambdahook/") and put["Key"].endswith(".pdf")
        assert put["Body"] == b"%PDF-1.4 sample"
        assert put["ContentType"] == "application/pdf"

        sent = json.loads(client._lambda_client.invoke.call_args.kwargs["Payload"])
        document = sent["messages"][0]["content"][0]["document"]
        assert document["format"] == "pdf"
        assert document["name"] == "document_messages"
        assert document["source"] == {
            "s3Location": {"uri": f"s3://staging/{put['Key']}"}
        }
        assert "bytes" not in json.dumps(sent)

    def test_the_working_bucket_is_the_default(self, monkeypatch):
        monkeypatch.setenv("WORKING_BUCKET", "work")
        client = _hook_client()
        client.invoke_model(
            model_id=LAMBDA_HOOK_MODEL_ID,
            system_prompt="s",
            content=_document_content(),
            model_lambda_hook_arn=ARN,
            max_retries=1,
        )
        assert client._s3_client.put_object.call_args.kwargs["Bucket"] == "work"

    def test_with_nowhere_to_stage_it_the_call_is_refused(self, monkeypatch):
        monkeypatch.delenv("WORKING_BUCKET", raising=False)
        client = _hook_client()
        with pytest.raises(ValueError, match="staging bucket"):
            client.invoke_model(
                model_id=LAMBDA_HOOK_MODEL_ID,
                system_prompt="s",
                content=_document_content(),
                model_lambda_hook_arn=ARN,
                max_retries=1,
            )
        client._lambda_client.invoke.assert_not_called()

    def test_a_payload_without_documents_is_unchanged(self, monkeypatch):
        monkeypatch.delenv("WORKING_BUCKET", raising=False)
        client = _hook_client()
        content = [{"text": "hello"}]
        assert client._convert_documents_to_s3_refs(content) is content
        client._s3_client.put_object.assert_not_called()


# ---------------------------------------------------------------------------
# #2607 — bootstrap
# ---------------------------------------------------------------------------


class TestBootstrap:
    def test_a_hook_implies_the_lambdahook_model(self):
        from idp_common.synthesis.bootstrap import BootstrapRequest

        request = BootstrapRequest(prompt="p", model_lambda_hook_arn=ARN)
        assert request.model_id == LAMBDA_HOOK_MODEL_ID
        assert BootstrapRequest(prompt="p").model_id is None

    def test_a_different_model_with_a_hook_is_refused(self):
        from idp_common.synthesis.bootstrap import BootstrapRequest

        with pytest.raises(ValueError, match="LambdaHook"):
            BootstrapRequest(
                prompt="p",
                model_id="us.anthropic.claude-sonnet-4-6",
                model_lambda_hook_arn=ARN,
            )

    def test_catalog_matching_and_authoring_both_reach_the_hook(self):
        from idp_common.synthesis import bootstrap

        client = MagicMock()
        client.invoke_model.return_value = _converse("{}")
        client.extract_text_from_response.return_value = '{"index": null}'
        request = bootstrap.BootstrapRequest(
            prompt="invoices", model_lambda_hook_arn=ARN
        )
        bootstrap.resolve_schema(
            request,
            config_classes=[
                {
                    "$id": "Invoice",
                    "x-aws-idp-document-type": "Invoice",
                    "description": "An invoice",
                    "type": "object",
                    "properties": {},
                }
            ],
            bedrock_client=client,
        )
        contexts = [c.kwargs["context"] for c in client.invoke_model.call_args_list]
        assert "CatalogMatch" in contexts and "SchemaAuthor" in contexts
        for call in client.invoke_model.call_args_list:
            assert call.kwargs["model_id"] == LAMBDA_HOOK_MODEL_ID
            assert call.kwargs["model_lambda_hook_arn"] == ARN

    def test_with_a_hook_the_generator_is_not_run(self):
        from idp_common.synthesis import bootstrap

        request = bootstrap.BootstrapRequest(
            prompt="invoices", target_version="v1", model_lambda_hook_arn=ARN
        )
        schema = {"$id": "Invoice", "x-aws-idp-document-type": "Invoice"}
        with (
            patch.object(
                bootstrap, "resolve_schema", return_value=(schema, "pure_llm", None)
            ),
            patch.object(bootstrap, "refuse_protected_profile"),
            patch.object(bootstrap, "merge_class_into_version"),
            patch(
                "idp_common.synthesis.engine.generator_available",
                return_value=(True, ""),
            ),
            patch("idp_common.synthesis.engine.synthesize") as synthesize,
        ):
            result = bootstrap.run_bootstrap(
                request, config_manager=MagicMock(), test_set_bucket="tsb"
            )
        synthesize.assert_not_called()
        assert result.success
        assert any("LambdaHook" in m for m in result.messages)
