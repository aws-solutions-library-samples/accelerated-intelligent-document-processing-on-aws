# Pipeline Mode Threat Analysis

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 3.6 |
| **Last Updated** | 2026-12-25 |
| **Applies to release** | v0.7.1 |
| **Classification** | Internal |
| **Processing Mode** | Pipeline (`use_aws_blueprints: false`; `use_bda` is read as it) |

> Confidence and bounding-box geometry are configured as **outputs of
> extraction** under `extraction.confidence`: `mode: separate` (the system
> default) runs the Assessment step after extraction, `mode: integrated` produces
> confidence inside the extraction call and the Assessment step auto-skips, and
> `mode: off` disables it. Under `separate`, confidence may come from a
> customer-deployed **decision model** instead of an LLM
> (`confidence.method: decision_model`), and split-then-classify section
> classification may use one too (`section_classification.method:
> decision_model`) — see [Lambda Hooks](../feature-threats/lambda-hooks.md),
> HOOK.T08–HOOK.T10. OCR may be backed by Textract, a Bedrock model
> (`ocr.backend: bedrock`), BDA-as-OCR (`bda`) or, since v0.7.0, Amazon Textract
> Insights (`textract-insights`), or turned off (`none`). Models may be Anthropic,
> Nova, **or OpenAI GPT-5.x** via `bedrock-mantle` — see **PM.T08** — and the model
> ID chosen also decides where inference runs and under which account terms
> (**PM.T11**). Most model calls, including agentic extraction, evaluation, rule
> validation, discovery, embeddings and Chat with Document, can instead go to a
> customer `GENAIIDP-` Lambda (`model: LambdaHook`), and a profile with
> `model_routing.require_lambda_hook: true` must route every call it can make that
> way (see [Lambda Hooks](../feature-threats/lambda-hooks.md)).

## 1. Overview

Pipeline mode is the default processing mode. It uses Amazon Textract (or Bedrock LLM OCR, BDA-as-OCR or Textract Insights) for OCR and Amazon Bedrock foundation models (Claude, Nova, or OpenAI GPT-5.x) for classification and extraction — with per-field confidence and geometry produced inside extraction — plus summarization. This mode provides maximum configurability with separate prompts and model selection for each processing stage.

## 2. Architecture Components

```mermaid
flowchart TD
    subgraph Pipeline Mode
        OCR[OCR Lambda] --> Textract[Amazon Textract, Bedrock LLM OCR,<br/>BDA or Textract Insights standard output]
        OCR --> S3OCR[S3: OCR Output + pageData.json]

        Class[Classification Lambda] --> BedrockC[Model: Classification]
        Class --> S3Class[S3: Classification Output]

        Extract[Extraction Lambda] --> BedrockE[Model: Extraction + integrated confidence]
        Extract --> Ground[Geometry grounding vs pageData.json]
        Extract --> S3Extract[S3: Extraction Output + explainability_info]

        Assess["Assessment Lambda<br/>(only when confidence.mode: separate;<br/>auto-skips under integrated)"] -.-> BedrockA[Model: Confidence]
    end

    S3OCR --> Class
    S3Class --> Extract
    S3Extract -.-> Assess
```

### 2.1 Processing Steps

| Step | Lambda | AWS Service | Input | Output |
|------|--------|-------------|-------|--------|
| **OCR** | OCR Lambda | Amazon Textract (`TABLES`, `LAYOUT` and `SIGNATURES` by default), a Bedrock model, **or** the standard output of a stack-scoped Bedrock Data Automation or Amazon Textract Insights project | S3 document URI | Text, layout, tables, word-level confidence + geometry |
| **Classification** | Classification Lambda | Bedrock (Claude/Nova) or `bedrock-mantle` (GPT-5.x); for split-then-classify sections, optionally a `GENAIIDP-` decision model Lambda | OCR text and/or page images + class definitions | Document type + confidence |
| **Extraction** | Extraction Lambda | Bedrock (Claude/Nova, streamed) or `bedrock-mantle` (GPT-5.x), or a `GENAIIDP-` LambdaHook (agentic extraction as Converse protocol version 2) | OCR text and page images + extraction schema | Structured JSON + **per-field confidence + bounding boxes** |
| **Assessment** *(conditional)* | Assessment Lambda | Bedrock (Claude/Nova), or a `GENAIIDP-` decision model Lambda under `confidence.method: decision_model` | Extracted data | Per-field confidence — **only** under `confidence.mode: separate` |

> **Sharded extraction.** Advanced (agentic) extraction shards large documents
> across a Step Functions **Distributed Map**; each shard persists idempotently
> to S3, and confidence assessment + geometry grounding run **inside** each
> shard before a merge step reconciles row counts. Shard/batch sizes are derived
> from the model's context/output window minus `extraction.context_buffer`, and
> held under the window less the prompt and the page images priced by each model
> family's rule. A section whose OCR text is within
> `extraction.agentic.single_agent_token_limit` (and within the page rules) goes
> to one agent instead of being sharded, and the opt-in
> `extraction.agentic.correction_pass` adds one more agent over a sharded
> section's merged result. Relevant to PM.T04 (cross-step poisoning) since shard
> outputs are intermediate S3 state.
>
> **Section loops as child executions.** A document of more than 30 sections runs
> its extraction-and-assessment loop and its policy rule validation loop as
> Distributed Maps (`ProcessSectionsDistributed`,
> `ValidatePolicyRulesBySectionDistributed`), each section a child execution of
> the same state machine with its own history; the section results are written to
> the working bucket's `map_results/` prefix and read back by the assemble step,
> so they too are intermediate S3 state (PM.T04). One failed section fails the
> document, as on the inline loops a smaller document still runs.

### 2.2 Configurable Elements

Each step is independently configurable via the YAML configuration:
- **Model selection**: Different models per step, including **cross-vendor** choices (Anthropic / Nova / OpenAI GPT-5.x) — see PM.T08
- **Custom prompts**: Full control over system and user prompts. `{# ... #}` comments in a prompt template are kept where the configuration is stored and edited and are removed when the runtime loads its configuration (`idp_common/prompt_comments.py`), before any value is substituted, so comment text never reaches a model and document text containing `{#` is never altered
- **Decision models**: section classification and extraction confidence can each be answered by a customer-deployed `GENAIIDP-` Lambda over the System One contract instead of an LLM — see HOOK.T08–HOOK.T10
- **Extraction schemas**: JSON Schema-based field definitions with types, descriptions, validation rules
- **Classification definitions**: Document type names, descriptions, few-shot examples
- **Confidence & geometry**: `confidence.mode` (`integrated`/`separate`/`off`), `geometry.mode` (`ocr_only` default, `llm`, `llm_grounded`), thresholds and per-field alerts
- **Few-shot examples**: example images read from the stack's Configuration bucket only (PM.T07)
- **Section vectors**: with the `SectionVectorSearch` stack parameter set to `ENABLED` and `classification.section_vectors.enabled` on a profile, classification sends each section's first page images to Cohere Embed v4 on Bedrock and stores the embedding in the stack's S3 Vectors index (PM.T08)
- **Packet schema enforcement**: `packet.schema_enforcement` (`none`, `tool`, `native`) on the combined packet call and the splitting call (PM.T03)
- **Document name and page-content patterns**: regular expressions on classes, policy classes and page types, checked when a profile is saved (PM.T05, PM.T06)
- **Reasoning effort**: `reasoning_effort` for effort-capable models (extraction defaults to `low`)
- **Model routing**: `model: LambdaHook` with a `model_lambda_hook_arn` per step, and `model_routing.require_lambda_hook` to make a profile hook-only — see [Lambda Hooks](../feature-threats/lambda-hooks.md)
- **Bedrock OCR checks**: `ocr.degenerate_page` limits for runaway pages (PM.T02)

## 3. Pipeline-Specific Threats

### PM.T01: Prompt Injection via Document Content

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PM.T01 |
| **Category** | STRIDE: Tampering, Elevation of Privilege |
| **Description** | Adversarial content embedded in documents (text, metadata, hidden layers) could manipulate Bedrock model behavior during classification, extraction, or assessment |
| **Attack Vector** | Upload document containing prompt injection payloads in visible or hidden text |
| **Impact** | Misclassification, incorrect extraction, bypassed assessment criteria, data exfiltration via model output |
| **Likelihood** | High |
| **Severity** | High |
| **Affected Components** | Classification Lambda, Extraction Lambda, Assessment Lambda |
| **Mitigations** | The default prompt templates place document content inside delimiting tags, and prompt comments are removed from the template before document text is substituted, so a document cannot use `{# ... #}` to remove prompt text. Model output is parsed against the extraction schema (PM.T03). An optional Bedrock Guardrail (`BedrockGuardrailId` / `BedrockGuardrailVersion`, passed as `GUARDRAIL_ID_AND_VERSION`) is applied to the model calls of the Extraction function (including agentic extraction), the Advanced-extraction shard runtime, Summarization, rule validation, Chat with Document and discovery. Confidence assessment, when `confidence.mode` is `separate` or `integrated`, gives a second per-field signal that drives thresholds and human review. |
| **Residual risk** | The guardrail is not applied to the Classification, OCR, Assessment or Evaluation functions, or to the configuration resolver's rule translation (an administrator's rule text, not document text), each excluded with its own recorded reason in `GUARDRAIL_ENV_EXEMPT` (`scripts/tests/test_model_call_guardrail.py`), and it is not sent to OpenAI GPT-5.x models on the `bedrock-mantle` Responses route, which logs a warning instead. A step routed to a LambdaHook receives no Bedrock guardrail from the stack; the hook function decides what model it calls and what filtering applies. Document attribute values listed in `classification.prompt_attributes` reach the classification prompt, which no guardrail covers (PM.T10). Prompt injection against an LLM cannot be fully prevented by prompt structure; human review of low-confidence values is the backstop. |
| **Evidence** | `scripts/tests/test_model_call_guardrail.py`; `lib/idp_common_pkg/tests/unit/bedrock/test_guardrail_routes.py::test_agentic_extraction_applies_the_guardrail`; `lib/idp_common_pkg/tests/unit/bedrock/test_guardrail_routes.py::test_the_responses_route_says_when_a_configured_guardrail_is_not_sent`; `lib/idp_common_pkg/tests/unit/test_prompt_comments.py::TestFormatPrompt::test_comments_are_removed_before_substitution`; UNVERIFIED: prompt delimiting and the effectiveness of the guardrail against injection are not tested |

### PM.T02: OCR Manipulation / Adversarial Documents

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PM.T02 |
| **Category** | STRIDE: Tampering |
| **Description** | Specially crafted documents designed to produce incorrect OCR output from Textract, leading to downstream processing errors |
| **Attack Vector** | Documents with adversarial fonts, overlapping text, steganographic content, or layout manipulation |
| **Impact** | Incorrect text extraction leading to misclassification, wrong data extraction, failed validation |
| **Likelihood** | Medium |
| **Severity** | Medium |
| **Affected Components** | OCR Lambda, Amazon Textract, Bedrock LLM OCR (`idp_common/ocr`) |
| **Mitigations** | Document format validation, image quality checks, confidence score thresholds, multi-pass OCR comparison. **Bedrock OCR runaway pages (v0.7.0).** A model used as the OCR engine can repeat one token until its output cap stops it, and such a page reaches classification and extraction as page text. Each Bedrock OCR page is now checked, in time linear in its length, for long whitespace runs, near-empty long pages and loops that ran to the output cap; a degenerate page is read once more with different sampling, and if the second answer is degenerate too its runaway whitespace is collapsed with every other character kept and the document carries an `ocr_page_degenerate` warning. The limits are configurable under `ocr.degenerate_page` |
| **Residual risk** | The runaway-page check detects whitespace and repetition, not content a document was crafted to make the OCR model write; a repaired page keeps every non-whitespace character of the model's answer. With `ocr.mark_handwriting` on (Textract only, off by default), runs of handwritten words are marked `(HANDWRITING)` in the page text the models read. Printed text that reads `(HANDWRITING)` cannot be told apart from the marker in that text, so a field description that prefers printed values relies on the document not imitating it. Stored OCR output is unchanged. Marker removal runs on every page whether or not the option is on, and since v0.6.18 it takes time linear in the page text; before that a page holding a very long run of spaces, such as a model used as the OCR engine can emit, took quadratic time and ran classification past its timeout, failing the document. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/ocr/test_degenerate_page.py::TestDetection::test_detection_is_linear_on_the_runaway_page`; `lib/idp_common_pkg/tests/unit/ocr/test_degenerate_page.py::TestService::test_a_page_degenerate_twice_is_repaired_and_flagged`; `lib/idp_common_pkg/tests/unit/ocr/test_degenerate_page.py::TestRepair::test_runaway_whitespace_collapses_and_keeps_every_character`; UNVERIFIED: format validation, image quality checks and multi-pass comparison are not matched to a test |

### PM.T03: Model Output Manipulation

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PM.T03 |
| **Category** | STRIDE: Tampering, Information Disclosure |
| **Description** | Bedrock model responses could contain unexpected content, hallucinated data, or leak information from training data |
| **Attack Vector** | Crafted prompts or document content that causes model to generate unexpected outputs |
| **Impact** | Incorrect business decisions based on hallucinated data, false confidence scores |
| **Likelihood** | Medium |
| **Severity** | High |
| **Affected Components** | Classification Lambda, Extraction Lambda, Assessment Lambda |
| **Mitigations** | Output schema validation (JSON Schema), confidence thresholds, evaluation against ground truth, human review for high-value documents. For Claude models that support it, including Sonnet 5.6 and Opus 5.6, `extraction.structured_output.enabled` (off by default) sends the class schema so the reply is constrained to JSON matching it; where it does not apply, the section runs without it and the reason is recorded. It constrains the shape of the reply, not its values. On models that refuse a forced tool call (Sonnet 5.5, Opus 5.5, Sonnet 5.6, Opus 5.6) the forced-tool extraction option falls back to the schema in the prompt. **Classification replies (v0.7.0).** A packet classification reply that is not JSON, is not an object holding a `segments` list, or whose every segment is unusable (a required key missing, unreadable or reversed page numbers, a `type` that is not text, no page of the document covered) gets one shared re-prompt per window, and a second unusable reply fails the window; a number too long to read (over 4,300 digits) or nesting too deep is re-prompted the same way, and a segment's page range is read only as far as the pages the call was shown, so a reply naming an enormous end page cannot make parsing take seconds or more. Values taken from a reply are cut in classification log lines (class names, confidences, candidates and page numbers to 40 characters, lists to 20 entries), unreadable page numbers are logged by type only, and a warning about a missing key names key names and never values, so a reply cannot write long or arbitrary text into the logs. **Packet schema enforcement (v0.7.1).** `packet.schema_enforcement` on the combined packet call and the splitting call (`none` by default) can send the segments schema as a forced Converse tool (`tool`) or as a Bedrock structured-outputs schema on Claude models (`native`); the reply still goes through the same page-coverage and class checks, and where the chosen mode cannot apply the call runs as with `none` and the log says why. **Repeated rows (v0.7.1).** Simple extraction removes a block of rows a response repeats at its end, keeping each distinct row once and recording an `extraction_repeated_rows_removed` warning; a finished response needs stronger evidence of a loop than a cut-off one, and a run of identical rows in a finished response is never removed |
| **Residual risk** | A reply that is well formed and wrong is not caught by any of these checks; confidence, evaluation and human review are the controls for it. Schema enforcement constrains a reply's shape, not its values. The repeated-row rule can remove rows a document really repeats in the shape of a loop, and the section's warning names what it removed. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/classification/test_packet_granularity.py::TestAReplyWhoseEverySegmentIsRejected::test_two_unusable_replies_fail_the_window_after_one_re_prompt`; `lib/idp_common_pkg/tests/unit/classification/test_packet_granularity.py::TestAReplyWhoseEverySegmentIsRejected::test_the_warning_names_the_keys_and_never_the_values`; `lib/idp_common_pkg/tests/unit/classification/test_packet_granularity.py::TestAReplyWhoseEverySegmentIsRejected::test_a_class_name_from_the_reply_is_cut_and_capped_in_every_log_line`; `lib/idp_common_pkg/tests/unit/classification/test_packet_granularity.py::TestAReplyOfTheWrongShape::test_it_is_re_prompted_once_and_the_document_classified`; `lib/idp_common_pkg/tests/unit/extraction/test_repetition_loop.py`; UNVERIFIED: output schema validation, the structured-output path and packet schema enforcement are not matched to a test here, and the bounded page-range read is not matched to a named test |

### PM.T04: Cross-Step Data Poisoning

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PM.T04 |
| **Category** | STRIDE: Tampering |
| **Description** | Compromised output from one pipeline step could poison subsequent steps. For example, incorrect OCR output could cause the extraction step to produce malicious structured data |
| **Attack Vector** | Exploit S3 intermediate storage or Lambda compromise to modify inter-step data |
| **Impact** | Cascading errors through entire pipeline, corrupted final output |
| **Likelihood** | Low |
| **Severity** | High |
| **Affected Components** | S3 intermediate outputs, all pipeline Lambdas |
| **Mitigations** | S3 versioning, server-side encryption, IAM role separation per Lambda, Step Functions state validation |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

### PM.T05: Textract Service Dependency

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PM.T05 |
| **Category** | STRIDE: Denial of Service |
| **Description** | Amazon Textract service throttling or outage impacts all document processing in Pipeline mode; the model service's request limits and a function's own time limit can likewise stop a document, or make every retry of it fail the same way |
| **Attack Vector** | Volume-based attacks exceeding Textract API limits, or AWS service disruption |
| **Impact** | Complete processing pipeline stoppage |
| **Likelihood** | Medium |
| **Severity** | Medium |
| **Affected Components** | OCR Lambda, Amazon Textract |
| **Mitigations** | Retry logic with exponential backoff, SQS dead letter queue, CloudWatch alarms on Textract errors, capacity planning with service quotas. **Bounded per-document work (v0.7.0).** A large or dense document can make a step fail the same way on every retry, which costs model calls for hours without finishing; several bounds now stop that. Every request through the shared Bedrock client, and every model call of an agentic extraction or discovery agent, is held under 25,000,000 bytes of base64-encoded images (re-encoded in a fixed number of steps), and a request that still does not fit is refused before it is sent (`ExtractionInputTooLarge`) and not retried. Simple extraction streams its Bedrock call, so the read timeout bounds the gap between events rather than the whole answer, and a call still streaming when the function is about to time out is stopped with a retryable error. The agentic extraction deadline guard stops a model call that would start inside the function's reserve. The confidence pass gets a deadline before the Assessment function's own, prices each new call at its slowest so far, and a section whose pass runs out of time completes with its extraction and an `assessment_failed_confidence_unavailable` issue instead of failing the document; the state machine catches the timeout and does not retry it. A tracking-record write refused for the record's size makes room by shortening the stored page list and is made again, and each section write is held to the document-wide limits for stored alerts and missing fields, so a long document no longer stays `RUNNING`. `idp-cli config-upload` refuses, and a web UI save warns about, a model ID the stack's Region cannot call (PM.T11), which would otherwise fail every call. **Further bounds (v0.7.1).** Simple extraction reads its streamed reply as it arrives and closes it once a list ends in a block of distinct rows repeated several times, instead of letting a repetition loop run to the output ceiling, and the section is reported as truncated by the loop. A document of more than 30 sections runs its section loops as child executions, so the number of sections is not bounded by one execution's history limit. Advanced extraction keeps the extraction an agent had committed when the Lambda time limit stops it (`extraction_time_limit_reached`), starts no correction turn without time to finish it, stops locating bounding boxes 60 seconds before the deadline (`assessment_geometry_deadline_reached`), and stops the shard merge's duplicate-row check four minutes before it; the confidence reply's recovery after a cut-off is bounded to a few dozen parses whatever its length. Shard budgets and the single-agent limit are held under the model's window less the prompt and the page images priced per model family. A document name or page-content pattern that does not compile, or is longer than 1,000 characters, is refused when a profile is saved, unless that entry already stores it; a stored pattern the regular-expression engine cannot compile is ignored and logged rather than failing the document; and the document-specific rule check reads long rule text in linear time |
| **Residual risk** | The 25,000,000-byte budget comes from one measurement on one model in one Region. A streamed call stopped at the deadline, or closed on a repetition loop, is not metered from Bedrock's usage, because Bedrock reports usage only at the end of a stream; a call closed on a loop is metered with estimated tokens, and an unfinished confidence pass's model usage is not in the section's cost figures. A loop whose rows come back out of order is not detected and runs to the ceiling. A document whose request cannot be fitted fails rather than being processed at lower fidelity beyond the fixed steps. The pattern check refuses patterns that do not compile and long ones; it does not measure how long a pattern that compiles takes to match. An account holds a bounded number of open Map Runs, so many large documents processed at once wait for one. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/image/test_request_image_payload.py::TestFitRequestImagePayload::test_an_unfittable_request_is_refused_naming_bytes_and_left_unchanged`; `lib/idp_common_pkg/tests/unit/image/test_request_image_payload.py::TestFitRequestImagePayload::test_the_refusal_is_not_retried`; `lib/idp_common_pkg/tests/unit/image/test_request_image_payload.py::TestReduceImagePayload::test_the_ladder_is_bounded`; `lib/idp_common_pkg/tests/unit/bedrock/test_converse_stream.py::test_a_stream_still_arriving_at_the_deadline_is_stopped_and_retried_later`; `lib/idp_common_pkg/tests/unit/lambdas/test_assessment_timeout_degrade.py::test_a_pass_still_running_at_the_hard_stop_is_degraded_not_waited_for`; `patterns/unified/tests/test_assessment_timeout_catch.py::test_assessment_step_does_not_retry_a_timeout`; `lib/idp_common_pkg/tests/unit/extraction/test_repetition_stream_stop.py::TestRepetitionStreamWatch::test_the_measured_loop_is_stopped_early`; `patterns/unified/tests/test_workflow_map_scaling.py::test_one_sections_child_history_stays_far_below_the_limit`; `lib/idp_common_pkg/tests/unit/config/test_stored_patterns.py::test_a_pattern_over_the_length_limit_is_a_problem`; `lib/idp_common_pkg/tests/unit/config/test_stored_patterns.py::test_document_type_ignores_a_bad_pattern`; `lib/idp_common_pkg/tests/unit/config/test_rule_specificity_cost.py::test_long_text_of_every_shape_is_read_in_linear_time`; UNVERIFIED: Textract retry, DLQ and alarm behaviour and the tracking-record size handling are not matched to a test here |

### PM.T06: Configuration Tampering

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PM.T06 |
| **Category** | STRIDE: Tampering, Elevation of Privilege |
| **Description** | Malicious modification of pipeline configuration (prompts, schemas, model IDs) could alter processing behavior for all subsequent documents |
| **Attack Vector** | Compromised admin account modifies configuration via UI or API |
| **Impact** | All documents processed with malicious prompts, data extraction to attacker-controlled schemas, use of unauthorized models |
| **Likelihood** | Medium |
| **Severity** | Critical |
| **Affected Components** | Configuration S3 bucket, DynamoDB config table, configuration resolver Lambdas (REST API) |
| **Mitigations** | RBAC (only Admin/Author can modify config), configuration versioning, JSON Schema validation, audit logging, configuration change alerts. **Admin-only settings (v0.7.1).** Through the web UI and API an Author may not change a profile's `routing`, `hitl`, `malware_scanning`, `model_routing`, `preprocessing`, `postprocessing` or `value_protection` section, any step's `postHook` list, or any declared field named `arn` or `endpoint` or ending in `_arn` (a LambdaHook's `model_lambda_hook_arn`, a decision model's `endpoint`, an OCR project ARN); the configuration resolver compares those settings before and after every save, Save as and revision restore and refuses a non-Admin write that changes one with 403 naming it, and the editor's schema marks them read-only for other roles from the same definition (`idp_common/config/admin_settings.py`). A save that sets a hook or decision-model function without the `GENAIIDP-` prefix is refused for every caller (HOOK.T09), and a document name or page-content pattern that does not compile or exceeds 1,000 characters is refused on save unless the entry already stores it (PM.T05). **Hook-only profiles (v0.7.0).** A profile with `model_routing.require_lambda_hook: true` cannot be saved, through the web UI, the API, `idp-cli config-validate` or `idp-cli config-upload`, while it selects a model other than `LambdaHook` for a call it can make, a `LambdaHook` setting with no hook ARN, a class-schema model override other than `LambdaHook`, Blueprint mode or the Bedrock Data Automation OCR backend; the save names each setting. The setting is not inherited from `default` except by a profile with no settings of its own. **Region check (v0.7.0).** A model ID the stack's Region cannot call, such as a cross-Region profile of another geography, is refused by `idp-cli config-upload` and reported as an error by `config-validate --region`, and a web UI save is accepted with a warning naming the field |
| **Residual risk** | The Admin-only rule holds on the web UI and API; the SDK and CLI write the configuration with the caller's IAM credentials, which no group governs. The hook-only setting is Admin-only on the web UI and API, so whoever may change it there, or write the configuration with IAM credentials, may turn it off; it is a configuration check and a set of route refusals, not an IAM control, and a deployment that must never reach Bedrock also denies it in IAM. A `{# ... #}` span in a prompt is documentation and is not sent, so text placed in a comment by an Author does not reach the model while still appearing in the stored configuration; Prompt Preview shows both the sent and the as-written prompt. On upgrade to a release with prompt comments, text between an existing `{#` and a later `#}` in a stored prompt stops being sent without any edit to the configuration. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/test_prompt_comments.py`; `lib/idp_common_pkg/tests/unit/config/test_hook_only.py`; `nested/api-resolvers/src/lambda/configuration_resolver/test_hook_only_profiles.py`; `lib/idp_cli_pkg/tests/test_config_validate_hook_only.py`; `lib/idp_common_pkg/tests/unit/config/test_model_region_validation.py::TestValidateConfig::test_a_foreign_geography_is_an_error_for_the_stack_region`; `lib/idp_common_pkg/tests/unit/config/test_model_region_validation.py::TestTheSavePath::test_a_delta_naming_a_foreign_profile_is_saved_with_a_warning`; `nested/api-resolvers/src/lambda/configuration_resolver/test_admin_settings_guard.py`; `lib/idp_common_pkg/tests/unit/config/test_admin_settings.py`; UNVERIFIED: RBAC on configuration writes other than the Admin-only settings, versioning, audit logging and change alerts are not cited to a test here |

### PM.T07: Few-Shot Example Poisoning

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PM.T07 |
| **Category** | STRIDE: Tampering |
| **Description** | Malicious few-shot examples uploaded to S3 could systematically bias classification and extraction behavior |
| **Attack Vector** | Upload poisoned example documents that cause model to misclassify or misextract targeted document types |
| **Impact** | Systematic misprocessing of specific document types |
| **Likelihood** | Low |
| **Severity** | Medium |
| **Affected Components** | Few-shot examples S3 storage, Classification Lambda, Extraction Lambda |
| **Mitigations** | RBAC on example management (Admin/Author only), example validation, evaluation framework to detect accuracy degradation. Example images are read only from the stack's Configuration bucket: an image path in another bucket, a whole-bucket path or a key that is not canonical is skipped with a warning and the example is used without its image, and a local path (`ROOT_DIR`) must stay inside that directory (`idp_common/utils/few_shot_example_builder.py`), so a profile cannot point the processing roles at another bucket they can read |
| **Evidence** | `lib/idp_common_pkg/tests/unit/extraction/test_few_shot_image_locations.py`; UNVERIFIED: the citation covers where example images are read from; RBAC on example management and example validation are not matched to a test |

### PM.T08: Document Content Sent to a Non-Anthropic Model Family (OpenAI via `bedrock-mantle`)

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PM.T08 |
| **Category** | STRIDE: Information Disclosure |
| **Description** | Since v0.6.1 the configured model for OCR, classification, extraction, assessment, summarization, evaluation, and Chat-with-Document may be an **OpenAI GPT-5.x** variant (`openai.gpt-5.6-sol` / `-terra` / `-luna`, plus GPT-5.4/5.5) served on the `bedrock-mantle` OpenAI Responses API. Full document text — including any PII the pipeline has not redacted — is then sent to a **different model family** than the Anthropic/Nova default that earlier versions of this threat model assumed. Deployments operating under a vendor-approval list, a model-provider restriction, or a data-residency policy may be out of compliance without any configuration change appearing security-relevant: selecting a model is an ordinary config edit made by an Admin/Author in the UI. |
| **Attack Vector** | Not primarily adversarial: an Author selects a GPT-5.x model from the config dropdown for cost or quality reasons, unaware of a vendor/residency constraint. Adversarially, a config-tampering attacker (PM.T06) could switch the model to change where document content egresses. |
| **Impact** | Document content and PII processed by a model family the deployment may not have approved; potential compliance/residency violation. Region exposure also changes: GPT-5.6 is **US-only** (Sol in `us-east-1`/`us-east-2`; Terra/Luna add `us-west-2`), with no EU/global profiles and **no GovCloud** — so selecting one in an EU-oriented deployment moves inference to US regions. |
| **Likelihood** | Medium (a normal config action) |
| **Severity** | Medium |
| **Affected Components** | `idp_common/bedrock/openai_responses.py`, model config enums, config UI model dropdowns, pricing/limits tables |
| **Mitigations** | All traffic stays **within Amazon Bedrock in the customer's own account** — this is a Bedrock-served model, not a call out to OpenAI's own API, so it does not leave the AWS trust boundary (TB4) and is covered by the same TLS/IAM controls and no-training posture. Model selection requires the **Admin/Author** group and is config-versioned and audit-logged, so a change is attributable and reversible (PM.T06 controls apply). Bedrock model access must be explicitly requested/enabled per model in the account, giving a second account-level gate outside the application. The client chooses the Region for a GPT-5.x request from the model's availability, and `BEDROCK_MANTLE_REGION` pins it ([OpenAI models](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/docs/openai-models.md) lists the Regions per model). GPT-5.6 is not offered in GovCloud; GPT-5.4 is the GPT-5.x model available in `us-gov-west-1`. Agentic extraction, Discovery, and Policy Discovery reject these models at `config-validate` and at runtime, and `idp-cli config-validate` and `config-upload` check every model ID in a configuration against `config_library/pricing.yaml`. A configured Bedrock Guardrail is not sent on the `bedrock-mantle` Responses route, and a warning is logged when one is configured (PM.T01). |
| **Residual risk / recommendation** | The application does not implement an allow-list restricting *which* Bedrock models a deployment may select — any model in the enum is choosable by an Author. Deployments with vendor constraints should (1) restrict model access at the **Bedrock account level** (the effective control), and (2) treat the model fields in a config version as security-relevant in change review. Consider a stack parameter constraining the selectable model set for regulated deployments. **Other model families reached in v0.6.16.** `section_classification.method: embeddings` sends each section's page images, with the class example images or descriptions, to Cohere Embed v4 on Bedrock through a cross-Region inference profile chosen for the stack's Region; the `decision_model` methods for section classification and extraction confidence send section text or page images, and for confidence the field names and values, to a decision model the deployment names — a Lambda it installs, such as the Strands Decider extension (FEAT.T06), or a SageMaker endpoint (HOOK.T08 to HOOK.T10). Each is opt-in per profile and selected by an Author, so the same recommendation applies: treat those settings as part of a profile's data-handling review. **Section vectors (v0.7.1).** With the `SectionVectorSearch` stack parameter `ENABLED` (default `DISABLED`; not in the GovCloud or headless templates) and `classification.section_vectors.enabled` on a profile, the classification step sends each section's first page images to the stack's pinned Cohere Embed v4 profile and stores the embedding, with the document's key and profile and the section's class and pages, in the stack's S3 Vectors index, encrypted with the stack's key; a hook-only profile cannot enable it, because the embedding call has no hook path. **Calls routed to a LambdaHook (v0.7.0).** Agentic extraction, evaluation, rule validation, discovery, embeddings and Chat with Document can each send document text, page images and documents (by S3 reference, staged under `temp/lambdahook/` and expired after a day) to the `GENAIIDP-` function a profile names, which may call any model or service it chooses; the hook's own threats are in [Lambda Hooks](../feature-threats/lambda-hooks.md). A hook-only profile is how a deployment keeps every call a profile can make on its hook, with the limits PM.T06 states. Where inference runs, and under which account terms, also follows the model ID (PM.T11). |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

### PM.T09: Weaponized Document Exploits a File Parser on the Processing Path

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PM.T09 |
| **Category** | STRIDE: Elevation of Privilege, Denial of Service |
| **Description** | PM.T01 and PM.T02 concern what a document *says*. This concerns what its *file structure* does to the code that opens it. Uploaded PDFs, images and Office documents are decoded inside the stack's own Lambdas — page rendering and image conversion (`pypdfium2`, Pillow) in OCR, classification, extraction, assessment and discovery, the PII Anonymizer's preprocessing hook, and `.zip` extraction in the batch pre-processor — with each function's execution role. A malformed or malicious file that triggers a decoder vulnerability runs with that role's grants (document buckets, tracking table, the stack key), and one that triggers pathological decoding exhausts the function's memory or time. Bedrock Guardrails inspect model text and cannot see a file-structure payload. The exposure is a function of the dependency set: Pillow 13.0.0, which the stack pins, closed advisories on this path including one CRITICAL heap overflow in JPEG decoding. |
| **Attack Vector** | Anyone able to place a file in the Input bucket — a UI or SDK upload, a Jobs API client, a direct S3 writer or replication rule — submits a crafted document. |
| **Impact** | Code execution inside a processing Lambda with that function's role, or denial of service for that document's run. |
| **Likelihood** | Low |
| **Severity** | High |
| **Affected Components** | OCR, Classification, Extraction, Assessment and Discovery Lambdas, `BatchPreProcessor`, the PII Anonymizer hook, `idp_common` image and PDF utilities |
| **Mitigations** | **Optional ingest gate** on GuardDuty Malware Protection for S3 (`MalwareScanning` = `GATE_ONLY` or `CREATE_PLAN`, default `DISABLED`): the queue sender records an upload as `MALWARE_SCANNING` and does not enqueue it until GuardDuty's verdict arrives through EventBridge; `THREATS_FOUND` becomes `QUARANTINED` and every other verdict, including an unknown one, becomes `MALWARE_SCAN_FAILED` unless both the configuration and the `AllowUnscannableDocuments` stack ceiling admit unscannable files. Neither refused status starts a workflow, and reprocess is refused for all three gate statuses in the resolver and the SDK, failing closed when the status cannot be read. Alarms cover a detection, a run of unscannable refusals, an undeliverable verdict, a verdict not applied, and documents held with no verdict for an hour. Independently of the gate: dependencies are pinned and `make dep-audit` gates HIGH-and-above advisories in both CI systems; each Lambda has its own execution role; and Lambda memory and timeout limits bound a decoding run. A document held in `MALWARE_SCANNING` can be aborted; a later clean verdict does not start it, a threat verdict still quarantines it, and it must be uploaded again to be processed. |
| **Residual risk / recommendation** | The gate is **off by default**, and with it on the scan is signature, YARA and ML based with no behavioural analysis, so a novel exploit is reported clean. It is asynchronous: the object sits in the Input bucket, presignable, between upload and verdict. The plan protects the **Input** bucket only, so a `.zip` in the Staging bucket is opened by the batch pre-processor unscanned — its extracted members do pass the gate when written to the Input bucket, but the archive decoder itself is outside it. Enabling the gate is the recommendation for any deployment that accepts documents from outside its own organisation. |
| **Evidence** | `make dep-audit`; UNVERIFIED: the citations have not been matched to each listed mitigation |

### PM.T10: Caller-Supplied Document Attributes Are Untrusted Metadata Carried to Results

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PM.T10 |
| **Category** | STRIDE: Tampering, Information Disclosure |
| **Description** | Since v0.6.16 an uploader can attach key-value **document attributes** (an account id, a claim number) that are carried from intake to the tracking row, the results JSON, the web UI, reprocessed runs and the post-processing hook. They arrive as inline `x-amz-meta-idp-attr-<name>` metadata, as a JSON **sidecar** in the Input bucket named by `x-amz-meta-idp-attributes-uri`, or through the SDK, the CLI, the web UI's Upload Documents page, the upload API and the MCP `process` tool, which produce one of those two forms. The PII Anonymizer's redacted copy carries the original's attributes. The values are whatever the uploader wrote, and the queue sender reads a sidecar with its own role. A downstream system that treats an attribute as an authoritative identifier — routing a result to an account, joining it to a customer record — inherits the uploader's choice. |
| **Attack Vector** | A principal with write access to the Input bucket sets attribute values that impersonate another account or case, or that carry markup or control characters into a consumer that renders or logs them; or overwrites a document's sidecar before the document arrives, where it can write that key. |
| **Impact** | A result attributed to the wrong account or case by a downstream consumer; injected content in a consumer that does not escape values |
| **Likelihood** | Low |
| **Severity** | Medium |
| **Affected Components** | `idp_common/document_attributes.py`, `queue_sender`, `idp_common/dynamodb/service.py` (tracking row), the results JSON and `get_results`, the post-processing hook payload, the SDK and CLI upload paths |
| **Mitigations** | One validation module applies to every route: keys match `^[a-z0-9][a-z0-9_-]{0,62}$`; at most 100 attributes, 1,024 bytes per string, 50 items per list and 32 KB for the set; numbers are bounded; lone surrogates are refused. An invalid attribute is dropped at intake and named by key, quoted, in the log; values are never logged. The SDK and CLI refuse an invalid set rather than drop it. A sidecar is read only at the document's own key plus `.idp-attributes.json` in the document's Input bucket, so a document carries only the sidecar written beside it and cannot name one under another prefix; it is read with a range request bounded to 32 KB and is never processed as a document. Attributes build no S3 storage path, and control keys such as `config-version` are read before them. They reach a model prompt only for the keys a profile lists in `classification.prompt_attributes` or `extraction.prompt_attributes` (empty by default; never the splitting call), rendered inside a `<document-attributes>` block with the XML metacharacters escaped and preceded by a notice that the values are data, not instructions; the block is redacted in the Bedrock request log, and prompts are logged only at `DEBUG`. An Admin may map an attribute value to a configuration profile (Admin-only `putConfigAttributeMapping` and `deleteConfigAttributeMapping`); the mapped profile is a claim of the same standing as upload metadata naming a profile, which wins over it, a prefix mapping adjudicates it, conflicting matches and a missing profile are refused, and the caller-scope checks and the ingest tenant boundary apply to the resolved profile (AUTH.T07). An Admin may also choose attribute keys to index for lookup. The web UI renders attributes as text, and its upload validates them with the same rules and signs them into the POST policy, so the browser cannot change them. |
| **Residual risk / recommendation** | Attributes are assertions by the uploader, not facts the solution verified; consumers should treat them as such and escape them. Values may contain any Unicode other than lone surrogates, including newlines and control characters. An attribute mapping lets whoever writes a document's attributes choose among the mapped profiles, as upload metadata already can. Values listed in `prompt_attributes` are uploader-written text inside the prompt; escaping prevents tag injection but not instructions written as data (PM.T01). Deleting a document deletes its attributes. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/test_document_attributes.py`; `lib/idp_sdk/tests/unit/test_document_attributes_sdk.py`; `lib/idp_cli_pkg/tests/test_document_attributes_cli.py`; `lib/idp_common_pkg/tests/unit/test_attribute_prompts.py::test_a_value_cannot_close_the_tag_or_open_one`; `lib/idp_common_pkg/tests/unit/test_attribute_prompts.py::test_the_bedrock_request_log_redacts_the_block`; `lib/idp_common_pkg/tests/unit/config/test_attribute_mappings.py`; UNVERIFIED: the citations cover validation, the binding of a sidecar to its document's key, the SDK and CLI routes, prompt escaping and attribute mappings; the web UI's signed attributes are not matched to a test |

### PM.T11: The Selected Model ID Decides Where Inference Runs and Under Which Account Data Terms

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PM.T11 |
| **Category** | STRIDE: Information Disclosure |
| **Description** | A model ID in a profile names a Bedrock inference profile, and the profile decides which Regions serve the request: a geography profile (`us.`, `eu.`) routes within its geography, and a `global.` profile routes to any commercial Region. Since v0.7.0 Claude Sonnet 5.6 and Claude Opus 5.6 are offered as `us.` and `global.` profiles only, with no EU or Canada geography profile, so an EU stack is offered them only as `global.` ids and a Canada stack as `us.` (which routes partly to US Regions) or `global.` ids; other `global.` ids were already offered. Opus 5.6 also requires the account to set a Bedrock data-retention mode before it can be called, an account-level setting outside this solution that governs how Bedrock handles that account's request data. Selecting either is an ordinary profile edit by an Admin or Author, and applies to every model call the setting governs, so a profile change can send document text, page images and extracted values outside the stack's geography, or make processing depend on a data-retention setting the deployment owner has not reviewed. |
| **Attack Vector** | Not primarily adversarial: an Author selects a `global.` model, or Opus 5.6, for quality or availability, unaware of a residency constraint; an account administrator sets a data-retention mode so that Opus 5.6 calls succeed. Adversarially, a configuration-tampering attacker (PM.T06) can choose a model to change where document content is processed. |
| **Impact** | Document content and PII processed in Regions outside the stack's geography, or under data-retention terms the deployment did not approve; a compliance or residency violation with no change that looks security-relevant. |
| **Likelihood** | Medium |
| **Severity** | Medium |
| **Affected Components** | Model picklists and the configuration schema's model enums, `config_library/model_config_limits.yaml` and `pricing.yaml`, the EU model mapping (`src/lambda/update_configuration`), configuration validation (`idp_common/config`), `WorkflowsAgentModelId` and `KnowledgeBaseModelId` stack parameters |
| **Mitigations** | Requests stay within Amazon Bedrock in the customer's account, and Bedrock model access is enabled per model in the account. No default model changes in v0.7.0, and the defaults an EU stack receives are mapped to `eu.` profiles; the Sonnet 5.6 and Opus 5.6 ids have no mapping row on purpose, so a stored `us.` id is never moved onto a `global.` profile on an EU stack without someone choosing it, and [EU Region Model Support](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/docs/eu-region-model-support.md) states that the two models are not an option when data must stay in the EU. Configuration validation refuses a model ID the stack's Region cannot call, such as another geography's profile (PM.T06). Model selection is Admin/Author, versioned and attributable. A hook-only profile keeps every call it can make on the profile's LambdaHook. The solution neither sets nor reads the account's data-retention mode, and the Bedrock README records Opus 5.6's requirement and how to check the mode. |
| **Residual risk / recommendation** | `global.` ids pass the Region check by design, because they are callable from every commercial Region; nothing in the solution restricts a deployment to geography profiles. The data-retention requirement is known from the model card and a pattern of failed and successful calls in a test account, not from a documented error. Deployments with residency or data-handling constraints should deny `global.` inference profiles and unapproved models at the account level (an SCP or the roles' boundary), review the account's data-retention mode before enabling Opus 5.6, and treat model fields as security-relevant in profile change review, as PM.T08 recommends. |
| **Evidence** | `src/lambda/update_configuration/test_model_mappings.py::test_claude_5_6_has_no_mapping_row`; `src/lambda/update_configuration/test_model_mappings.py::test_claude_5_6_is_offered_where_bedrock_serves_it`; `lib/idp_common_pkg/tests/unit/config/test_model_region_validation.py::TestTheGeographyTable::test_global_and_bare_ids_carry_no_geography`; `lib/idp_common_pkg/tests/unit/config/test_model_region_validation.py::TestValidateConfig::test_a_foreign_geography_is_an_error_for_the_stack_region`; UNVERIFIED: the routing of `global.` profiles and the effect of the data-retention mode are Bedrock behaviour stated from its documentation and one test account, not measured against a deployed stack here |

## 4. Pipeline Mode Security Controls Summary

| Control | Implementation | Threats Mitigated |
|---------|---------------|-------------------|
| **Input validation** | Document format/size checks, Lambda input validation; one validation module for document attributes | PM.T01, PM.T02, PM.T10 |
| **Malware ingest gate (optional)** | GuardDuty Malware Protection for S3 verdict applied by the queue sender before a workflow starts; refused statuses cannot be reprocessed | PM.T09 |
| **Dependency audit** | Pinned dependencies; `make dep-audit` gates HIGH+ advisories in both CI systems | PM.T09 |
| **Output validation** | JSON Schema validation of model outputs; off-schema field filtering; one re-prompt for an unusable classification reply, bounded number and page-range parsing | PM.T03, PM.T04 |
| **Bounded log text from replies** | Reply values cut to 40 characters and lists to 20 entries in classification logs; missing-key warnings name keys, never values | PM.T03 |
| **Runaway OCR page checks** | Bedrock OCR pages checked for whitespace runs and loops, retried once, repaired and flagged (`ocr.degenerate_page`) | PM.T02 |
| **Per-document work bounds** | 25,000,000-byte request image budget, streamed extraction, a stream closed on a repetition loop, section loops as child executions for documents of more than 30 sections, deadline guards for agentic extraction, the correction pass, geometry and the confidence pass, tracking-record size handling | PM.T05 |
| **Pattern checks on save** | Document name and page-content patterns that do not compile or exceed 1,000 characters refused; stored patterns that cannot compile ignored at run time | PM.T05, PM.T06 |
| **Admin-only settings** | Routing, review, malware-scan, model-routing, hook and value-protection settings and every invoked function or ARN are Admin-only on the web UI and API | PM.T06 |
| **Few-shot image source** | Example images read only from the Configuration bucket | PM.T07 |
| **Prompt engineering** | Guardrails in system prompts, input/output tags | PM.T01 |
| **Bedrock Guardrails** | Optional content filtering and topic denial on extraction, shard runtime, summarization, rule validation, chat and discovery; not on classification, OCR, assessment, evaluation, rule translation, GPT-5.x or a step routed to a LambdaHook | PM.T01, PM.T03 |
| **Opt-in attribute prompt data** | Escaped `<document-attributes>` block, redacted from the request log | PM.T01, PM.T10 |
| **Prompt comment removal** | `{# ... #}` removed from templates at configuration load, before substitution | PM.T01, PM.T06 |
| **Encryption** | S3 SSE, TLS in transit | PM.T04 |
| **IAM least privilege** | Separate execution roles per Lambda | PM.T04, PM.T06 |
| **RBAC** | Cognito groups controlling config access | PM.T06, PM.T07, PM.T08 |
| **Bedrock account-level model access** | Per-model access must be enabled in the account — the effective gate on model family, and with an SCP or boundary the only gate on `global.` routing | PM.T08, PM.T11 |
| **Config versioning + audit** | Model changes are versioned, attributable, reversible | PM.T06, PM.T08, PM.T11 |
| **Model validation on save** | Hook-only profiles refused while any call they can make is not on the hook; a model ID the Region cannot call refused at upload, warned about in the web UI | PM.T06, PM.T08, PM.T11 |
| **No silent move to `global.`** | EU stacks' defaults map to `eu.` profiles; no mapping row moves a stored id onto a `global.` profile | PM.T11 |
| **Pre-inference redaction (optional)** | PII Anonymization preprocessing hook removes PII before models see it | PM.T04, PM.T08 |
| **Retry/DLQ** | SQS DLQ, Step Functions retry policies | PM.T05 |
| **Evaluation** | Ground truth comparison for accuracy monitoring | PM.T03, PM.T07 |
| **Audit logging** | CloudWatch Logs, CloudTrail | PM.T06 |
