# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Which model calls can be sent to a LambdaHook, and which cannot yet.

This module is the one machine-readable statement of LambdaHook coverage. It
holds these things:

* :data:`HOOKABLE_SETTINGS` -- every configuration setting that names a model and
  sends its call to the hook when it is set to ``LambdaHook``, with the
  ``model_lambda_hook_arn`` field the call reads.
* :data:`UNCOVERED_MODEL_SETTINGS` -- every other configuration setting that
  names a model, with the reason it is not hookable and, where one is filed, the
  issue that will make it hookable.
* :data:`HOOKABLE_SCHEMA_KEYS` -- the class-schema keys that name a model for one
  class in place of a setting, each following that setting's hook.
* :data:`HOOKABLE_FEATURES` and :data:`UNCOVERED_MODEL_FEATURES` -- the same
  split for model calls that no configuration setting selects (``idp-cli
  bootstrap``, the Quick Start agent, the Knowledge Base query, and so on).
* :data:`MODEL_CLIENT_SITES` -- every place in the deployed code and the CLI that
  builds a model client, with the settings or features each one serves.

Three consumers read it, so it must stay plain data:

* ``scripts/tests/test_lambda_hook_coverage.py`` walks ``IDPConfig`` and fails on
  a model setting in neither settings list, scans the source for model-client
  construction and fails on a site this inventory does not name, and checks that
  ``docs/lambda-hook-inference.md`` lists exactly these settings.
* The evaluation comparators read :func:`profile_uses_lambda_hook` to decide
  whether a failed direct model call may degrade to a score or a fallback.
* Hook-only profiles (#2611) are to drive the Configuration page and save-time
  validation from :func:`coverage_as_dict`, so they and this inventory cannot
  disagree.

A setting that a later change makes hookable moves from
:data:`UNCOVERED_MODEL_SETTINGS` to :data:`HOOKABLE_SETTINGS` in that change, and
the hook guide's tables move with it; the coverage test fails until both have.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

#: The ``model`` value that sends a call to the hook (``BedrockClient``'s
#: ``LAMBDA_HOOK_MODEL_ID``, repeated here so this module imports nothing).
LAMBDA_HOOK_MODEL = "LambdaHook"


@dataclass(frozen=True)
class HookCondition:
    """A configuration value under which a hookable setting does not reach the hook."""

    #: Dotted path from the ``IDPConfig`` root.
    setting: str
    #: The value of ``setting`` that takes the call off the hook route.
    value: Any
    reason: str
    #: The issue that will give that route a hook, or None.
    issue: int | None = None


@dataclass(frozen=True)
class HookableSetting:
    """A model setting whose call goes to the hook when it is ``LambdaHook``."""

    #: Dotted path from the ``IDPConfig`` root of the field naming the model.
    path: str
    #: Dotted path of the ``model_lambda_hook_arn`` field the call reads. It is the
    #: sibling field for most settings; an escalation model reads its step's field.
    hook_field: str
    #: The step, as the hook guide names it.
    step: str
    #: The ``context`` values the hook receives from this setting's calls.
    contexts: tuple[str, ...]
    #: Configuration under which this setting's model is called by a route that has
    #: no hook. With the hook configured and one of these set, the call fails.
    not_hookable_when: tuple[HookCondition, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class SchemaModelKey:
    """A class-schema key that names a model and overrides a setting for its class."""

    #: The ``x-aws-idp-*`` key, as it appears in a class schema. A dotted key
    #: (``x-aws-idp-evaluation-method-config.model``) is a member of the object
    #: that key holds, and may sit on any property of the class.
    key: str
    #: The ``IDPConfig`` setting it replaces for that class (a ``HOOKABLE_SETTINGS``
    #: key); the call reads that setting's hook field.
    overrides: str
    note: str = ""


@dataclass(frozen=True)
class UncoveredModelSetting:
    """A model setting that does not reach the hook, and why."""

    path: str
    reason: str
    #: The issue that will make it hookable, or None when it is not planned.
    issue: int | None = None


@dataclass(frozen=True)
class ModelFeature:
    """A model call that no configuration setting selects."""

    #: A stable identifier, for this inventory and its consumers.
    key: str
    #: The feature, as the hook guide names it.
    name: str
    #: For a hookable feature, how the hook is chosen; otherwise why it cannot be.
    detail: str
    issue: int | None = None


@dataclass(frozen=True)
class ModelClientSite:
    """One place that builds a model client, and what it serves."""

    #: Repository-relative path of the module.
    path: str
    #: Dotted name of the enclosing function or class (``<module>`` at top level).
    qualname: str
    #: What is built: ``BedrockClient``, ``BedrockModel``, ``LambdaHookModel``,
    #: ``create_strands_bedrock_model``, or ``client:<boto3 service>``.
    builds: str
    #: How many times that is built there.
    count: int
    #: Keys of :data:`HOOKABLE_SETTINGS`, :data:`UNCOVERED_MODEL_SETTINGS`,
    #: :data:`HOOKABLE_FEATURES` or :data:`UNCOVERED_MODEL_FEATURES` this site's
    #: calls serve, or ``"route:<what>"`` for the shared client's own internals.
    serves: tuple[str, ...] = field(default_factory=tuple)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

_SETTINGS: tuple[HookableSetting, ...] = (
    HookableSetting(
        "ocr.model_id",
        "ocr.model_lambda_hook_arn",
        "OCR",
        ("OCR",),
        note=(
            "With ocr.backend 'bedrock'. The 'bda' backend is Bedrock Data "
            "Automation and cannot use a hook (bda_ocr_backend); Textract calls "
            "no model."
        ),
    ),
    HookableSetting(
        "classification.combined.llm.model",
        "classification.combined.llm.model_lambda_hook_arn",
        "Classification (combined)",
        ("Classification",),
    ),
    HookableSetting(
        "classification.split_then_classify.splitting.llm.model",
        "classification.split_then_classify.splitting.llm.model_lambda_hook_arn",
        "Classification (splitting)",
        ("Splitting",),
    ),
    HookableSetting(
        "classification.split_then_classify.section_classification.llm.model",
        "classification.split_then_classify.section_classification.llm."
        "model_lambda_hook_arn",
        "Classification (section classification)",
        ("SectionClassification",),
    ),
    HookableSetting(
        "extraction.model",
        "extraction.model_lambda_hook_arn",
        "Extraction",
        ("Extraction",),
        note=(
            "Simple mode sends one protocolVersion 1 request per call; agentic "
            "extraction (extraction.mode advanced) sends each turn of its Strands "
            "agent as a protocolVersion 2 'converse' request with its tools "
            "(LambdaHookModel)."
        ),
    ),
    HookableSetting(
        "extraction.validation.escalation_model",
        "extraction.model_lambda_hook_arn",
        "Extraction (validation escalation)",
        ("ExtractionEscalation",),
        note=(
            "Set it to LambdaHook, or leave it empty to escalate on "
            "extraction.model; either way the call reads "
            "extraction.model_lambda_hook_arn. A Bedrock model id here is called "
            "on Bedrock."
        ),
    ),
    HookableSetting(
        "extraction.agentic.correction_pass.model_id",
        "extraction.model_lambda_hook_arn",
        "Extraction (correction pass)",
        ("ExtractionCorrection",),
        note=(
            "The opt-in correction pass after a sharded section's merge runs the "
            "agentic extraction agent once more. Set it to LambdaHook, or leave it "
            "empty to use extraction.model; either way a LambdaHook agent reads "
            "extraction.model_lambda_hook_arn. A Bedrock model id here is called "
            "on Bedrock."
        ),
    ),
    HookableSetting(
        "extraction.confidence.model",
        "extraction.confidence.model_lambda_hook_arn",
        "Assessment",
        ("Assessment",),
    ),
    HookableSetting(
        "extraction.confidence.escalation_model",
        "extraction.confidence.model_lambda_hook_arn",
        "Assessment (escalation)",
        ("Assessment",),
        note=(
            "Set it to LambdaHook to escalate through "
            "extraction.confidence.model_lambda_hook_arn. Empty means no "
            "escalation; a Bedrock model id here is called on Bedrock."
        ),
    ),
    HookableSetting(
        "summarization.model",
        "summarization.model_lambda_hook_arn",
        "Summarization",
        ("Summarization",),
    ),
    HookableSetting(
        "chat.model",
        "chat.model_lambda_hook_arn",
        "Chat with Document",
        ("ChatWithDocument",),
        note=(
            "The reply arrives in one piece rather than streamed. While the "
            "profile uses the hook, a model chosen in the chat panel is ignored. "
            "summarization.model does not select the chat hook: a merged profile "
            "always carries a chat.model, from the shipped defaults."
        ),
    ),
    HookableSetting(
        "evaluation.llm_method.model",
        "evaluation.llm_method.model_lambda_hook_arn",
        "Evaluation (LLM method)",
        ("Evaluation",),
    ),
    HookableSetting(
        "rule_validation.fact_extraction.model",
        "rule_validation.fact_extraction.model_lambda_hook_arn",
        "Rule validation (fact extraction)",
        ("RuleValidation", "Z3ValueExtraction"),
    ),
    HookableSetting(
        "rule_validation.rule_validation_orchestrator.model",
        "rule_validation.rule_validation_orchestrator.model_lambda_hook_arn",
        "Rule validation (summarization)",
        ("RuleValidation",),
    ),
    HookableSetting(
        "rule_validation.z3_rule_translator.model",
        "rule_validation.z3_rule_translator.model_lambda_hook_arn",
        "Z3 rule generation",
        ("Z3RuleTranslation",),
    ),
    HookableSetting(
        "rule_validation.z3_value_extraction.model",
        "rule_validation.z3_value_extraction.model_lambda_hook_arn",
        "Z3 value extraction (notebook or standalone)",
        ("Z3ValueExtraction",),
    ),
    HookableSetting(
        "discovery.without_ground_truth.model_id",
        "discovery.without_ground_truth.model_lambda_hook_arn",
        "Class discovery",
        ("ClassesDiscovery",),
    ),
    HookableSetting(
        "discovery.with_ground_truth.model_id",
        "discovery.with_ground_truth.model_lambda_hook_arn",
        "Class discovery (with ground truth)",
        ("ClassesDiscoveryWithGroundTruth",),
    ),
    HookableSetting(
        "discovery.auto_split.model_id",
        "discovery.auto_split.model_lambda_hook_arn",
        "Auto-split",
        ("AutoDetectSections",),
    ),
    HookableSetting(
        "discovery.rules.model",
        "discovery.rules.model_lambda_hook_arn",
        "Policy discovery",
        ("RulesDiscovery",),
        note=(
            "With discovery.rules.agentic.enabled, each turn of the agent is a "
            "protocolVersion 2 'converse' request to the same hook."
        ),
    ),
    HookableSetting(
        "classification.split_then_classify.section_classification.embeddings.model",
        "classification.split_then_classify.section_classification.embeddings."
        "model_lambda_hook_arn",
        "Classification (section embeddings)",
        ("SectionClassification",),
        note=(
            "An 'embed' request (protocolVersion 2), with method: embeddings. The "
            "LLM fallback for a low-confidence section reads "
            "section_classification.llm's own model and hook."
        ),
    ),
    HookableSetting(
        "evaluation.semantic_method.model_id",
        "evaluation.semantic_method.model_lambda_hook_arn",
        "Evaluation (SEMANTIC method)",
        ("Evaluation",),
        note=(
            "An 'embed' request (protocolVersion 2) per distinct value a SEMANTIC "
            "field compares. Laid under each SEMANTIC field's method config, so a "
            "field's own model_id wins."
        ),
    ),
    HookableSetting(
        "discovery.multi_document.embedding_model_id",
        "discovery.multi_document.model_lambda_hook_arn",
        "Multi-document discovery (embeddings)",
        ("discovery/embedding",),
        note=(
            "An 'embed' request (protocolVersion 2) per document. The reflection "
            "report would read the same hook field when analysis_model_id is "
            "LambdaHook, but that value is refused (multi_doc_analysis_hook_refusal), "
            "so a job started through startMultiDocDiscovery sends only embed "
            "requests; the reflection's hook branch remains for a profile stored or "
            "written past those checks."
        ),
    ),
)

#: Every model setting that reaches the hook, keyed by its dotted path.
HOOKABLE_SETTINGS: dict[str, HookableSetting] = {s.path: s for s in _SETTINGS}

#: Class-schema keys that name a model for one class, in place of a setting. Each
#: follows the overridden setting's hook when set to ``LambdaHook``; a Bedrock
#: model id there is called on Bedrock even when the setting itself is
#: ``LambdaHook``.
HOOKABLE_SCHEMA_KEYS: dict[str, SchemaModelKey] = {
    k.key: k
    for k in (
        SchemaModelKey("x-aws-idp-extraction-model", "extraction.model"),
        SchemaModelKey(
            "x-aws-idp-extraction-escalation-model",
            "extraction.validation.escalation_model",
        ),
        SchemaModelKey(
            "x-aws-idp-confidence-escalation-model",
            "extraction.confidence.escalation_model",
        ),
        SchemaModelKey(
            "x-aws-idp-evaluation-method-config.model",
            "evaluation.llm_method.model",
            note=(
                "On a property judged by the LLM method; the Stickler mapper lays "
                "the method config over evaluation.llm_method, so the call reads "
                "evaluation.llm_method.model_lambda_hook_arn unless the method "
                "config sets its own model_lambda_hook_arn."
            ),
        ),
        SchemaModelKey(
            "x-aws-idp-evaluation-method-config.model_id",
            "evaluation.semantic_method.model_id",
            note=(
                "On a property compared by the SEMANTIC method; the Stickler mapper "
                "lays evaluation.semantic_method under the method config, so the "
                "call reads evaluation.semantic_method.model_lambda_hook_arn unless "
                "the method config sets its own model_lambda_hook_arn."
            ),
        ),
    )
}

#: ``x-aws-idp-*`` keys whose name says "model" but that name no model call, each
#: with what it does name.
SCHEMA_KEYS_NOT_A_MODEL_CALL: dict[str, str] = {
    "x-aws-idp-evaluation-model-name": (
        "the name of the Stickler model class the evaluator builds for a "
        "document class, not a Bedrock model"
    ),
    "x-aws-idp-decision-model-description": (
        "a class's text for the decision-model section labeler's choice "
        "criterion, not a model; the decision model it is sent to is named by "
        "section_classification.decision_model"
    ),
}

_AGENT_REASON = (
    "a Strands agent built with create_strands_bedrock_model, which calls Bedrock; "
    "only agentic extraction and agentic policy discovery use the LambdaHook model "
    "provider (LambdaHookModel) so far"
)
_REVIEW_AGENT_REASON = (
    "deprecated and ignored: no review agent is run, so this setting names no "
    "model call"
)
_EXTERNAL_MODEL_REASON = (
    "an external model behind its own endpoint (backend 'lambda' invokes a "
    "GENAIIDP- function directly), not a Bedrock model call, so there is nothing "
    "to send to the hook"
)

#: Every model setting that does not reach the hook, keyed by its dotted path.
#: Each entry is what lets that setting pass test_lambda_hook_coverage.py without
#: a hook path, so each carries its own reason.
UNCOVERED_MODEL_SETTINGS: dict[str, UncoveredModelSetting] = {
    s.path: s
    for s in (
        UncoveredModelSetting(
            "discovery.multi_document.analysis_model_id",
            "the per-cluster analysis agent reads this setting and is "
            + _AGENT_REASON
            + "; the setting therefore cannot be LambdaHook "
            "(multi_doc_analysis_hook_refusal), so a job started through "
            "startMultiDocDiscovery keeps the reflection report, the one call here "
            "that could take the hook, off it; the reflection's hook branch remains "
            "for a profile stored or written past those checks",
        ),
        UncoveredModelSetting(
            "extraction.agentic.review_agent_model", _REVIEW_AGENT_REASON
        ),
        UncoveredModelSetting(
            "discovery.rules.agentic.review_agent_model", _REVIEW_AGENT_REASON
        ),
        UncoveredModelSetting("agents.chat_companion.model_id", _AGENT_REASON),
        UncoveredModelSetting("agents.error_analyzer.model_id", _AGENT_REASON),
        UncoveredModelSetting(
            "classification.split_then_classify.splitting.boundary_model",
            _EXTERNAL_MODEL_REASON,
        ),
        UncoveredModelSetting(
            "classification.split_then_classify.section_classification.decision_model",
            _EXTERNAL_MODEL_REASON,
        ),
        UncoveredModelSetting(
            "extraction.confidence.decision_model", _EXTERNAL_MODEL_REASON
        ),
    )
}

# ---------------------------------------------------------------------------
# Model calls no setting selects
# ---------------------------------------------------------------------------

_HOOKABLE_FEATURES: tuple[ModelFeature, ...] = (
    ModelFeature(
        "bootstrap",
        "idp-cli bootstrap and SDK config.bootstrap (catalog matching and schema "
        "authoring)",
        "--model-lambda-hook-arn on the CLI, model_lambda_hook_arn in the SDK",
    ),
    ModelFeature(
        "multi_document_reflection",
        "Multi-document discovery reflection report",
        "discovery.multi_document.model_lambda_hook_arn, used when "
        "discovery.multi_document.analysis_model_id is LambdaHook",
    ),
)

#: Hookable model calls that no configuration setting selects.
HOOKABLE_FEATURES: dict[str, ModelFeature] = {f.key: f for f in _HOOKABLE_FEATURES}

#: Model calls that no configuration setting selects and that do not reach the
#: hook, keyed by ``ModelFeature.key``.
UNCOVERED_MODEL_FEATURES: dict[str, ModelFeature] = {
    f.key: f
    for f in (
        ModelFeature(
            "quick_start_agent",
            "Web UI Quick Start",
            "a Strands agent with tools and no model setting; " + _AGENT_REASON,
        ),
        ModelFeature(
            "sample_calculator_agent",
            "Agent companion chat's sample calculator agent",
            "a Strands agent on the fixed default agent model id, which no setting "
            "selects; " + _AGENT_REASON,
        ),
        ModelFeature(
            "workflow_agent_steps",
            "Workflow agent steps",
            "the model comes from the WORKFLOWS_AGENT_MODEL_ID stack setting, which "
            "has no hook ARN beside it",
        ),
        ModelFeature(
            "sdk_local_discovery",
            "Local class discovery and auto-split (SDK and CLI local mode)",
            "reads only the shipped defaults and an optional model id, and takes no "
            "hook ARN; run discovery against a stack to use the hook",
        ),
        ModelFeature(
            "synthetic_test_set",
            "Synthetic test-set generation in idp-cli bootstrap",
            "the generator calls Bedrock through its own clients; with "
            "--model-lambda-hook-arn the profile is created and generation is skipped",
        ),
        ModelFeature(
            "knowledge_base_query",
            "Knowledge Base query",
            "Bedrock Knowledge Bases retrieve_and_generate is a managed retrieval "
            "service that calls its model itself; there is no request to hand to a hook",
        ),
        ModelFeature(
            "blueprint_mode",
            "Blueprint mode (Bedrock Data Automation, Textract Insights)",
            "a managed blueprint service runs OCR, classification and extraction "
            "itself; there is no model request to hand to a hook",
        ),
        ModelFeature(
            "bda_ocr_backend",
            "Bedrock Data Automation OCR backend (ocr.backend bda)",
            "Bedrock Data Automation is a managed service that runs its own models "
            "on the document; there is no model request to hand to a hook",
        ),
        ModelFeature(
            "sagemaker_classifier",
            "SageMaker classification backend",
            "calls a SageMaker endpoint the deployment owns, named by "
            "SAGEMAKER_ENDPOINT_NAME, not Bedrock",
        ),
        ModelFeature(
            "section_vectors",
            "Section search embeddings (classification.section_vectors, #2176)",
            "the stack pins one embedding model for its section vector index, "
            "because vectors from different models cannot be compared; no "
            "profile setting chooses the model, so there is no hook ARN to send "
            "the call to",
        ),
        ModelFeature(
            "feature_platform_extensions",
            "Feature-platform extensions that call a model (PII anonymizer, data "
            "generator)",
            "separately deployed extensions with their own bedrock-runtime clients "
            "and no hook setting",
        ),
    )
}

# ---------------------------------------------------------------------------
# Where model clients are built
# ---------------------------------------------------------------------------

_C = "lib/idp_common_pkg/idp_common"
_AGENTS = f"{_C}/agents"
_CLASSIFY = (
    "classification.combined.llm.model",
    "classification.split_then_classify.splitting.llm.model",
    "classification.split_then_classify.section_classification.llm.model",
)

#: Every model-client construction in the scanned trees. ``bedrock/client.py``'s
#: module-level ``default_client`` is the shared client most pipeline steps call
#: through ``idp_common.bedrock.invoke_model``; the settings those calls read are
#: what :data:`HOOKABLE_SETTINGS` and :data:`UNCOVERED_MODEL_SETTINGS` account for.
MODEL_CLIENT_SITES: tuple[ModelClientSite, ...] = (
    ModelClientSite(
        f"{_C}/bedrock/client.py",
        "<module>",
        "BedrockClient",
        1,
        (
            "ocr.model_id",
            *_CLASSIFY,
            "extraction.model",
            "extraction.validation.escalation_model",
            "extraction.confidence.model",
            "extraction.confidence.escalation_model",
            "summarization.model",
            "evaluation.llm_method.model",
            "rule_validation.fact_extraction.model",
            "rule_validation.rule_validation_orchestrator.model",
            "rule_validation.z3_value_extraction.model",
        ),
    ),
    ModelClientSite(
        f"{_C}/bedrock/client.py",
        "BedrockClient.client",
        "client:bedrock-runtime",
        1,
        ("route:BedrockClient",),
    ),
    ModelClientSite(
        f"{_C}/agents/common/strands_bedrock_model.py",
        "create_strands_bedrock_model",
        "BedrockModel",
        1,
        # Refused while the active profile is hook-only; every Strands agent but
        # agentic extraction builds its model here
        # (scripts/tests/test_strands_agents_hook_only.py).
        ("route:create_strands_bedrock_model",),
    ),
    *(
        ModelClientSite(
            f"{_AGENTS}/{name}/agent.py",
            f"create_{name}_agent",
            "create_strands_bedrock_model",
            1,
            ("agents.chat_companion.model_id",),
        )
        for name in (
            "analytics",
            "code_intelligence",
            "external_mcp",
            "orchestrator",
        )
    ),
    ModelClientSite(
        f"{_AGENTS}/sample_calculator/agent.py",
        "create_sample_calculator_agent",
        "create_strands_bedrock_model",
        1,
        ("sample_calculator_agent",),
    ),
    ModelClientSite(
        f"{_AGENTS}/error_analyzer/agent.py",
        "create_error_analyzer_agent",
        "create_strands_bedrock_model",
        1,
        ("agents.error_analyzer.model_id",),
    ),
    ModelClientSite(
        f"{_AGENTS}/quick_start/agent.py",
        "create_quick_start_agent",
        "create_strands_bedrock_model",
        1,
        ("quick_start_agent",),
    ),
    ModelClientSite(
        f"{_C}/classification/embeddings_labeler.py",
        "EmbeddingSectionLabeler.client",
        "BedrockClient",
        1,
        ("classification.split_then_classify.section_classification.embeddings.model",),
    ),
    ModelClientSite(
        f"{_C}/section_vectors/__init__.py",
        "SectionEmbedder.bedrock",
        "BedrockClient",
        1,
        ("section_vectors",),
    ),
    ModelClientSite(
        f"{_C}/classification/service.py",
        "ClassificationService.__init__",
        "client:sagemaker-runtime",
        1,
        ("sagemaker_classifier",),
    ),
    ModelClientSite(
        f"{_C}/discovery/classes_discovery.py",
        "ClassesDiscovery.__init__",
        "BedrockClient",
        1,
        (
            "discovery.without_ground_truth.model_id",
            "discovery.with_ground_truth.model_id",
            "discovery.auto_split.model_id",
        ),
    ),
    ModelClientSite(
        f"{_C}/discovery/discovery_agent.py",
        "DiscoveryAgent._create_agent",
        "create_strands_bedrock_model",
        1,
        ("discovery.multi_document.analysis_model_id",),
    ),
    ModelClientSite(
        f"{_C}/discovery/discovery_agent.py",
        "DiscoveryAgent.reflect",
        "BedrockClient",
        1,
        ("multi_document_reflection",),
    ),
    ModelClientSite(
        f"{_C}/discovery/multi_document_discovery.py",
        "MultiDocumentDiscovery.__init__",
        "BedrockClient",
        1,
        (
            "discovery.multi_document.embedding_model_id",
            "discovery.multi_document.analysis_model_id",
            "multi_document_reflection",
        ),
    ),
    ModelClientSite(
        f"{_C}/discovery/rules_discovery.py",
        "RulesDiscovery.__init__",
        "BedrockClient",
        1,
        ("discovery.rules.model",),
    ),
    ModelClientSite(
        f"{_C}/evaluation/stickler_backend/comparators.py",
        "_get_embedding_client",
        "BedrockClient",
        1,
        ("evaluation.semantic_method.model_id",),
    ),
    ModelClientSite(
        f"{_C}/agents/common/lambda_hook_model.py",
        "LambdaHookConverseClient.__init__",
        "BedrockClient",
        1,
        # Built only to reach its hook ladder (invoke_lambda_hook_converse); it
        # calls no Bedrock model.
        (
            "extraction.model",
            "extraction.validation.escalation_model",
            "discovery.rules.model",
        ),
    ),
    ModelClientSite(
        f"{_C}/extraction/agentic_idp.py",
        "_lambda_hook_agent_model",
        "LambdaHookModel",
        1,
        (
            "extraction.model",
            "extraction.validation.escalation_model",
            "extraction.agentic.correction_pass.model_id",
            "discovery.rules.model",
        ),
    ),
    ModelClientSite(
        f"{_C}/extraction/agentic_idp.py",
        "structured_output_async",
        "BedrockModel",
        1,
        # The Bedrock route of the agentic agent: a Bedrock model id in these.
        # Refused when the profile is hook-only (hook_only.
        # refuse_direct_agent_model_for_hook_only_profile, #2739).
        (
            "extraction.model",
            "extraction.validation.escalation_model",
            "extraction.agentic.correction_pass.model_id",
            "discovery.rules.model",
        ),
    ),
    ModelClientSite(
        f"{_C}/rule_validation/z3/rule_translator.py",
        "RuleTranslator.__init__",
        "client:bedrock-runtime",
        1,
        (
            "rule_validation.z3_rule_translator.model",
            "rule_validation.z3_value_extraction.model",
        ),
    ),
    ModelClientSite(
        f"{_C}/rule_validation/z3/rule_translator.py",
        "RuleTranslator._bedrock_client_for_hook",
        "BedrockClient",
        1,
        (
            "rule_validation.z3_rule_translator.model",
            "rule_validation.z3_value_extraction.model",
        ),
    ),
    ModelClientSite(
        f"{_C}/synthesis/catalog.py",
        "match_catalog",
        "BedrockClient",
        1,
        ("bootstrap",),
    ),
    ModelClientSite(
        f"{_C}/synthesis/schema_author.py",
        "author_class_schema",
        "BedrockClient",
        1,
        ("bootstrap",),
    ),
    ModelClientSite(
        "lib/idp_sdk/idp_sdk/operations/discovery.py",
        "DiscoveryOperation._auto_detect_local",
        "BedrockClient",
        1,
        ("sdk_local_discovery",),
    ),
    ModelClientSite(
        "lib/idp_sdk/idp_sdk/operations/discovery.py",
        "DiscoveryOperation._run_local",
        "BedrockClient",
        1,
        ("sdk_local_discovery",),
    ),
    ModelClientSite(
        f"{_C}/blueprints/runtime.py",
        "BlueprintRuntime.__init__",
        "client:bedrock-data-automation-runtime",
        1,
        ("blueprint_mode",),
    ),
    ModelClientSite(
        f"{_C}/ocr/service.py",
        "OcrService.__init__",
        "client:bedrock-data-automation-runtime",
        1,
        ("bda_ocr_backend",),
    ),
    ModelClientSite(
        "patterns/unified/src/bda_processresults_function/index.py",
        "handler",
        "client:bedrock-data-automation-runtime",
        1,
        ("blueprint_mode",),
    ),
    ModelClientSite(
        "nested/api-resolvers/src/lambda/query_knowledgebase_resolver/index.py",
        "<module>",
        "client:bedrock-agent-runtime",
        1,
        ("knowledge_base_query",),
    ),
    ModelClientSite(
        "nested/workflows/src/workflow_steps/index.py",
        "_agents",
        "BedrockClient",
        1,
        ("workflow_agent_steps",),
    ),
    ModelClientSite(
        "src/lambda/chat_stream_processor/vendored/chat_with_document_processor.py",
        "_get_bedrock_runtime",
        "client:bedrock-runtime",
        1,
        ("chat.model",),
    ),
    ModelClientSite(
        "src/lambda/chat_with_document_processor/index.py",
        "_get_bedrock_runtime",
        "client:bedrock-runtime",
        1,
        ("chat.model",),
    ),
    ModelClientSite(
        "src/lambda/multi_doc_discovery/analyze_handler.py",
        "_load_cluster_images",
        "BedrockClient",
        1,
        # Built only to reach EmbeddingService's PDF-render and image-compress
        # helpers; nothing here calls a model.
        ("route:no model call (image helpers only)",),
    ),
    ModelClientSite(
        "src/lambda/multi_doc_discovery/analyze_handler.py",
        "handler",
        "BedrockClient",
        1,
        ("discovery.multi_document.analysis_model_id",),
    ),
    ModelClientSite(
        "src/lambda/multi_doc_discovery/embed_handler.py",
        "handler",
        "BedrockClient",
        1,
        ("discovery.multi_document.embedding_model_id",),
    ),
    ModelClientSite(
        "src/lambda/multi_doc_discovery/save_handler.py",
        "handler",
        "BedrockClient",
        1,
        ("multi_document_reflection",),
    ),
    ModelClientSite(
        "feature-platform/idp-data-generator/feature-api/handler.py",
        "<module>",
        "client:bedrock-runtime",
        1,
        ("feature_platform_extensions",),
    ),
    ModelClientSite(
        "feature-platform/pii-anonymizer/hook/handler.py",
        "<module>",
        "client:bedrock-runtime",
        1,
        ("feature_platform_extensions",),
    ),
    ModelClientSite(
        "feature-platform/pii-anonymizer/tokenizer/handler.py",
        "<module>",
        "client:bedrock-runtime",
        1,
        ("feature_platform_extensions",),
    ),
)


def _get(config: Any, path: str) -> Any:
    """The value at ``path`` in an ``IDPConfig`` or a plain dict, or None."""
    value = config
    for part in path.split("."):
        if value is None:
            return None
        if isinstance(value, dict):
            value = value.get(part)
        else:
            value = getattr(value, part, None)
    return value


#: The setting whose value cannot be ``LambdaHook`` (#2778), and the refusal.
MULTI_DOC_ANALYSIS_MODEL_SETTING = "discovery.multi_document.analysis_model_id"
MULTI_DOC_ANALYSIS_HOOK_MESSAGE = (
    f"{MULTI_DOC_ANALYSIS_MODEL_SETTING} cannot be {LAMBDA_HOOK_MODEL}: the "
    "multi-document discovery cluster analysis agent calls Bedrock and has no "
    f"{LAMBDA_HOOK_MODEL} path, so every cluster analysis would fail. Choose a "
    "Bedrock model for it. The embedding model "
    f"(discovery.multi_document.embedding_model_id) can be {LAMBDA_HOOK_MODEL}."
)


def multi_doc_analysis_hook_refusal(config: Any) -> str | None:
    """The refusal when ``config`` sets the multi-document analysis model to the hook.

    ``config`` is an ``IDPConfig``, its dict form, or a partial dict such as the
    delta a save carries. The per-cluster analysis agent is a Strands agent built
    with ``create_strands_bedrock_model``, so ``LambdaHook`` there is sent to
    Bedrock as a model id and fails (see this setting's entry in
    ``UNCOVERED_MODEL_SETTINGS``). None when the value is anything else.
    """
    if _get(config, MULTI_DOC_ANALYSIS_MODEL_SETTING) == LAMBDA_HOOK_MODEL:
        return MULTI_DOC_ANALYSIS_HOOK_MESSAGE
    return None


def profile_uses_lambda_hook(config: Any) -> bool:
    """Whether any hookable setting or class-schema key of ``config`` is ``LambdaHook``.

    ``config`` is an ``IDPConfig`` or its dict form. A profile that sends any call
    to the hook is treated as one where direct model calls may be denied, so a
    failed direct call is reported as an error rather than degraded to a score or
    a fallback (see the evaluation comparators).
    """
    if config is None:
        return False
    if any(_get(config, path) == LAMBDA_HOOK_MODEL for path in HOOKABLE_SETTINGS):
        return True
    # The multi-document reflection report is hookable through this setting,
    # although the setting as a whole is not (its analysis agent is a Strands
    # agent).
    if _get(config, "discovery.multi_document.analysis_model_id") == LAMBDA_HOOK_MODEL:
        return True
    classes = _get(config, "classes") or []
    return any(_schema_uses_lambda_hook(schema) for schema in classes)


def _schema_uses_lambda_hook(node: Any) -> bool:
    """Whether any node of a class schema sets a hookable schema key to the hook."""
    if isinstance(node, list):
        return any(_schema_uses_lambda_hook(item) for item in node)
    if not isinstance(node, dict):
        return False
    for key in HOOKABLE_SCHEMA_KEYS:
        container, _, member = key.partition(".")
        value = node.get(container)
        if member:
            value = value.get(member) if isinstance(value, dict) else None
        if value == LAMBDA_HOOK_MODEL:
            return True
    return any(_schema_uses_lambda_hook(value) for value in node.values())


def coverage_as_dict() -> dict[str, Any]:
    """The whole inventory as JSON-serialisable data."""
    return {
        "hookable_settings": {k: asdict(v) for k, v in HOOKABLE_SETTINGS.items()},
        "uncovered_model_settings": {
            k: asdict(v) for k, v in UNCOVERED_MODEL_SETTINGS.items()
        },
        "hookable_schema_keys": {k: asdict(v) for k, v in HOOKABLE_SCHEMA_KEYS.items()},
        "schema_keys_not_a_model_call": dict(SCHEMA_KEYS_NOT_A_MODEL_CALL),
        "hookable_features": {k: asdict(v) for k, v in HOOKABLE_FEATURES.items()},
        "uncovered_model_features": {
            k: asdict(v) for k, v in UNCOVERED_MODEL_FEATURES.items()
        },
        "model_client_sites": [asdict(s) for s in MODEL_CLIENT_SITES],
    }
