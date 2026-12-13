# Pipeline Mode Threat Analysis

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 3.4 |
| **Last Updated** | 2026-12-13 |
| **Applies to release** | v0.6.18 |
| **Classification** | Internal |
| **Processing Mode** | Pipeline (`use_bda: false`) |

> Confidence and bounding-box geometry are configured as **outputs of
> extraction** under `extraction.confidence`: `mode: separate` (the system
> default) runs the Assessment step after extraction, `mode: integrated` produces
> confidence inside the extraction call and the Assessment step auto-skips, and
> `mode: off` disables it. Under `separate`, confidence may come from a
> customer-deployed **decision model** instead of an LLM
> (`confidence.method: decision_model`), and split-then-classify section
> classification may use one too (`section_classification.method:
> decision_model`) — see [Lambda Hooks](../feature-threats/lambda-hooks.md),
> HOOK.T08–HOOK.T10. OCR may be backed by Textract **or** BDA-as-OCR
> (`ocr.backend: bda`). Models may be Anthropic, Nova, **or OpenAI GPT-5.x** via
> `bedrock-mantle` — see **PM.T08**.

## 1. Overview

Pipeline mode is the default processing mode. It uses Amazon Textract (or BDA-as-OCR) for OCR and Amazon Bedrock foundation models (Claude, Nova, or OpenAI GPT-5.x) for classification and extraction — with per-field confidence and geometry produced inside extraction — plus summarization. This mode provides maximum configurability with separate prompts and model selection for each processing stage.

## 2. Architecture Components

```mermaid
flowchart TD
    subgraph Pipeline Mode
        OCR[OCR Lambda] --> Textract[Amazon Textract OR BDA standard output]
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
| **OCR** | OCR Lambda | Amazon Textract (`TABLES`, `LAYOUT` and `SIGNATURES` by default) **or** Bedrock Data Automation standard output | S3 document URI | Text, layout, tables, word-level confidence + geometry |
| **Classification** | Classification Lambda | Bedrock (Claude/Nova) or `bedrock-mantle` (GPT-5.x); for split-then-classify sections, optionally a `GENAIIDP-` decision model Lambda | OCR text and/or page images + class definitions | Document type + confidence |
| **Extraction** | Extraction Lambda | Bedrock (Claude/Nova) or `bedrock-mantle` (GPT-5.x) | OCR text + extraction schema | Structured JSON + **per-field confidence + bounding boxes** |
| **Assessment** *(conditional)* | Assessment Lambda | Bedrock (Claude/Nova), or a `GENAIIDP-` decision model Lambda under `confidence.method: decision_model` | Extracted data | Per-field confidence — **only** under `confidence.mode: separate` |

> **Sharded extraction.** Advanced (agentic) extraction shards large documents
> across a Step Functions **Distributed Map**; each shard persists idempotently
> to S3, and confidence assessment + geometry grounding run **inside** each
> shard before a merge step reconciles row counts. Shard/batch sizes are derived
> from the model's context/output window minus `extraction.context_buffer`.
> Relevant to PM.T04 (cross-step poisoning) since shard outputs are
> intermediate S3 state.

### 2.2 Configurable Elements

Each step is independently configurable via the YAML configuration:
- **Model selection**: Different models per step, including **cross-vendor** choices (Anthropic / Nova / OpenAI GPT-5.x) — see PM.T08
- **Custom prompts**: Full control over system and user prompts. `{# ... #}` comments in a prompt template are kept where the configuration is stored and edited and are removed when the runtime loads its configuration (`idp_common/prompt_comments.py`), before any value is substituted, so comment text never reaches a model and document text containing `{#` is never altered
- **Decision models**: section classification and extraction confidence can each be answered by a customer-deployed `GENAIIDP-` Lambda over the System One contract instead of an LLM — see HOOK.T08–HOOK.T10
- **Extraction schemas**: JSON Schema-based field definitions with types, descriptions, validation rules
- **Classification definitions**: Document type names, descriptions, few-shot examples
- **Confidence & geometry**: `confidence.mode` (`integrated`/`separate`/`off`), `geometry.mode` (`ocr_only` default, `llm`, `llm_grounded`), thresholds and per-field alerts
- **Few-shot examples**: S3-stored example documents for improved accuracy
- **Reasoning effort**: `reasoning_effort` for effort-capable models (extraction defaults to `low`)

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
| **Residual risk** | The guardrail is not applied to the Classification, OCR, Assessment or Evaluation functions, or to the configuration resolver's rule translation (an administrator's rule text, not document text), each excluded with its own recorded reason in `GUARDRAIL_ENV_EXEMPT` (`scripts/tests/test_model_call_guardrail.py`), and it is not sent to OpenAI GPT-5.x models on the `bedrock-mantle` Responses route, which logs a warning instead. Document attribute values listed in `classification.prompt_attributes` reach the classification prompt, which no guardrail covers (PM.T10). Prompt injection against an LLM cannot be fully prevented by prompt structure; human review of low-confidence values is the backstop. |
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
| **Affected Components** | OCR Lambda, Amazon Textract |
| **Mitigations** | Document format validation, image quality checks, confidence score thresholds, multi-pass OCR comparison |
| **Residual risk** | With `ocr.mark_handwriting` on (Textract only, off by default), runs of handwritten words are marked `(HANDWRITING)` in the page text the models read. Printed text that reads `(HANDWRITING)` cannot be told apart from the marker in that text, so a field description that prefers printed values relies on the document not imitating it. Stored OCR output is unchanged. Marker removal runs on every page whether or not the option is on, and since v0.6.18 it takes time linear in the page text; before that a page holding a very long run of spaces, such as a model used as the OCR engine can emit, took quadratic time and ran classification past its timeout, failing the document. |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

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
| **Mitigations** | Output schema validation (JSON Schema), confidence thresholds, evaluation against ground truth, human review for high-value documents. For Claude models that support it, `extraction.structured_output.enabled` (experimental, off by default) sends the class schema so the reply is constrained to JSON matching it; where it does not apply, the section runs without it and the reason is recorded |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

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
| **Description** | Amazon Textract service throttling or outage impacts all document processing in Pipeline mode |
| **Attack Vector** | Volume-based attacks exceeding Textract API limits, or AWS service disruption |
| **Impact** | Complete processing pipeline stoppage |
| **Likelihood** | Medium |
| **Severity** | Medium |
| **Affected Components** | OCR Lambda, Amazon Textract |
| **Mitigations** | Retry logic with exponential backoff, SQS dead letter queue, CloudWatch alarms on Textract errors, capacity planning with service quotas |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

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
| **Mitigations** | RBAC (only Admin/Author can modify config), configuration versioning, JSON Schema validation, audit logging, configuration change alerts |
| **Residual risk** | A `{# ... #}` span in a prompt is documentation and is not sent, so text placed in a comment by an Author does not reach the model while still appearing in the stored configuration; Prompt Preview shows both the sent and the as-written prompt. On upgrade to a release with prompt comments, text between an existing `{#` and a later `#}` in a stored prompt stops being sent without any edit to the configuration. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/test_prompt_comments.py`; UNVERIFIED: RBAC on configuration writes, versioning, audit logging and change alerts are not cited to a test here |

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
| **Mitigations** | RBAC on example management (Admin/Author only), example validation, evaluation framework to detect accuracy degradation |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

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
| **Residual risk / recommendation** | The application does not implement an allow-list restricting *which* Bedrock models a deployment may select — any model in the enum is choosable by an Author. Deployments with vendor constraints should (1) restrict model access at the **Bedrock account level** (the effective control), and (2) treat the model fields in a config version as security-relevant in change review. Consider a stack parameter constraining the selectable model set for regulated deployments. **Other model families reached in v0.6.16.** `section_classification.method: embeddings` sends each section's page images, with the class example images or descriptions, to Cohere Embed v4 on Bedrock through a cross-Region inference profile chosen for the stack's Region; the `decision_model` methods for section classification and extraction confidence send section text or page images, and for confidence the field names and values, to a decision model the deployment names — a Lambda it installs, such as the Strands Decider extension (FEAT.T06), or a SageMaker endpoint (HOOK.T08 to HOOK.T10). Each is opt-in per profile and selected by an Author, so the same recommendation applies: treat those settings as part of a profile's data-handling review. |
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

## 4. Pipeline Mode Security Controls Summary

| Control | Implementation | Threats Mitigated |
|---------|---------------|-------------------|
| **Input validation** | Document format/size checks, Lambda input validation; one validation module for document attributes | PM.T01, PM.T02, PM.T10 |
| **Malware ingest gate (optional)** | GuardDuty Malware Protection for S3 verdict applied by the queue sender before a workflow starts; refused statuses cannot be reprocessed | PM.T09 |
| **Dependency audit** | Pinned dependencies; `make dep-audit` gates HIGH+ advisories in both CI systems | PM.T09 |
| **Output validation** | JSON Schema validation of model outputs; off-schema field filtering | PM.T03, PM.T04 |
| **Prompt engineering** | Guardrails in system prompts, input/output tags | PM.T01 |
| **Bedrock Guardrails** | Optional content filtering and topic denial on extraction, shard runtime, summarization, rule validation, chat and discovery; not on classification, OCR, assessment, evaluation, rule translation or GPT-5.x | PM.T01, PM.T03 |
| **Opt-in attribute prompt data** | Escaped `<document-attributes>` block, redacted from the request log | PM.T01, PM.T10 |
| **Prompt comment removal** | `{# ... #}` removed from templates at configuration load, before substitution | PM.T01, PM.T06 |
| **Encryption** | S3 SSE, TLS in transit | PM.T04 |
| **IAM least privilege** | Separate execution roles per Lambda | PM.T04, PM.T06 |
| **RBAC** | Cognito groups controlling config access | PM.T06, PM.T07, PM.T08 |
| **Bedrock account-level model access** | Per-model access must be enabled in the account — the effective gate on model family | PM.T08 |
| **Config versioning + audit** | Model changes are versioned, attributable, reversible | PM.T06, PM.T08 |
| **Pre-inference redaction (optional)** | PII Anonymization preprocessing hook removes PII before models see it | PM.T04, PM.T08 |
| **Retry/DLQ** | SQS DLQ, Step Functions retry policies | PM.T05 |
| **Evaluation** | Ground truth comparison for accuracy monitoring | PM.T03, PM.T07 |
| **Audit logging** | CloudWatch Logs, CloudTrail | PM.T06 |
