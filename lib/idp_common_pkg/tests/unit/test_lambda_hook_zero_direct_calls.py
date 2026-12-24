# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""With a hook on every hookable setting, no feature calls a model runtime directly.

Issue #2603, criterion 4. ``idp_common.config.lambda_hook_coverage`` lists the
settings and features whose model calls reach a LambdaHook. This test builds one
profile from the shipped defaults with **every** hookable setting set to
``LambdaHook``, each with its own hook ARN, and drives each feature's real call
site with it. Below the shared ``BedrockClient`` nothing is mocked: every boto3
client is built by a patched ``Session.client``, which hands out

* for ``bedrock-runtime``, ``bedrock-agent-runtime`` and ``sagemaker-runtime``, a
  trap that records any operation called on it and raises, and
* for ``lambda``, a stand-in hook that records the function and the payload's
  ``context`` and answers with a Converse-shaped reply.

A driver passes when the hook was invoked with the ARN the inventory says the
setting reads, under one of its contexts, and the trap recorded nothing. The trap
is checked after the driver returns as well as by its raise, because several call
sites catch a failed model call and degrade (a score of 0, a fallback); a
recorded call fails the test even when the feature swallowed the error.

``test_every_hookable_entry_has_a_driver`` ties the drivers to the inventory, so
a setting that becomes hookable without a driver here fails.

This is a unit-level stand-in for a run with direct Bedrock denied. It drives one
call per setting, not a whole document through the pipeline, so a feature that
makes a second, different kind of call on another path is covered only if that
path is one of the drivers below.
"""

from __future__ import annotations

import asyncio
import copy
import io
import json
from typing import Any, Callable
from unittest.mock import MagicMock, patch

import boto3
import pytest
from pydantic import BaseModel

from idp_common.config import lambda_hook_coverage as coverage
from idp_common.config.models import IDPConfig

pytestmark = pytest.mark.unit

ARN_PREFIX = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-hook"
RUNTIME_SERVICES = frozenset(
    {
        "bedrock-runtime",
        "bedrock-agent-runtime",
        "sagemaker-runtime",
        "bedrock-data-automation-runtime",
    }
)


# ---------------------------------------------------------------------------
# The runtime trap and the stand-in hook
# ---------------------------------------------------------------------------


class _Trap:
    """A model-runtime client on which every operation is a test failure."""

    def __init__(self, service: str, calls: list[str]) -> None:
        self._service = service
        self._calls = calls

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") or name in ("meta", "exceptions"):
            return MagicMock()

        def operation(*_args: Any, **_kwargs: Any) -> Any:
            self._calls.append(f"{self._service}.{name}")
            raise AssertionError(f"direct model-runtime call: {self._service}.{name}")

        return operation


#: What the stand-in hook answers, by the payload's ``context``. Anything not
#: listed gets an empty JSON object, which every caller below accepts as a reply.
_REPLIES = {
    "Evaluation": '{"match": true, "score": 1.0, "reason": "same"}',
    "Classification": '{"class": "Invoice"}',
    "SectionClassification": '{"class": "Invoice"}',
    "Splitting": '{"sections": []}',
    "Extraction": '{"InvoiceNumber": "1"}',
    "ExtractionEscalation": '{"InvoiceNumber": "1"}',
    "Assessment": '{"InvoiceNumber": {"confidence": 0.9}}',
    "Summarization": '{"summary": "s"}',
    "Z3ValueExtraction": '<response>{"values": {"a": 1}}</response>',
    "Z3RuleTranslation": "{}",
    "CatalogMatch": '{"index": null}',
    "SchemaAuthor": (
        '{"$id": "Invoice", "x-aws-idp-document-type": "Invoice", '
        '"type": "object", "description": "An invoice", '
        '"properties": {"InvoiceNumber": {"type": "string"}}}'
    ),
}


class _Hook:
    """The ``lambda`` client: records each invocation and answers like a hook."""

    def __init__(self) -> None:
        self.invocations: list[tuple[str, str]] = []

    def invoke(self, FunctionName: str, Payload: Any, **_kwargs: Any) -> dict:
        payload = json.loads(Payload)
        context = payload.get("context", "")
        self.invocations.append((FunctionName, context))
        if payload.get("protocolVersion") == 2 and payload.get("operation") in (
            None,
            "converse",
        ):
            return _agent_turn(payload)
        if payload.get("operation") == "embed":
            # A protocol version 2 embed reply: one vector per input.
            reply = {
                "protocolVersion": 2,
                "embeddings": [[0.6, 0.8, 0.0] for _ in payload["inputs"]],
                "usage": {"inputTokens": 1},
            }
            return {
                "StatusCode": 200,
                "Payload": io.BytesIO(json.dumps(reply).encode()),
            }
        reply = {
            "output": {
                "message": {
                    "role": "assistant",
                    "content": [{"text": _REPLIES.get(context, "{}")}],
                }
            },
            "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
        }
        return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(reply).encode())}


def _agent_turn(payload: dict) -> dict:
    """A protocol version 2 reply that drives an extraction agent to the end.

    The first turn calls ``extraction_tool`` with an empty extraction (every field
    of the probe classes is optional); once a ``toolResult`` is in the
    conversation the agent is told it is done.
    """
    answered = any(
        "toolResult" in block
        for message in payload["messages"]
        for block in message.get("content", [])
    )
    if answered:
        content: list = [{"text": "done"}]
        stop = "end_turn"
    else:
        content = [
            {
                "toolUse": {
                    "toolUseId": "turn-1",
                    "name": "extraction_tool",
                    "input": {"extraction": {}},
                }
            }
        ]
        stop = "tool_use"
    reply = {
        "protocolVersion": 2,
        "output": {"message": {"role": "assistant", "content": content}},
        "stopReason": stop,
        "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
    }
    return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(reply).encode())}


@pytest.fixture
def runtime(monkeypatch):
    """Patch every boto3 client; yield (trap calls, hook)."""
    from idp_common.bedrock import client as client_module

    calls: list[str] = []
    hook = _Hook()

    def fake_client(_session: Any, service_name: str, *_a: Any, **_k: Any) -> Any:
        if service_name in RUNTIME_SERVICES:
            return _Trap(service_name, calls)
        if service_name == "lambda":
            return hook
        return MagicMock(name=f"{service_name}-client")

    monkeypatch.setattr(boto3.session.Session, "client", fake_client)
    monkeypatch.setattr(
        boto3.session.Session, "resource", lambda *_a, **_k: MagicMock()
    )
    # The shared client caches what it built in an earlier test.
    for attribute in ("_client", "_lambda_client", "_s3_client"):
        monkeypatch.setattr(client_module.default_client, attribute, None)
    monkeypatch.setattr(client_module.default_client, "_put_metric", MagicMock())
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("WORKING_BUCKET", "staging-bucket")
    monkeypatch.delenv("BEDROCK_ASSUME_ROLE_ARN", raising=False)
    monkeypatch.setattr("time.sleep", lambda *_a, **_k: None)
    yield calls, hook


# ---------------------------------------------------------------------------
# A profile with every hookable setting on the hook
# ---------------------------------------------------------------------------


def _set(data: dict, path: str, value: Any) -> None:
    *parents, leaf = path.split(".")
    for part in parents:
        data = data.setdefault(part, {})
    data[leaf] = value


def _get(data: Any, path: str) -> Any:
    for part in path.split("."):
        data = data[part] if isinstance(data, dict) else getattr(data, part)
    return data


_INVOICE = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "Invoice",
    "x-aws-idp-document-type": "Invoice",
    "type": "object",
    "description": "An invoice",
    "properties": {
        "InvoiceNumber": {
            "type": "string",
            "description": "The invoice number",
            "x-aws-idp-evaluation-method": "LLM",
        }
    },
}


def _hook_arn(path: str) -> str:
    return f"{ARN_PREFIX}-{path.replace('.', '-').replace('_', '-')}"


def hooked_profile() -> IDPConfig:
    """The shipped defaults with every hookable setting on its own hook."""
    from idp_common.config.merge_utils import load_system_defaults
    from idp_common.prompt_comments import strip_prompt_comments_in_config

    data = copy.deepcopy(
        strip_prompt_comments_in_config(load_system_defaults("pattern-2"))
    )
    for path, setting in coverage.HOOKABLE_SETTINGS.items():
        _set(data, path, coverage.LAMBDA_HOOK_MODEL)
        # Where two settings share a hook field (an escalation model reads its
        # step's), the field is named after the field, so both expect the same ARN.
        _set(data, setting.hook_field, _hook_arn(setting.hook_field))
    _set(data, "ocr.backend", "bedrock")
    _set(data, "extraction.mode", "simple")
    _set(data, "extraction.validation.fail_action", "escalate")
    _set(data, "classes", [copy.deepcopy(_INVOICE)])
    return IDPConfig(**data)


def _expected_arn(config: IDPConfig, path: str) -> str:
    return _get(config, coverage.HOOKABLE_SETTINGS[path].hook_field)


# ---------------------------------------------------------------------------
# One driver per hookable setting or feature
# ---------------------------------------------------------------------------

DRIVERS: dict[str, Callable[[IDPConfig], None]] = {}


def driver(*keys: str):
    def register(fn: Callable[[IDPConfig], None]):
        for key in keys:
            assert key not in DRIVERS, key
            DRIVERS[key] = fn
        return fn

    return register


def _png() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), "white").save(buffer, format="PNG")
    return buffer.getvalue()


@driver("ocr.model_id")
def _ocr(config: IDPConfig) -> None:
    from idp_common.ocr.service import OcrService

    service = OcrService(region="us-east-1", config=config, backend="bedrock")
    service._invoke_bedrock_page(_png())


def _classify(stage_name: str):
    def run(config: IDPConfig) -> None:
        from idp_common.classification.service import ClassificationService

        service = ClassificationService(region="us-east-1", config=config)
        stage = getattr(ClassificationService, stage_name)
        service._invoke_bedrock_model(
            [{"text": "classify"}], service._get_classification_config(stage)
        )

    return run


driver("classification.combined.llm.model")(_classify("STAGE_CLASSIFICATION"))
driver("classification.split_then_classify.splitting.llm.model")(
    _classify("STAGE_SPLITTING")
)
driver("classification.split_then_classify.section_classification.llm.model")(
    _classify("STAGE_SECTION_CLASSIFICATION")
)


def _extraction_service(config: IDPConfig):
    from idp_common.extraction.service import ExtractionService, SectionInfo

    service = ExtractionService(region="us-east-1", config=config)
    service._class_schema = copy.deepcopy(_INVOICE)
    service._wire_class_schema = copy.deepcopy(_INVOICE)
    info = SectionInfo(
        class_label="Invoice",
        sorted_page_ids=["1"],
        page_indices=[0],
        output_bucket="b",
        output_key="k",
        output_uri="s3://b/k",
        start_page=1,
        end_page=1,
    )
    return service, info


@driver("extraction.model")
def _extraction(config: IDPConfig) -> None:
    service, info = _extraction_service(config)
    service._invoke_extraction_model(
        [{"text": "extract the invoice number"}], "system", info
    )


@driver("extraction.validation.escalation_model")
def _validation_escalation(config: IDPConfig) -> None:
    from idp_common.extraction.validation import validate_extraction

    service, info = _extraction_service(config)
    assert service._resolve_escalation_model() == coverage.LAMBDA_HOOK_MODEL
    report = validate_extraction({"InvoiceNumber": 7}, service._class_schema)
    assert not report.valid, "the probe value must fail validation"
    service._escalate_simple_fields(
        extracted_fields={"InvoiceNumber": 7},
        report=report,
        escalation_model=service._resolve_escalation_model(),
        content=[{"text": "extract"}],
        system_prompt="system",
        section_info=info,
    )


@driver("extraction.agentic.correction_pass.model_id")
def _correction_pass(config: IDPConfig) -> None:
    """The #2876 correction pass, whose agent runs on its own model setting."""
    service, _info = _extraction_service(config)
    assert config.extraction.agentic.correction_pass.model_id == (
        coverage.LAMBDA_HOOK_MODEL
    )
    service._document_text = "--- PAGE 1 ---\nInvoice 7"
    service._page_images = [_png()]
    # The probe hook's reply is not a correction list, so the pass may record a
    # failure; only where its turns went matters here.
    service._run_correction_pass(
        extracted_fields={"InvoiceNumber": None},
        data_model=None,
        conflicts=None,
        metering={},
        model_id=config.extraction.model,
    )


def _assess(config: IDPConfig, *, escalate: bool) -> None:
    from idp_common.assessment.service import AssessmentService

    if escalate:
        # The base confidence model on Bedrock, so a call that dropped the
        # escalation override would reach the runtime trap rather than the same
        # hook under the same context.
        data = config.model_dump()
        _set(data, "extraction.confidence.model", BEDROCK_MODEL)
        config = IDPConfig(**data)
    service = AssessmentService(region="us-east-1", config=config)
    override = None
    if escalate:
        override = service._resolve_confidence_escalation_model("Invoice")
        assert override == coverage.LAMBDA_HOOK_MODEL
    service.assess_results(
        class_label="Invoice",
        extraction_results={"InvoiceNumber": "1"},
        document_text="Invoice 1",
        page_images=[],
        model_id_override=override,
    )


driver("extraction.confidence.model")(lambda c: _assess(c, escalate=False))
driver("extraction.confidence.escalation_model")(lambda c: _assess(c, escalate=True))


@driver("summarization.model")
def _summarization(config: IDPConfig) -> None:
    from idp_common.summarization.service import SummarizationService

    service = SummarizationService(region="us-east-1", config=config)
    service._invoke_bedrock_model(
        [{"text": "summarize"}], service._get_summarization_config()
    )


@driver("chat.model")
def _chat(config: IDPConfig) -> None:
    """The two calls the chat processor makes for a turn on a hooked profile.

    The processor (``src/lambda/chat_with_document_processor``) reads the profile
    as a dict, asks ``chat_lambda_hook_arn`` which function it names, and sends the
    turn with ``invoke_chat_lambda_hook``; its own suite drives that branching,
    with Bedrock as a mock that fails on use.
    """
    from idp_common.chat_models import chat_lambda_hook_arn, invoke_chat_lambda_hook

    profile = config.model_dump(mode="python")
    arn = chat_lambda_hook_arn(profile)
    assert arn, "the hooked profile does not send chat to a hook"
    chat = profile["chat"]
    invoke_chat_lambda_hook(
        lambda_arn=arn,
        system_prompt=chat["system_prompt"],
        user_text="document text\n\nThe user's question is: what is this?",
        temperature=chat["temperature"],
        top_p=chat["top_p"],
        top_k=chat["top_k"],
        max_tokens=chat["max_tokens"],
    )


@driver("evaluation.llm_method.model")
def _evaluation(config: IDPConfig) -> None:
    from idp_common.evaluation.stickler_backend.comparators import (
        create_llm_comparator_from_config,
        surface_model_call_errors,
    )

    comparator = create_llm_comparator_from_config(
        config.evaluation.llm_method.model_dump()
    )
    # Inside the switch a failed call raises rather than scoring 0.0, so a
    # direct call cannot hide behind a score here either.
    with surface_model_call_errors(True):
        assert comparator.compare("A-1", "A 1") == 1.0


@driver("rule_validation.fact_extraction.model")
def _fact_extraction(config: IDPConfig) -> None:
    from idp_common.rule_validation import service as service_module

    service = service_module.RuleValidationService(config=config)
    asyncio.run(service._process_rule_question("r", "history", "pt", config))


@driver("rule_validation.rule_validation_orchestrator.model")
def _rule_summary(config: IDPConfig) -> None:
    from idp_common.rule_validation import orchestrator as orchestrator_module

    orchestrator = orchestrator_module.RuleValidationOrchestratorService(config=config)
    asyncio.run(
        orchestrator._summarize_responses(
            {"pt": [{"rule": "r", "rule_id": "pt.r"}]}, config
        )
    )


def _translator(config: IDPConfig):
    from idp_common.rule_validation.z3.rule_translator import RuleTranslator
    from idp_common.rule_validation.z3_engine import (
        _build_extraction_config,
        _build_translator_config,
    )

    # The shipped defaults leave the Z3 prompts empty (the translator loads its
    # packaged ones elsewhere); the request shape is what matters here.
    rv = config.rule_validation
    translator = rv.z3_rule_translator.model_copy(
        update={"system_prompt": "SYS", "task_prompt": "{rule} {data_example}"}
    )
    extraction = rv.z3_value_extraction.model_copy(
        update={
            "system_prompt": "SYS",
            "task_prompt": (
                "{rule_description} {natural_language_rule} {parameters_json} "
                "{data_type} {data}"
            ),
        }
    )
    return RuleTranslator(
        translator_config=_build_translator_config(translator),
        extraction_config=_build_extraction_config(extraction),
    )


@driver("rule_validation.z3_rule_translator.model")
def _z3_translation(config: IDPConfig) -> None:
    _translator(config)._invoke_bedrock("PROMPT", use_extraction_config=False)


@driver("rule_validation.z3_value_extraction.model")
def _z3_value_extraction(config: IDPConfig) -> None:
    _translator(config)._invoke_bedrock("PROMPT", use_extraction_config=True)


def _classes_discovery(config: IDPConfig):
    from idp_common.discovery.classes_discovery import ClassesDiscovery

    with (
        patch("idp_common.discovery.classes_discovery.ConfigurationReader") as reader,
        patch("idp_common.discovery.classes_discovery.ConfigurationManager"),
        patch.dict("os.environ", {"CONFIGURATION_TABLE_NAME": "t"}),
    ):
        reader.return_value.get_merged_configuration.return_value = config
        return ClassesDiscovery(
            input_bucket="b", input_prefix="d.pdf", region="us-east-1", version="v1"
        )


def _ignoring_the_reply(call: Callable[[], Any]) -> None:
    """Run a discovery call whose reply ``{}`` is not a usable schema.

    Only the request matters here; a raise from the trap is still recorded by it
    and fails the test after the driver returns.
    """
    try:
        call()
    except AssertionError:
        raise
    except Exception:  # noqa: BLE001 - the reply, not the request, is unusable
        pass


@driver("discovery.without_ground_truth.model_id")
def _discovery(config: IDPConfig) -> None:
    service = _classes_discovery(config)
    _ignoring_the_reply(
        lambda: service._extract_data_from_document(b"%PDF-1.4", "pdf", max_retries=1)
    )


@driver("discovery.with_ground_truth.model_id")
def _discovery_with_ground_truth(config: IDPConfig) -> None:
    service = _classes_discovery(config)
    _ignoring_the_reply(
        lambda: service._extract_data_from_document_with_ground_truth(
            b"%PDF-1.4", "pdf", {"a": "b"}, max_retries=1
        )
    )


@driver("discovery.auto_split.model_id")
def _auto_split(config: IDPConfig) -> None:
    service = _classes_discovery(config)
    _ignoring_the_reply(
        lambda: service.auto_detect_sections(
            input_bucket="b", input_prefix="d.pdf", file_bytes=b"%PDF-1.4"
        )
    )


@driver("discovery.rules.model")
def _rule_discovery(config: IDPConfig) -> None:
    from idp_common.discovery.rules_discovery import RulesDiscovery

    discovery = RulesDiscovery(input_bucket="b", input_prefix="p.pdf", config=config)
    _ignoring_the_reply(
        lambda: discovery._extract_rules(b"%PDF-1.4", "pdf", max_retries=1)
    )


@driver("bootstrap")
def _bootstrap(config: IDPConfig) -> None:
    from idp_common.bedrock.client import BedrockClient
    from idp_common.synthesis import bootstrap

    request = bootstrap.BootstrapRequest(
        prompt="invoices", model_lambda_hook_arn=_hook_arn("bootstrap")
    )
    bootstrap.resolve_schema(
        request,
        config_classes=[copy.deepcopy(_INVOICE)],
        bedrock_client=BedrockClient(region="us-east-1", metrics_enabled=False),
    )


@driver("classification.split_then_classify.section_classification.embeddings.model")
def _section_embeddings(config: IDPConfig) -> None:
    from types import SimpleNamespace

    from idp_common.classification.embeddings_labeler import EmbeddingSectionLabeler

    section = config.classification.split_then_classify.section_classification
    labeler = EmbeddingSectionLabeler(SimpleNamespace(region="us-east-1"), section)
    vector, metering = labeler._embed(
        image_bytes=_png(), input_type="search_query", where="the probe section"
    )
    assert vector and all(
        k.startswith("SectionClassification/lambda_hook/") for k in metering
    )


def _semantic_compare(comparator: Any) -> None:
    from idp_common.evaluation.stickler_backend.comparators import (
        cache_evaluation_embeddings,
        surface_model_call_errors,
    )

    # Inside the switch a denied call raises rather than falling back to string
    # equality; the identical vectors the stand-in returns score 1.0, which string
    # equality of these two values would not.
    with surface_model_call_errors(True), cache_evaluation_embeddings():
        assert comparator.compare("Acme Corp", "ACME Corporation") == 1.0


@driver("evaluation.semantic_method.model_id")
def _semantic_evaluation(config: IDPConfig) -> None:
    from idp_common.evaluation.stickler_backend import comparators

    comparators._embedding_client = None
    semantic = config.evaluation.semantic_method
    _semantic_compare(
        comparators.IDPSemanticComparator(
            model_id=semantic.model_id,
            model_lambda_hook_arn=semantic.model_lambda_hook_arn,
        )
    )


@driver("discovery.multi_document.embedding_model_id")
def _multi_document_embeddings(config: IDPConfig) -> None:
    from idp_common.bedrock.client import BedrockClient
    from idp_common.discovery.multi_document_discovery import MultiDocumentDiscovery

    discovery = MultiDocumentDiscovery(
        region="us-east-1",
        config=config.discovery.multi_document.model_dump(),
        bedrock_client=BedrockClient(region="us-east-1", metrics_enabled=False),
    )
    embeddings, valid = discovery.embedding_service.embed_images_from_bytes([_png()])
    assert valid == [0] and len(embeddings) == 1


@driver("multi_document_reflection")
def _reflection(config: IDPConfig) -> None:
    from idp_common.bedrock.client import BedrockClient
    from idp_common.discovery.multi_document_discovery import MultiDocumentDiscovery

    discovery = MultiDocumentDiscovery(
        region="us-east-1",
        config={
            "analysis_model_id": coverage.LAMBDA_HOOK_MODEL,
            "model_lambda_hook_arn": _hook_arn("multi_document_reflection"),
        },
        bedrock_client=BedrockClient(region="us-east-1", metrics_enabled=False),
    )
    discovery.discovery_agent.reflect([])


# ---------------------------------------------------------------------------
# Class-schema model keys: the setting stays on Bedrock, the class key is the hook
# ---------------------------------------------------------------------------

BEDROCK_MODEL = "us.amazon.nova-2-lite-v1:0"
SCHEMA_DRIVERS: dict[str, Callable[[IDPConfig], None]] = {}


def _override_profile(config: IDPConfig, key: str) -> IDPConfig:
    """``config`` with the overridden setting on Bedrock and ``key`` on the hook."""
    entry = coverage.HOOKABLE_SCHEMA_KEYS[key]
    data = config.model_dump()
    _set(data, entry.overrides, BEDROCK_MODEL)
    container, _, member = key.partition(".")
    for schema in data["classes"]:
        if member:
            # A dotted key sits on a property (the evaluation method config).
            prop = schema["properties"]["InvoiceNumber"]
            prop[container] = {member: coverage.LAMBDA_HOOK_MODEL}
        else:
            schema[key] = coverage.LAMBDA_HOOK_MODEL
    return IDPConfig(**data)


def _with_class_key(service: Any, key: str) -> Any:
    service._class_schema = {**service._class_schema, key: coverage.LAMBDA_HOOK_MODEL}
    return service


def _schema_extraction(config: IDPConfig) -> None:
    service, info = _extraction_service(config)
    _with_class_key(service, "x-aws-idp-extraction-model")
    assert config.extraction.model == BEDROCK_MODEL
    service._invoke_extraction_model([{"text": "extract"}], "system", info)


def _schema_extraction_escalation(config: IDPConfig) -> None:
    from idp_common.extraction.validation import validate_extraction

    service, info = _extraction_service(config)
    _with_class_key(service, "x-aws-idp-extraction-escalation-model")
    assert service._resolve_escalation_model() == coverage.LAMBDA_HOOK_MODEL
    report = validate_extraction({"InvoiceNumber": 7}, service._class_schema)
    service._escalate_simple_fields(
        extracted_fields={"InvoiceNumber": 7},
        report=report,
        escalation_model=service._resolve_escalation_model(),
        content=[{"text": "extract"}],
        system_prompt="system",
        section_info=info,
    )


def _schema_evaluation(config: IDPConfig) -> None:
    from idp_common.evaluation.stickler_backend.comparators import (
        create_llm_comparator_from_config,
        surface_model_call_errors,
    )
    from idp_common.evaluation.stickler_backend.mapper import (
        SticklerConfigMapper,
    )

    assert config.evaluation.llm_method.model == BEDROCK_MODEL
    built = SticklerConfigMapper.build_stickler_model_config(
        copy.deepcopy(config.classes[0]),
        llm_config=config.evaluation.llm_method.model_dump(),
    )
    field = built["schema"]["properties"]["InvoiceNumber"][
        "x-aws-stickler-comparator-config"
    ]
    assert field["model"] == coverage.LAMBDA_HOOK_MODEL
    comparator = create_llm_comparator_from_config(field)
    with surface_model_call_errors(True):
        assert comparator.compare("A-1", "A 1") == 1.0


def _schema_semantic_evaluation(config: IDPConfig) -> None:
    from idp_common.evaluation.stickler_backend import comparators
    from idp_common.evaluation.stickler_backend.mapper import SticklerConfigMapper

    comparators._embedding_client = None
    assert config.evaluation.semantic_method.model_id == BEDROCK_MODEL
    schema = copy.deepcopy(config.classes[0])
    schema["properties"]["InvoiceNumber"]["x-aws-idp-evaluation-method"] = "SEMANTIC"
    built = SticklerConfigMapper.build_stickler_model_config(
        schema, semantic_config=config.evaluation.semantic_method.model_dump()
    )
    field = built["schema"]["properties"]["InvoiceNumber"][
        "x-aws-stickler-comparator-config"
    ]
    # The field's own model_id wins over the setting; the hook comes from it.
    assert field["model_id"] == coverage.LAMBDA_HOOK_MODEL
    _semantic_compare(comparators.IDPSemanticComparator(**field))


SCHEMA_DRIVERS["x-aws-idp-evaluation-method-config.model"] = _schema_evaluation
SCHEMA_DRIVERS["x-aws-idp-evaluation-method-config.model_id"] = (
    _schema_semantic_evaluation
)
SCHEMA_DRIVERS["x-aws-idp-extraction-model"] = _schema_extraction
SCHEMA_DRIVERS["x-aws-idp-extraction-escalation-model"] = _schema_extraction_escalation
SCHEMA_DRIVERS["x-aws-idp-confidence-escalation-model"] = lambda c: _assess(
    c, escalate=True
)


# ---------------------------------------------------------------------------
# The agentic route: the same settings, with the Strands agent's turns (#2610)
# ---------------------------------------------------------------------------

AGENTIC_DRIVERS: dict[str, Callable[[IDPConfig], None]] = {}


def _agentic_profile(config: IDPConfig) -> IDPConfig:
    data = config.model_dump()
    _set(data, "extraction.mode", "advanced")
    _set(data, "discovery.rules.agentic.enabled", True)
    return IDPConfig(**data)


class _Probe(BaseModel):
    """A probe extraction class with one optional field."""

    InvoiceNumber: str | None = None


def _run_agent(config: IDPConfig, model_id: str, context: str) -> None:
    from idp_common.extraction.agentic_idp import structured_output_async

    result, _ = asyncio.run(
        structured_output_async(
            model_id=model_id,
            data_format=_Probe,
            prompt="extract",
            config=config,
            page_images=[_png()],
            context=context,
            strands_throttle_retries=False,
        )
    )
    assert isinstance(result, _Probe)


@lambda fn: AGENTIC_DRIVERS.setdefault("extraction.model", fn)
def _agentic_extraction(config: IDPConfig) -> None:
    assert config.extraction.agentic.enabled
    _run_agent(config, config.extraction.model, "Extraction")


@lambda fn: AGENTIC_DRIVERS.setdefault("extraction.validation.escalation_model", fn)
def _agentic_escalation(config: IDPConfig) -> None:
    from idp_common.extraction.service import ESCALATION_METERING_CONTEXT

    service, _info = _extraction_service(config)
    escalation_model = service._resolve_escalation_model()
    assert escalation_model == coverage.LAMBDA_HOOK_MODEL
    _run_agent(config, escalation_model, ESCALATION_METERING_CONTEXT)


@lambda fn: AGENTIC_DRIVERS.setdefault("discovery.rules.model", fn)
def _agentic_rule_discovery(config: IDPConfig) -> None:
    from idp_common.discovery.rules_discovery import RulesDiscovery

    assert config.discovery.rules.agentic.enabled
    discovery = RulesDiscovery(input_bucket="b", input_prefix="p.pdf", config=config)
    # The probe hook's empty extraction is not a valid rule set; only the turns
    # matter here.
    _ignoring_the_reply(
        lambda: discovery._extract_rules(b"%PDF-1.4", "pdf", max_retries=1)
    )


#: What each hookable feature's driver should reach: (ARN, contexts).
FEATURE_EXPECTATIONS = {
    "bootstrap": (_hook_arn("bootstrap"), ("CatalogMatch", "SchemaAuthor")),
    "multi_document_reflection": (
        _hook_arn("multi_document_reflection"),
        ("discovery/reflection",),
    ),
}


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_every_hookable_entry_has_a_driver():
    expected = set(coverage.HOOKABLE_SETTINGS) | set(coverage.HOOKABLE_FEATURES)
    assert set(DRIVERS) == expected
    assert set(SCHEMA_DRIVERS) == set(coverage.HOOKABLE_SCHEMA_KEYS)
    assert set(FEATURE_EXPECTATIONS) == set(coverage.HOOKABLE_FEATURES)


def test_the_profile_routes_every_hookable_setting_to_the_hook():
    config = hooked_profile()
    for path in coverage.HOOKABLE_SETTINGS:
        assert _get(config, path) == coverage.LAMBDA_HOOK_MODEL, path
        assert _expected_arn(config, path).startswith(ARN_PREFIX), path
    assert coverage.profile_uses_lambda_hook(config)


@pytest.mark.parametrize("key", sorted(DRIVERS))
def test_the_feature_reaches_its_hook_and_no_model_runtime(key, runtime):
    calls, hook = runtime
    config = hooked_profile()
    DRIVERS[key](config)

    assert calls == [], f"{key} called a model runtime directly: {calls}"
    if key in coverage.HOOKABLE_SETTINGS:
        arn = _expected_arn(config, key)
        contexts = coverage.HOOKABLE_SETTINGS[key].contexts
    else:
        arn, contexts = FEATURE_EXPECTATIONS[key]
    reached = [c for function, c in hook.invocations if function == arn]
    assert reached, f"{key} never invoked {arn}; invocations: {hook.invocations}"
    assert set(reached) <= set(contexts), (key, reached, contexts)
    others = {f for f, _ in hook.invocations} - {arn}
    assert not others, f"{key} invoked another setting's hook: {others}"


@pytest.mark.parametrize("key", sorted(SCHEMA_DRIVERS))
def test_a_class_schema_key_follows_its_settings_hook(key, runtime):
    """With the setting itself on Bedrock, ``LambdaHook`` in the class key alone
    routes that class's call to the setting's hook."""
    calls, hook = runtime
    config = _override_profile(hooked_profile(), key)
    SCHEMA_DRIVERS[key](config)

    entry = coverage.HOOKABLE_SCHEMA_KEYS[key]
    arn = _expected_arn(config, entry.overrides)
    assert calls == [], f"{key} called a model runtime directly: {calls}"
    reached = [c for function, c in hook.invocations if function == arn]
    assert reached, f"{key} never invoked {arn}; invocations: {hook.invocations}"
    assert set(reached) <= set(coverage.HOOKABLE_SETTINGS[entry.overrides].contexts)


def test_no_hookable_setting_has_a_route_without_a_hook():
    """Agentic extraction and agentic policy discovery were the routes without a
    hook (#2610); each of their settings has an agentic driver below."""
    assert {
        path for path, s in coverage.HOOKABLE_SETTINGS.items() if s.not_hookable_when
    } == set()
    assert set(AGENTIC_DRIVERS) == {
        "extraction.model",
        "extraction.validation.escalation_model",
        "discovery.rules.model",
    }


@pytest.mark.parametrize("key", sorted(AGENTIC_DRIVERS))
def test_the_agentic_route_reaches_the_settings_hook(key, runtime):
    calls, hook = runtime
    config = _agentic_profile(hooked_profile())
    AGENTIC_DRIVERS[key](config)

    assert calls == [], f"{key} (agentic) called a model runtime directly: {calls}"
    arn = _expected_arn(config, key)
    reached = [c for function, c in hook.invocations if function == arn]
    assert len(reached) >= 2 or key == "discovery.rules.model", (key, reached)
    assert reached, f"{key} never invoked {arn}; invocations: {hook.invocations}"
    assert set(reached) <= set(coverage.HOOKABLE_SETTINGS[key].contexts)
    others = {f for f, _ in hook.invocations} - {arn}
    assert not others, f"{key} invoked another setting's hook: {others}"


def test_the_trap_fails_a_direct_call(runtime):
    """The trap is not vacuous: a setting left on Bedrock is caught."""
    calls, hook = runtime
    config = hooked_profile()
    data = config.model_dump()
    data["summarization"]["model"] = "us.amazon.nova-2-lite-v1:0"
    with pytest.raises(AssertionError, match="direct model-runtime call"):
        DRIVERS["summarization.model"](IDPConfig(**data))
    assert calls and calls[0].startswith("bedrock-runtime.")
    assert not hook.invocations
