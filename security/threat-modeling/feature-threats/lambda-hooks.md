# Lambda Hooks — Threat Analysis

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 3.7 |
| **Last Updated** | 2026-12-25 |
| **Applies to release** | v0.7.1 |
| **Feature** | Lambda Hooks (Inference, Decision Models & Post-Processing) |
| **Classification** | Internal |

## 1. Feature Overview

Lambda Hooks provide extensibility points for customer-managed code execution within the processing pipeline:

### 1.1 Inference Hook
- Invoked in place of a Bedrock model by a step whose model setting is `LambdaHook`, with the `model_lambda_hook_arn` that setting's call reads. The pipeline steps are OCR (Bedrock backend), each classification call (the combined call and, under `split_then_classify`, the splitting and section-classification calls), extraction and its validation escalation, assessment and its escalation, and summarization. Outside the pipeline steps the same option covers Chat with Document, evaluation's LLM method, rule validation (fact extraction and the per-rule summary), Z3 rule generation (`generateRuleJson`), class discovery, auto-split, policy discovery, the multi-document reflection report, and `idp-cli bootstrap`. The settings and the calls that cannot use a hook yet come from one inventory, `idp_common.config.lambda_hook_coverage`, which the guide's tables and a test are checked against
- Receives the request and a `context` naming the calling step (for classification: `Classification`, `Splitting` or `SectionClassification`), returns the model response. Requests the version 1 payload cannot express are **protocol version 2**: `converse` requests carrying the whole conversation, the tool specs and `toolChoice` for every turn of agentic extraction and agentic policy discovery, and `embed` requests for section classification by embeddings, SEMANTIC evaluation and multi-document discovery. A version 2 reply must echo `protocolVersion: 2` (and, for `converse`, carry a `stopReason`), so a version 1 hook's answer is refused rather than read as a final one
- Images and Converse `document` blocks are passed by S3 reference, staged under `temp/lambdahook/` in the working bucket (the discovery bucket for discovery) and expired after a day; a hook that receives them needs `s3:GetObject` there and `kms:Decrypt` on the stack's key, granted to its own role
- A configuration profile can require the hook for every model call (`model_routing.require_lambda_hook`; HOOK.T11)
- The functions that run these steps may invoke only functions whose name matches `GENAIIDP-*`, enforced by both the resource ARN and a `lambda:FunctionName` condition, and are denied any function tagged `idp:api-resolver`. The client checks the same prefix on every form Lambda accepts as a target (a full ARN, an ARN with an alias or version, a bare name and a bare `name:alias`) before it calls, and a web UI or API save that sets or changes a `model_lambda_hook_arn` to a name without the prefix is refused, for an Admin too (`idp_common/config/hook_function_names.py`)
- `model_lambda_hook_arn`, like every declared field named `arn` or `endpoint` or ending in `_arn`, is an Admin-only setting: the configuration resolver refuses a save or a revision restore by any other role that changes one (`idp_common/config/admin_settings.py`)
- Enables integration with custom models, external ML services, model gateways, or specialized processing logic

### 1.2 Decision Models
- A **decision model** is a customer-deployed Lambda function that answers closed questions over the System One request contract (`lib/idp_common_pkg/idp_common/decision_model/wire.py`) and returns a probability per option instead of generated text. The [Strands Decider](https://github.com/strands-labs/strands-decider) Lambda deployment is the reference implementation
- Two call sites use one in place of an LLM call: section classification under `split_then_classify` (`section_classification.method: decision_model`, one `choice` question per section over the configured classes, `idp_common/classification/decision_model_labeler.py`) and extraction confidence (`extraction.confidence.method: decision_model`, one `noul` question per extracted value per page, `idp_common/assessment/decision_model_confidence.py`)
- The client (`idp_common/decision_model/invoker.py`, `DecisionModelClient`) invokes the configured `endpoint` synchronously; the function name must start with `GENAIIDP-` (`FUNCTION_NAME_PREFIX`), a web UI or API save that sets or changes a `lambda`-backend `endpoint` to another name is refused, the `endpoint` is an Admin-only setting, and the grant it relies on is the same `GENAIIDP-*` grant the inference hook uses, carried by the Classification, Extraction, Assessment and Advanced-extraction `ShardRuntimeFunction` roles in `patterns/unified/template.yaml`
- The request carries the section's OCR text or page images (scaled to at most 448 px on the longer side; at most `max_pages` pages per section) and, for confidence, each field's path, schema description and extracted value

### 1.3 Post-Processing Hook
- Invoked after document processing completes
- Receives full processing results (decompressed) including all extracted data
- Enables integration with downstream systems (databases, CRMs, ERPs, notifications)
- Results are decompressed by a platform-managed Decompressor Lambda before hook invocation

### 1.4 Pipeline Hooks
- Registered in configuration (`preprocessing`, `postprocessing` and the five post-step points; usually by an extension's registration), which only an Admin may change through the web UI and API: the `preprocessing` and `postprocessing` sections and every step's `postHook` list are Admin-only settings, and the resolver refuses another role's save or revision restore that changes them. They are run by the pipeline hooks dispatcher (`PipelineHooksDispatcherFunction`, `patterns/unified/src/pipeline_hooks_function/index.py`), which may invoke only same-account, same-Region functions tagged `idp:feature-id` or named `GENAIIDP-*` (HOOK.T06)
- A hook may return an updated document, inline or as a compressed reference. The dispatcher holds it to the run's document identity (`id`, `input_key`, `input_bucket`, `output_bucket`, `workflow_execution_arn`, `test_set_id`, `submission_source`), read from the inline document or from the stored body a compressed reference points at, and refuses an update that changes it (HOOK.T01); for that read its role holds `s3:GetObject` on the working bucket's `compressed_documents/` prefix, beside the `s3:PutObject` it uses to spill an inline update there
- `onError: fail` is terminal at every hook point (HOOK.T07)

## 2. Architecture

```mermaid
flowchart TD
    subgraph Platform Managed
        SFN[Step Functions]
        Decomp[Decompressor Lambda]
    end

    subgraph Customer Managed - TB6
        InfHook[Inference Hook Lambda]
        PostHook[Post-Processing Hook Lambda]
    end

    subgraph External
        ExtModel[External ML Model]
        ExtAPI[External API / System]
        CRM[CRM / ERP]
        DB[External Database]
    end

    SFN -->|Invoke with doc data| InfHook
    InfHook --> ExtModel
    InfHook -->|Return results| SFN

    SFN -->|Invoke| Decomp
    Decomp -->|Decompressed results| PostHook
    PostHook --> ExtAPI
    PostHook --> CRM
    PostHook --> DB
```

## 3. Threat Analysis

### HOOK.T01: Malicious Customer Code Execution

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HOOK.T01 |
| **Category** | STRIDE: Tampering, Elevation of Privilege |
| **Description** | Customer-managed Lambda hooks execute arbitrary code within the customer's AWS account. Malicious or compromised hook code could abuse its position in the processing pipeline |
| **Attack Vector** | Deploy malicious Lambda function as inference or post-processing hook that exploits its access to document data and AWS resources |
| **Impact** | Data exfiltration, modification of processing results, abuse of IAM permissions, lateral movement within AWS account |
| **Likelihood** | Low |
| **Severity** | Critical |
| **Affected Components** | Customer Lambda hooks, IAM roles |
| **Mitigations** | Customer responsibility for hook security, documentation of security best practices, hook Lambda runs with customer-managed IAM role (separate from platform roles), platform only has invoke permission on hook. A pipeline hook's returned document is held to the run's identity: the dispatcher compares `id`, `input_key`, `input_bucket`, `output_bucket`, `workflow_execution_arn`, `test_set_id` and `submission_source` on what a later step will load — the inline document, or the body a compressed reference points at, which it reads — and refuses an update that changes any of them, so a hook cannot make the run continue as another document or write its results to another document's keys. A compressed reference must point at the working bucket's `compressed_documents/` prefix. `Document.compress()` puts the identity on its reference and `Document.decompress()` raises when the stored body disagrees with it, so every later step checks it again. **Residual:** within the identity, a hook may change the document's content and results; that is the purpose of a hook and is not checked. A refused update keeps the previous document and is recorded as `documentUpdateRejected` in the execution history; it does not by itself count as the hook failing, so under `onError: fail` the document continues unmodified rather than stopping (read in the dispatcher's code). A hook whose purpose is the update itself, such as a redaction, should keep its document's identity and be monitored for that record |
| **Evidence** | `lib/idp_common_pkg/tests/unit/lambdas/test_pipeline_hooks_identity.py::test_a_body_with_another_identity_behind_a_matching_wrapper_is_refused`; `lib/idp_common_pkg/tests/unit/lambdas/test_pipeline_hooks_identity.py::test_a_thin_reference_to_a_body_with_another_identity_is_refused`; `lib/idp_common_pkg/tests/unit/lambdas/test_pipeline_hooks_identity.py::test_an_inline_document_with_another_identity_is_refused`; `lib/idp_common_pkg/tests/unit/lambdas/test_pipeline_hooks_identity.py::test_an_unreadable_body_is_refused`; `lib/idp_common_pkg/tests/unit/lambdas/test_pipeline_hooks_identity.py::test_decompress_refuses_a_body_whose_identity_disagrees_with_the_wrapper`; `lib/idp_common_pkg/tests/unit/lambdas/test_pipeline_hooks_dispatcher.py::test_compressed_ref_in_foreign_bucket_is_rejected`; `lib/idp_common_pkg/tests/unit/lambdas/test_pipeline_hooks_dispatcher.py::test_compressed_ref_outside_prefix_is_rejected`; UNVERIFIED: the separation of hook and platform roles is a deployment practice, not tested |

### HOOK.T02: Data Exfiltration via Post-Processing Hook

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HOOK.T02 |
| **Category** | STRIDE: Information Disclosure |
| **Description** | Post-processing hooks receive complete decompressed processing results including all extracted data, PII, and document content. This data could be sent to unauthorized external destinations. Since v0.6.17 a hook event for a document that followed a questionnaire review also carries the review results — the reviewers' answers, including free text — inline as `reviewResults` or, above 64 KB, as `reviewResultsUri` in the Working bucket, and the same reaches the post-processing Lambda through the Decompressor |
| **Attack Vector** | Post-processing hook sends full document results to unauthorized endpoint |
| **Impact** | Complete exfiltration of all processed document data |
| **Likelihood** | Medium |
| **Severity** | Critical |
| **Affected Components** | Post-Processing Hook Lambda, Decompressor Lambda |
| **Mitigations** | Customer-managed VPC with egress controls on hook Lambda, security review of hook code, network-level monitoring, data loss prevention policies. The dispatcher reads review results from the review table at dispatch time (read only) and never logs answers; a result read that fails after retries counts as the hook failing, so an `onError: fail` hook stops the run rather than running without them. **Residual:** answers are reviewer input, and a hook or downstream system must treat them as data and escape them |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

### HOOK.T03: Inference Hook Result Tampering

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HOOK.T03 |
| **Category** | STRIDE: Tampering |
| **Description** | Inference hooks return results that feed into the downstream pipeline. A compromised hook could return manipulated extraction results |
| **Attack Vector** | Inference hook returns carefully crafted false extraction data that passes validation but contains incorrect or malicious content |
| **Impact** | Corrupted processing results, incorrect business decisions based on tampered data |
| **Likelihood** | Low |
| **Severity** | High |
| **Affected Components** | Inference Hook Lambda, downstream pipeline steps |
| **Mitigations** | Output schema validation in platform code, assessment step as verification layer, evaluation framework to detect accuracy degradation, human review for critical documents. A protocol version 2 reply must echo `protocolVersion: 2` and carry a `stopReason`, so a hook written for version 1 cannot have its answer read as an agent's final turn. In agentic extraction and agentic policy discovery the hook chooses each turn's tool calls, but only among the tools the agent offers it (`toolConfig`), whose inputs are checked as they are when a Bedrock model calls them (inferred: the Strands agent runs only tools it registered; not traced in this review). **Residual:** a call sent to a hook is not covered by the stack's Bedrock guardrail, which is not part of the request, and the hook's answer is trusted as a model's would be (PM.T01) |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target; the version 2 reply checks are described in `docs/lambda-hook-inference.md` and were not traced to a test in this review |

### HOOK.T04: Hook Lambda Timeout/Failure Cascade

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HOOK.T04 |
| **Category** | STRIDE: Denial of Service |
| **Description** | Customer hook Lambdas that timeout, fail, or hang can block the processing pipeline, especially if retry policies are aggressive |
| **Attack Vector** | Hook Lambda with infinite loop, external dependency timeout, or resource exhaustion |
| **Impact** | Pipeline processing blocked for affected documents, Step Functions execution stuck |
| **Likelihood** | Medium |
| **Severity** | Medium |
| **Affected Components** | Step Functions, Hook Lambdas |
| **Mitigations** | Each hook invocation is bounded by the dispatcher Lambda's 900-second timeout and the execution by `WorkflowExecutionTimeoutSeconds`; dispatcher service faults are retried a bounded number of times, and errors route through the hook state's catchers; CloudWatch alarms on hook failures, DLQ for failed processing |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

### HOOK.T05: Privilege Escalation via Hook IAM Role

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HOOK.T05 |
| **Category** | STRIDE: Elevation of Privilege |
| **Description** | If the hook Lambda's IAM role has excessive permissions, compromised hook code could access platform resources beyond its intended scope |
| **Attack Vector** | Hook Lambda with over-permissioned IAM role accesses platform S3 buckets, DynamoDB tables, or other resources |
| **Impact** | Unauthorized access to platform data and resources |
| **Likelihood** | Low |
| **Severity** | High |
| **Affected Components** | Hook Lambda IAM role, platform resources |
| **Mitigations** | Documentation emphasizing least-privilege IAM for hooks, platform resources use resource-based policies that don't grant hook roles access, clear boundary between platform and customer IAM roles. A hook that receives images or Converse `document` blocks reads them by S3 reference, so its own role needs `s3:GetObject` on the working and discovery buckets' `temp/lambdahook/` prefix and `kms:Decrypt` on the stack's key; the documented grant is that prefix, not the bucket, and staged objects expire after one day (`DeleteLambdaHookStagedFiles` lifecycle rules). **Residual:** that grant is written by the customer, so a broader one (the whole working bucket) is possible and is not detected |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

### HOOK.T06: Preprocessing Hook Operates on the Raw Source Document and Can Halt or Replace It

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HOOK.T06 |
| **Category** | STRIDE: Tampering, Information Disclosure, Denial of Service |
| **Description** | The `preprocessing` hook point (v0.6.2) is materially more powerful than the post-step `postHook` lists this document originally covered. It runs **first** — before BDA/pipeline routing — so it fires in **both** processing modes and even when OCR is disabled, and it operates on the **source document itself** rather than on derived results. It may return `halt: true` to end the execution outright, and it can write replacement documents back to the Input bucket. A preprocessing hook therefore sees every document in its most sensitive, un-redacted form and can suppress, substitute, or mutate any document before any processing occurs. |
| **Attack Vector** | A malicious or compromised preprocessing hook (a) exfiltrates raw source documents including all PII, (b) silently substitutes a benign document for a sensitive one, or (c) returns `halt: true` for targeted documents so they are never processed — a **silent, targeted denial of processing** that is harder to notice than an outright failure. |
| **Impact** | Complete pre-pipeline compromise: exfiltration of raw documents, undetected substitution of content that all downstream results are then derived from, or selective suppression of documents. |
| **Likelihood** | Low (requires registering a hostile hook, which is an Admin/config action) |
| **Severity** | **High** |
| **Affected Components** | Pipeline hooks dispatcher, `preprocessing` config section, S3 Input Bucket, workflow state machine |
| **Mitigations** | Registration is a **configuration action** that only an Admin may make through the web UI and API: the `preprocessing` section is an Admin-only setting (`idp_common/config/admin_settings.py`), and the configuration resolver refuses an Author's save, Save as copy that changes it, or revision restore that would change it; it is config-versioned, attributable, and reversible (PM.T06 controls). The hook is a **separate customer/feature-managed Lambda** with its own IAM role — the platform holds only `lambda:InvokeFunction` on it (HOOK.T01/T05 controls apply unchanged). The dispatcher role (`PipelineHooksDispatcherFunctionRole` in `patterns/unified/template.yaml`) may invoke only a same-account, same-Region function that carries an `idp:feature-id` tag (`aws:ResourceTag/idp:feature-id` condition) **or** whose name starts with `GENAIIDP-`; an ARN outside both is refused by IAM with `AccessDenied`. The same role is denied any function tagged `idp:api-resolver=true`, so neither path reaches an API resolver whatever the stack is named. The hook config is a deliberately **generic** `arn` + key/value `args` shape with no feature-specific fields, limiting the platform's own attack surface. `onError: fail` is **terminal** (fail-closed — no fall-through to processing the un-preprocessed original). The distinct, visible **`PREPROCESSING`** document status (abortable like other in-flight statuses) makes a hook that hangs or halts observable in the UI rather than silent, and it is a no-op when no hook is registered (backward-compatible default). |
| **Residual risk** | A `halt: true` return is a legitimate, expected outcome (the PII feature uses it after spawning a replacement document), so a *malicious* halt is not distinguishable from a *correct* one by the platform alone — detection depends on operators noticing documents that never produce results. Recommend monitoring the rate of halted executions and alerting on anomalies. See [PII Anonymization](pii-anonymization.md) for the reference consumer's own threats (PII.T01–T05). |
| **Evidence** | `nested/api-resolvers/src/lambda/configuration_resolver/test_admin_settings_guard.py`; UNVERIFIED: the citation covers the Admin-only registration; the dispatcher's invoke scope, the `PREPROCESSING` status and the terminal `onError: fail` are not matched to a test in this entry (see HOOK.T07 for the last) |

### HOOK.T07: `onError: fail` Does Not Halt the Workflow at Six of Seven Hook Points

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HOOK.T07 |
| **Category** | STRIDE: Tampering, Repudiation |
| **Description** | A hook declares `onError: fail` to mean "if I cannot run, do not continue processing this document". The dispatcher (`patterns/unified/src/pipeline_hooks_function/index.py`) raises `HookFatalError` when such a hook returns not-ok, and whether the document then stops depends entirely on how the hook state's `Catch` blocks in the Step Functions definition route that error. A catcher that matched `States.ALL` before `HookFatalError` and routed to the next processing step would turn a gate into advice: the document would complete normally and be indistinguishable, in its results, from one whose hook succeeded. This matters most where a hook exists for a compliance purpose — a redaction step, a classification-based routing restriction, a data-residency check. |
| **Attack Vector** | Not primarily an attacker action: it is a control that does not hold. An attacker who can cause a gating hook to fail — resource exhaustion, a malformed document that trips the hook's own error path, revoking the hook's permissions — converts "processing stops" into "processing continues without the gate", with no failed execution to investigate. |
| **Impact** | A gating extension can be bypassed by making it fail. Compliance-motivated hooks (PII redaction being the reference consumer) may be skipped while the document still produces normal results. Weak repudiation: the error is written into execution state, not surfaced as a failure. |
| **Likelihood** | Medium |
| **Severity** | High |
| **Affected Components** | `patterns/unified/statemachine/workflow.asl.json` (the `Catch` blocks on `PostOcrHook`, `PostClassificationHook`, `PostExtractionHook`, `PostChildExtractionHook`, `PostRuleValidationHook`, `PostSummarizationHook`, `PostprocessingHook`), `patterns/unified/src/pipeline_hooks_function/index.py` |
| **Mitigations** | `onError: fail` is terminal at every hook point a document reaches. In `patterns/unified/statemachine/workflow.asl.json` each post-step hook state (`PostOcrHook`, `PostClassificationHook`, `PostExtractionHook`, `PostRuleValidationHook`, `PostSummarizationHook`, `PostprocessingHook`, and `PostChildExtractionHook`, the `postExtraction` point of a document of more than 30 sections) catches `HookFatalError` first and routes it to a terminal failure state (`PostExtractionHookFailed`, `PostChildExtractionHookFailed`, or the shared `PostStepHookFailed`); its later `States.ALL` catcher (a dispatcher timeout, crash or unreadable configuration) routes to the point's policy step, which fails the document with `HookFailClosed` when a hook at that point declares `onError: fail` and otherwise continues with the unmodified document, so a transient dispatcher fault does not discard an already-processed document at a point with no gate. The policy step retries transient Lambda errors; if it cannot complete after those retries, the document fails at every post-step point, gated or not, because whether a gate exists is then unknown. `PreprocessingHook` routes any error to `PreprocessingHookFailed`. A document of more than 30 sections runs its section loops as Distributed Maps (`ProcessSectionsDistributed`, `ValidatePolicyRulesBySectionDistributed`), each section a child execution: there `postExtraction` runs in the child, where a `HookFatalError` or an unconfirmed gate fails the child (`PostChildExtractionHookFailed`, `PostChildExtractionHookUnconfirmedFailed`), and the Map tolerates no failed child, so the document fails as `ProcessSectionsFailed`. The catcher order is asserted by enumerating every hook state from the definition, including those inside a Map's item processor and a Parallel's branches, rather than from a list, so a hook point added later is covered, and the inline and distributed section loops are asserted to fail the document on the same failures. `postOcr`, `postClassification` and `postExtraction` exist only on the Pipeline branch, so a gate placed there does not apply to a BDA-mode document. Hook failures remain visible in CloudWatch and in the execution history. `onError: continue` routes forward by design. |
| **Residual risk / recommendation** | A hook is customer code and a *gate implemented as a hook* is only as reliable as the hook's own availability. Where a control must hold, prefer `preprocessing` (terminal today) and alert on the rate of failed and halted executions rather than inferring success from the absence of errors. For a document whose sections run as child executions, the failing hook's message is in the child execution's history, which the document's execution reaches through the Map Run, not in the document's own failure cause. |
| **Evidence** | `patterns/unified/tests/test_workflow_hook_fatal_catch.py::test_hook_state_fails_closed_on_the_fail_policy`; `patterns/unified/tests/test_workflow_map_scaling.py::test_failure_ends_the_document_on_both_twins`; `patterns/unified/tests/test_workflow_hook_fatal_catch.py::test_post_step_hook_state_stays_open_on_a_transient_fault`; `lib/idp_common_pkg/tests/unit/lambdas/test_pipeline_hooks_dispatcher.py::test_onerror_fail_raises_hook_fatal_error`; `patterns/unified/tests/test_hook_point_reachability.py`; `patterns/unified/tests/test_workflow_hook_fatal_catch.py::test_an_incomplete_dispatch_asks_whether_a_gate_is_configured`; `patterns/unified/tests/test_workflow_hook_fatal_catch.py::test_the_policy_check_fails_closed_and_otherwise_continues_as_before`; `patterns/unified/tests/test_workflow_hook_fatal_catch.py::test_every_hook_state_retries_an_unreadable_configuration`; `patterns/unified/tests/test_workflow_hook_fatal_catch.py::test_every_policy_step_retries_an_unreadable_configuration`; `lib/idp_common_pkg/tests/unit/lambdas/test_pipeline_hooks_dispatcher.py::test_policy_check_refuses_when_no_version_can_be_named`; UNVERIFIED: the hook-availability residual and the alerting recommendation have no test |

### HOOK.T08: Decision Model Answers Set Classification and Confidence Without an Independent Check

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HOOK.T08 |
| **Category** | STRIDE: Tampering |
| **Description** | A configuration that selects a decision model for section classification or extraction confidence takes that function's answer as the result. Under section classification the chosen class becomes the section's class and `probabilities[choice]` its confidence; under extraction confidence a value's confidence is its highest `noul` probability across the pages read, and that number is what thresholds, alerts and human review are decided on. A function that returns a wrong or manipulated answer therefore changes which class schema a section is extracted with and which values reach a reviewer, and does so without any LLM call that could disagree. |
| **Attack Vector** | (a) The decision model function is replaced or redeployed with different code or weights under the same `GENAIIDP-` name, or its model revision is left unpinned and changes on redeploy. (b) A compromised function returns a high probability for every value, so no value falls below its threshold and nothing goes to review. (c) Document content steers the model's answer, as PM.T01 describes for an LLM. |
| **Impact** | Misclassified sections extracted against the wrong schema; extracted values that should have been reviewed pass as confident; human review suppressed for chosen documents. |
| **Likelihood** | Low (requires control of a function in the stack's own account and Region, or a hostile configuration) |
| **Severity** | High |
| **Affected Components** | `idp_common/decision_model/invoker.py` (`DecisionModelClient`), `idp_common/decision_model/wire.py` (`SystemOneResponse`), `idp_common/classification/decision_model_labeler.py`, `idp_common/assessment/decision_model_confidence.py`, the customer's decision model function |
| **Mitigations** | Selecting a decision model is a configuration change, which needs the Admin or Author group and is versioned (PM.T06); its `endpoint` is an Admin-only setting, so through the web UI and API an Author can select the method only with an endpoint an Admin has set, and a configuration that selects the method with no endpoint is refused when it is loaded. Every response is parsed into `SystemOneResponse`, and one that does not match the contract raises `DecisionModelUnavailable` rather than being used. A `choice` answer naming no configured class (after `label_map`) is assigned the fallback class instead of being accepted. A field with no answer fails the confidence pass rather than keeping a default. Each value's explainability entry records `confidence_source: decision_model` and a reason naming the model and the page, and each section's classification reason names the model and the probability, so the source of a confidence is visible in the document's details. `low_confidence` can send section answers below `min_confidence` to the fallback class or to the LLM. The function runs under the customer's own role and is a separate trust zone (TB6), as for HOOK.T01 and HOOK.T03. |
| **Residual risk** | Probabilities are not range-checked: `NoulAnswer.noul` and `ChoiceAnswer.probabilities` are unconstrained floats, so a function returning a value above 1 clears every confidence threshold (measured: a `noul` of 7.5 parses). The platform cannot tell a correct answer from a manipulated one; evaluation against ground truth (RPT.T04) is the check on accuracy. Recommend pinning the decision model's revision, as `docs/decision-models.md` advises, and restricting who can update a `GENAIIDP-` function in the account. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/decision_model/test_client.py::test_a_response_that_is_not_system_one_is_unavailable`; `lib/idp_common_pkg/tests/unit/classification/test_decision_model_section_classification.py::test_confidence_is_the_chosen_class_probability`; `lib/idp_common_pkg/tests/unit/classification/test_decision_model_section_classification.py::test_low_confidence_fallback_class_assigns_the_fallback`; `lib/idp_common_pkg/tests/unit/assessment/test_decision_model_confidence.py::test_one_request_per_page_and_the_best_page_wins`; UNVERIFIED: the fallback-class path for an answer naming no configured class, and the unchecked probability range, have no dedicated test |

### HOOK.T09: `GENAIIDP-*` Grant Lets Configuration Send Document Content to Any Function So Named

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HOOK.T09 |
| **Category** | STRIDE: Information Disclosure, Elevation of Privilege |
| **Description** | The pipeline functions that run the classification, extraction and assessment services — `ClassificationFunction`, `ExtractionFunction`, `ShardRuntimeFunction`, `AssessmentFunction`, and also `OCRFunction` and `SummarizationFunction` for `LambdaHook` inference — may invoke any function in the stack's account and Region whose name starts with `GENAIIDP-`. So may the functions behind the other hookable steps: `EvaluationFunction`, `RuleValidationFunction` and `RuleValidationOrchestrationFunction` in the pattern, `ConfigurationResolverFunction` (`generateRuleJson`) and `DiscoveryUploadResolverFunction` (auto-split) in the API resolvers stack, `DiscoveryProcessorFunction`, `ChatWithDocumentProcessorFunction` and `ChatStreamProcessorFunction` in the root template, and `MultiDocDiscoverySaveFunction` and `MultiDocDiscoveryEmbedFunction` in the multi-document discovery stack. The grant is a name prefix, not a list of functions this stack owns, so the function a decision model or `LambdaHook` call reaches is whatever the configuration names. Each decision model request carries the section's OCR text or page images and, for confidence, the field names, descriptions and extracted values; a `LambdaHook` request carries what the step would have sent Bedrock, including a chat turn's question and document context. |
| **Attack Vector** | An Admin, or a principal that writes the configuration with IAM credentials through the SDK or CLI, points `decision_model.endpoint` (or a `LambdaHook` ARN, including `chat.model_lambda_hook_arn` or an embeddings hook) at a `GENAIIDP-` function they or someone else deployed — another stack's function, a function that forwards its input elsewhere — and every document processed under that configuration version sends its content there. An Author can then route a step to a hook an Admin configured by selecting `LambdaHook` as its model. Alternatively, any principal able to create or update a `GENAIIDP-` function in the account makes it reachable from every stack's pipeline roles. |
| **Impact** | Document text, page images and extracted values delivered to a function outside this stack's review; that function can then send them anywhere its own role and network allow (HOOK.T02). |
| **Likelihood** | Low (requires an Admin configuration change, a configuration write with IAM credentials, or account-level Lambda write access) |
| **Severity** | High |
| **Affected Components** | The `GENAIIDP-*` invoke grants of the functions above in `patterns/unified/template.yaml`, `template.yaml`, `nested/api-resolvers/template.yaml` and `nested/multi-doc-discovery/template.yaml`; `idp_common/decision_model/invoker.py`; the `LambdaHook` path of the Bedrock client; the configuration's `decision_model.endpoint` and `model_lambda_hook_arn` fields |
| **Mitigations** | Each grant is bounded to `arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:function:GENAIIDP-*` and carries a `lambda:FunctionName` condition on the same prefix, so a function in another account or Region, or one named otherwise, is refused by IAM; each is paired with a Deny on functions tagged `idp:api-resolver`, so a resolver named `GENAIIDP-*` is not reachable through it. The client refuses an endpoint whose function name lacks the prefix (`FUNCTION_NAME_PREFIX`) before calling it, refuses an unimplemented backend, and a configuration that selects a decision model without an endpoint is refused when it is loaded. Through the web UI and API, changing the endpoint or a hook ARN is Admin-only, on a save, a Save as and a revision restore alike (`idp_common/config/admin_settings.py`), and is versioned and scope-checked (`updateConfiguration`; PM.T06); a save that sets or changes either to a name without the `GENAIIDP-` prefix is refused for every caller, a save that creates a profile checks every such name it carries, including one copied unchanged, and the client checks the prefix on bare names and `name:alias` as on full ARNs. The set of pipeline functions that must carry the grant is derived from the services' source; the functions behind the other hookable steps are listed one per entry with the step each runs, and the coverage inventory (`lambda_hook_coverage`) fails a test when a new model setting or model client is neither hookable nor listed as unable to be. Images are scaled down before they are sent, which bounds the payload but not what it reveals. |
| **Residual risk** | The prefix is shared across every stack and every customer function in the account, so the effective boundary is who may create or update a `GENAIIDP-` function there, which this stack does not control. More functions now carry the grant, including two API resolvers and both chat functions, so a configuration's hook reaches chat questions and discovery samples as well as pipeline documents. The save-time name check is about the prefix, not about which `GENAIIDP-` function is named; a revision restore and a Reset to default are not held to it, and an edit of an existing profile does not re-check a value already stored, which the call-time check still refuses. The Admin-only rule applies to the web UI and API; a principal that writes the configuration table or bucket with IAM credentials is outside it. Recommend restricting `lambda:CreateFunction` and `lambda:UpdateFunctionCode` on `GENAIIDP-*` to the principals that deploy decision models and hooks, and reviewing the `endpoint` and `model_lambda_hook_arn` fields in configuration change review. |
| **Evidence** | `scripts/tests/test_decision_model_invoke_grants.py::test_a_function_that_runs_the_services_may_invoke_genaiidp_functions`; `scripts/tests/test_decision_model_invoke_grants.py::test_the_derived_set_is_not_empty_and_includes_the_shard_runtime`; `scripts/tests/test_lambda_hook_step_invoke_grants.py::test_the_function_may_invoke_a_hook_and_no_api_resolver`; `scripts/tests/test_resolver_invoke_grants.py::test_the_pattern_grants_are_denied_the_resolvers`; `lib/idp_common_pkg/tests/unit/decision_model/test_client.py::test_endpoint_must_carry_the_prefix`; `lib/idp_common_pkg/tests/unit/decision_model/test_client.py::test_unimplemented_backend_is_refused`; `lib/idp_common_pkg/tests/unit/assessment/test_decision_model_confidence.py::test_the_method_needs_an_endpoint_and_ocr_geometry`; `nested/api-resolvers/src/lambda/configuration_resolver/test_admin_settings_guard.py`; `nested/api-resolvers/src/lambda/configuration_resolver/test_hook_function_names_and_schema.py::TestFunctionNamesAreCheckedOnSave::test_an_admin_save_naming_another_function_is_refused`; `nested/api-resolvers/src/lambda/configuration_resolver/test_hook_function_names_and_schema.py::TestFunctionNamesAreCheckedOnSave::test_save_as_profile_refuses_a_stored_name_it_copies_unchanged`; UNVERIFIED: the account and Region bound and the `lambda:FunctionName` condition are read from the templates, not asserted by a test, and nothing limits which `GENAIIDP-` function a configuration names |

### HOOK.T10: Decision Model Failure or Cost Amplification Stops or Inflates Processing

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HOOK.T10 |
| **Category** | STRIDE: Denial of Service |
| **Description** | A configuration that selects a decision model uses only that model: a failed call is never converted into an LLM call. Section classification makes one call per section; extraction confidence makes, per section, one call per page read for every batch of up to `max_questions_per_request` values, each a large-memory Lambda execution. A function that is throttled, timing out, crashing or refusing therefore fails the sections or confidence passes that depend on it, and a configuration with high `max_pages` multiplies the calls. |
| **Attack Vector** | The decision model function is deleted, throttled by its reserved concurrency, or returns errors; or an Author raises `max_pages` and `max_concurrency` (settings an Author may still change; the `endpoint` is Admin-only) so that every long section makes many concurrent large-memory invocations. |
| **Impact** | Sections labelled `unclassified`, failed confidence passes, and Lambda cost that scales with pages × value batches per section. |
| **Likelihood** | Medium |
| **Severity** | Medium |
| **Affected Components** | `idp_common/decision_model/invoker.py` (`DecisionModelClient.decide`, `decide_many`), `decision_model_labeler.py`, `decision_model_confidence.py`, the customer's decision model function |
| **Mitigations** | Failures are typed: `DecisionModelRefused` (over the model's window or request limit, too many images, malformed) is never retried, and `DecisionModelUnavailable` covers a call that did not complete. Only throttling, a crashed execution environment and a connection that never opened are retried, with bounded exponential backoff clamped to the calling Lambda's remaining time; a read timeout and a closed connection are not retried because the invocation may still be running and billing. Every terminal failure records `DecisionModelRequestsFailed` once, and an abandoned retry records `DecisionModelRetryAbandonedOutOfTime`. A refused or failed section keeps its boundaries and is labelled `unclassified`, as when an LLM section call fails. `max_concurrency` bounds calls in flight per client across threads, `max_pages` bounds the pages read per section (validated at load), and `timeout_ms` bounds each call. Each request is metered under `{context}/decision_model/{function}`, so the cost appears in the document's cost table. |
| **Residual risk** | Cost per document is bounded per section, not per document, so a packet with many long sections still makes many calls. A decision model's own availability is outside the stack; there is no fallback by design. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/decision_model/test_client.py::test_over_window_is_refused_and_not_retried`; `lib/idp_common_pkg/tests/unit/decision_model/test_client.py::test_throttle_retries_are_bounded`; `lib/idp_common_pkg/tests/unit/decision_model/test_client.py::test_read_timeout_is_not_retried`; `lib/idp_common_pkg/tests/unit/decision_model/test_client.py::test_every_failure_records_the_failure_metric_once`; `lib/idp_common_pkg/tests/unit/classification/test_decision_model_section_classification.py::test_a_refusal_fails_the_section_and_calls_no_llm`; `lib/idp_common_pkg/tests/unit/assessment/test_decision_model_confidence.py::test_max_pages_and_chunking_bound_the_requests`; UNVERIFIED: no test bounds the total calls or cost per document |

### HOOK.T11: A Hook-Only Profile's Content Reaches a Model Outside the Hook

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HOOK.T11 |
| **Category** | STRIDE: Information Disclosure |
| **Description** | With `model_routing.require_lambda_hook: true` a configuration profile declares that every model call it can make goes through its `LambdaHook`, for example because a model gateway logs and approves each request. The rule is enforced by checking the profile when it is saved and by refusing, at their routes, the features that cannot use a hook while the active profile is hook-only (Quick Start, the agent companion chat, the error analyzer, multi-document discovery, the Knowledge Base query and workflow agent steps). It is not an IAM control. Any model call the check does not see, or a profile state it reads wrongly, sends that call's content to Amazon Bedrock directly. |
| **Attack Vector** | Not primarily an attacker action: a control that may not hold. (a) A code path builds a model client the coverage inventory does not list. (b) A profile saved before the setting existed, restored from a revision or reset to `default` is not checked again. (c) A route answers from a stale profile state, for up to the 15-second cache window or, while reads fail, from the last state it read. (d) A managed service calls its own model outside any profile setting. |
| **Impact** | Document text, page images or chat content sent to a Bedrock model the profile meant to exclude, outside the gateway's logging and approval. |
| **Likelihood** | Low |
| **Severity** | Medium |
| **Affected Components** | `idp_common/config/hook_only.py`, `idp_common/config/lambda_hook_coverage.py`, `ConfigurationManager` and `merge_utils.validate_config`, the refusing routes (`startMultiDocDiscovery`, `queryKnowledgeBase`, the agent companion chat and Quick Start routes, Agent Analysis, workflow agent steps), `idp_common/agents/common/strands_bedrock_model.py` |
| **Mitigations** | Every save path (the web UI and API through `ConfigurationManager`, `idp-cli config-validate` and `config-upload`, and the class-discovery, blueprint-optimizer and bootstrap writers) refuses a hook-only profile that selects a model other than `LambdaHook` for a call it can make, a `LambdaHook` setting with no hook ARN, a class-schema model override other than `LambdaHook`, Blueprint mode or the Bedrock Data Automation OCR backend, naming each setting. The rules derive from one inventory of hookable settings, schema keys and model client sites, and a test fails when a model setting, schema key or client site is in neither list; a source scan traces every Strands agent's model to a builder that refuses or uses the hook, and agentic extraction and agentic policy discovery refuse a Bedrock model under a hook-only profile. The routes read the active profile by key; when a read fails they use the last state read for that profile, and with none known they refuse with a retryable message (HTTP 503, `HookOnlyPolicyUnconfirmed`) rather than run (#2765). With the setting off nothing changes. |
| **Residual risk** | It is a configuration check and a route refusal: a deployment that must never reach Bedrock should also deny Bedrock in IAM for the stack's roles, which the stack does not do itself. A hook-only profile refuses Blueprint mode and the `bda` OCR backend but may still select the `textract-insights` OCR backend, which sends each page to Amazon Textract Insights rather than to the hook; whether that service runs a generative model on the page is not stated in this repository (unverified). The setting is not inherited from `default`, and reset and revision restore are not checked. The last state read is used however old it is while reads fail. A call sent to the hook is not covered by the stack's Bedrock guardrail. When the stack deploys a Knowledge Base, its scheduled data source sync embeds processed documents with the stack's `KnowledgeBaseEmbeddingModel`, which no profile setting governs (inferred from the template; the Knowledge Base query is refused under a hook-only profile, the sync is not a profile call). |
| **Evidence** | `lib/idp_common_pkg/tests/unit/config/test_hook_only.py::test_the_shipped_defaults_are_refused_naming_each_bedrock_setting`; `lib/idp_common_pkg/tests/unit/config/test_hook_only.py::test_every_write_mode_refuses_a_violating_hook_only_profile`; `lib/idp_common_pkg/tests/unit/config/test_hook_only.py::test_each_option_with_no_hook_path_is_refused`; `lib/idp_common_pkg/tests/unit/config/test_hook_only.py::test_route_refusal_follows_the_active_profile`; `lib/idp_common_pkg/tests/unit/config/test_hook_only.py::test_a_read_error_with_no_known_state_refuses_retryably`; `lib/idp_common_pkg/tests/unit/config/test_hook_only.py::test_a_hook_only_state_under_a_read_error_still_refuses_as_hook_only`; `scripts/tests/test_lambda_hook_coverage.py::test_every_model_setting_is_hookable_or_listed_with_a_reason`; `scripts/tests/test_lambda_hook_coverage.py::test_every_model_client_site_is_in_the_inventory`; `scripts/tests/test_strands_agents_hook_only.py::test_every_strands_model_is_built_at_a_registered_builder`; UNVERIFIED: no test covers a managed service's own model calls, and nothing here was exercised against a deployed stack |

## 4. Security Controls Summary

| Control | Implementation | Threats Mitigated |
|---------|---------------|-------------------|
| **Invocation-only access** | Platform only has lambda:InvokeFunction on hooks | HOOK.T01, HOOK.T06 |
| **Separate IAM roles** | Hook Lambdas use customer-managed IAM roles | HOOK.T01, HOOK.T05, HOOK.T06 |
| **Hook invoke scope** | Dispatcher role may invoke only same-account, same-Region functions tagged `idp:feature-id` or named `GENAIIDP-*` | HOOK.T06 |
| **Admin-gated registration** | The `preprocessing` and `postprocessing` sections, every `postHook` list and every `model_lambda_hook_arn` and `endpoint` are Admin-only settings on the web UI and API (save, Save as and revision restore); versioned and auditable | HOOK.T06, HOOK.T09 |
| **Save-time function-name check** | A save that sets or changes a `model_lambda_hook_arn` or a `lambda`-backend `endpoint` to a name without `GENAIIDP-` is refused for every caller; a new profile is checked whole | HOOK.T09 |
| **Fail-closed error handling** | `onError: fail` is terminal at every hook point: each hook state catches `HookFatalError` first and routes it to a terminal failure state | HOOK.T06, HOOK.T07 |
| **Visible in-flight status** | `PREPROCESSING` status is distinct and abortable | HOOK.T06 |
| **Generic hook contract** | `arn` + opaque key/value `args`; no feature-specific fields | HOOK.T06 |
| **Output validation** | Schema validation of hook return values | HOOK.T03 |
| **Timeout handling** | Dispatcher Lambda timeout and the execution-wide `WorkflowExecutionTimeoutSeconds` | HOOK.T04 |
| **Hook-point reachability** | A configuration that sets `use_aws_blueprints: true` (or its older name `use_bda`) and registers a hook at `postOcr`, `postClassification` or `postExtraction` is refused or reported on save, from a table generated from the state machine (`idp_common/config/hook_reachability.py`) | HOOK.T07 |
| **Document identity on hook updates** | The dispatcher compares the run's identity with the inline document or the stored body a compressed reference points at, and refuses a change; `Document.decompress()` checks the body against its reference at every later step | HOOK.T01 |
| **Version 2 reply contract** | `converse` and `embed` replies must echo `protocolVersion: 2`, and a `converse` reply must carry a `stopReason` | HOOK.T03 |
| **Staged inputs by reference** | Images and documents for a hook staged under `temp/lambdahook/`, expired after one day | HOOK.T05 |
| **Hook-only profiles** | `model_routing.require_lambda_hook` checked on every save path from one coverage inventory; non-hookable features refused at their routes; a failed read uses the last state or refuses retryably | HOOK.T11 |
| **Error handling** | Fallback states and DLQ | HOOK.T04 |
| **Security documentation** | Best practices guide for hook development | HOOK.T01, HOOK.T02, HOOK.T05 |
| **Network controls** | Customer-managed VPC for hook Lambdas | HOOK.T02 |
| **`GENAIIDP-*` invoke grant** | The functions that run hookable steps may invoke only same-account, same-Region functions named `GENAIIDP-*` (resource ARN plus `lambda:FunctionName` condition), never one tagged `idp:api-resolver`; the decision model client refuses an endpoint without the prefix | HOOK.T09 |
| **Decision model response contract** | Responses parsed into `SystemOneResponse`; an off-contract response is `DecisionModelUnavailable`; a class outside the configured set gets the fallback class | HOOK.T08 |
| **Decision model failure contract** | Typed refusals and unavailability, bounded retries inside the Lambda deadline, no fallback to an LLM on error, failure metrics, per-request metering | HOOK.T10 |
| **Attributable confidence source** | `confidence_source: decision_model` and a reason naming the model on every value and section | HOOK.T08 |

## 5. Hook Points (v0.6)

| Hook point | Runs | Sees | Can halt? | `onError: fail` terminal? | Under queue review (v0.6.13) |
|---|---|---|---|---|---|
| `preprocessing` | First, before mode routing; both modes; even with OCR disabled | **Raw source document** | **Yes** (`halt: true`) | **Yes** — any error is caught to `PreprocessingHookFailed` | First execution only |
| `postOcr`, `postClassification`, `postExtraction` | After the named step (`postExtraction` per section, inside each section's child execution for a document of more than 30 sections) | Derived results for that step | No | **Yes** — `HookFatalError`, which `onError: fail` raises, is caught first and routed to `PostStepHookFailed` / `PostExtractionHookFailed` (`PostChildExtractionHookFailed` in a child execution, which fails the document as `ProcessSectionsFailed`); any other error reaches the point's policy step, which fails the document when a hook there declares `onError: fail` (or when the check itself cannot complete) and otherwise continues | First execution; `postExtraction` runs again in the second execution for the sections it extracts again |
| `postRuleValidation`, `postSummarization` | After the named step — `postRuleValidation` **including the skip paths** (no-policy-match, rule-validation-disabled) | Results for that step | No | **Yes** — as above | `postRuleValidation` runs in both executions (before routing in the first); `postSummarization` in the finalize execution only; neither in a rejected document's second execution |
| `postprocessing` (pipeline hook) | Last state of the shared tail, both modes | Full document results | No | **Yes** — as above | Finalize execution only; never for a rejected document |
| `PostProcessingLambdaHookFunctionArn` | Invoked by an EventBridge rule through the Decompressor Lambda **after** the execution has succeeded | Full document results | No | **Not applicable** — it runs outside the state machine, after the document is complete, so it can neither halt nor fail it | Skipped for `HITL_IN_PROGRESS` and `REJECTED` (and for `REDACTED_SUPERSEDED`); fires after the finalize execution |

A document held by a review queue is processed by **two** executions: the first
ends `HITL_IN_PROGRESS` once routing places it in a queue, and a second (finalize)
execution, started from `DocumentQueue` when a reviewer completes or rejects the
item and named from a single-use finalize token, starts from the step its run plan
names: Apply Review Changes, or, in Pipeline mode, extraction for the sections the
review added, re-paged or left without a result. A rejected item's second execution
only records `REJECTED`. `postRuleValidation`, and `postExtraction` for re-extracted
sections, therefore run twice for such a document, and a hook with side effects
outside the stack — a delivery to a downstream system, a write keyed on the
document — must be idempotent. That
is a property each customer hook has to provide; nothing in the dispatcher
de-duplicates it (HOOK.T04).
