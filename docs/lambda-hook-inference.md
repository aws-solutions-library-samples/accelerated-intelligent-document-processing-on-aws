---
title: "Lambda Hook Inference (Custom LLM Integration)"
description: "Custom LLM integration via Lambda hooks"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Lambda Hook Inference (Custom LLM Integration)

The GenAI IDP Accelerator supports integrating custom LLM inference endpoints through a **Lambda Hook** mechanism. This allows you to use any LLM — including models hosted on Amazon SageMaker, Amazon ECS, Amazon EC2, or external inference APIs — for the model calls listed under [Supported Steps](#supported-steps); the calls that cannot use a hook yet are listed there too.

## Overview

Instead of calling the Amazon Bedrock Converse API, the accelerator invokes your custom Lambda function with the same Converse API-compatible payload. Your Lambda function processes the request using whatever inference backend you choose and returns a Converse API-compatible response.

```mermaid
flowchart LR
    SVC[IDP Service<br>Classification/Extraction/etc] --> BC[BedrockClient]
    BC --> CHECK{model == LambdaHook?}
    CHECK -->|No| API[Bedrock<br>Converse API]
    CHECK -->|Yes| S3[Upload images<br>to S3]
    S3 --> LAMBDA[Your Lambda<br>GENAIIDP-*]
    LAMBDA --> CUSTOM[Your LLM<br>SageMaker/External API/etc]
    CUSTOM --> RESP[Converse-compatible<br>Response]
    API --> RESP2[Bedrock Response]
```

## Supported Steps

The LambdaHook option is available for the settings in the table below. OCR,
classification, extraction and assessment run only in **pipeline mode** —
Blueprint mode performs OCR, classification and extraction inside a managed
blueprint service, so those steps and their confidence pass are never reached and
a hook configured on them never fires. Summarization, Chat with Document,
evaluation, rule validation and discovery run in both processing modes.

Each row names the setting that selects the model and the
`model_lambda_hook_arn` field its call reads. Set the model to `LambdaHook` and
the ARN to your function; the ARN is used only when the model is `LambdaHook`.
The function may be named by full ARN, ARN with an alias, bare name or
`name:alias`, and in every form its name must start with `GENAIIDP-`. A web UI save
that sets or changes a `model_lambda_hook_arn` to a name without the prefix is
refused, naming the setting, rather than failing on the first document, and a save
that creates a profile (Save as Profile, or a CLI or SDK upload to a new profile
name) is refused while any `model_lambda_hook_arn` in it lacks the prefix, including
one copied unchanged from another profile. A web UI
save that sets or changes a `model_lambda_hook_arn` is also refused unless the caller
is an Admin, because the pipeline's own roles invoke it, and the Configuration editor
shows the field read-only to other roles; an Author may select
`LambdaHook` as the model once an Admin has set the function (see
[Routing rules and other Admin-only settings](./rbac.md#routing-rules-and-other-admin-only-settings)).

| Step | Config Field | Hook ARN field | Description |
|------|-------------|----------------|-------------|
| **OCR** (Bedrock backend) | `ocr.model_id` | `ocr.model_lambda_hook_arn` | LLM-based OCR when `backend=bedrock` |
| **Classification** (combined) | `classification.combined.llm.model` | `classification.combined.llm.model_lambda_hook_arn` | Document type classification in one call |
| **Classification** (splitting) | `classification.split_then_classify.splitting.llm.model` | `classification.split_then_classify.splitting.llm.model_lambda_hook_arn` | The splitting call of split-then-classify |
| **Classification** (section classification) | `classification.split_then_classify.section_classification.llm.model` | `classification.split_then_classify.section_classification.llm.model_lambda_hook_arn` | The per-section call of split-then-classify (`method: llm`) |
| **Extraction** | `extraction.model` | `extraction.model_lambda_hook_arn` | Structured data extraction; agentic extraction sends each agent turn as a [Converse request with tools](#converse-requests-with-tools) |
| **Extraction** (validation escalation) | `extraction.validation.escalation_model` | `extraction.model_lambda_hook_arn` | The re-extraction of fields that failed schema validation (`fail_action: escalate`) |
| **Extraction** (correction pass) | `extraction.agentic.correction_pass.model_id` | `extraction.model_lambda_hook_arn` | The opt-in correction pass after a sharded section's merge; empty uses `extraction.model` |
| **Assessment** | `extraction.confidence.model` | `extraction.confidence.model_lambda_hook_arn` | Confidence scoring |
| **Assessment** (escalation) | `extraction.confidence.escalation_model` | `extraction.confidence.model_lambda_hook_arn` | Re-scoring the rows the confidence model left unscored |
| **Summarization** | `summarization.model` | `summarization.model_lambda_hook_arn` | Document summarization |
| **Chat with Document** | `chat.model` | `chat.model_lambda_hook_arn` | Answering a question in the document page's chat panel. The reply arrives in one piece rather than streamed, and the model chosen in the panel is ignored |
| **Evaluation** (LLM method) | `evaluation.llm_method.model` | `evaluation.llm_method.model_lambda_hook_arn` | The LLM judge that compares an extracted value with the baseline |
| **Rule validation** (fact extraction) | `rule_validation.fact_extraction.model` | `rule_validation.fact_extraction.model_lambda_hook_arn` | Fact extraction per rule, and the Z3 value extraction that reuses it in the pipeline |
| **Rule validation** (summarization) | `rule_validation.rule_validation_orchestrator.model` | `rule_validation.rule_validation_orchestrator.model_lambda_hook_arn` | The per-rule verdict summary |
| **Z3 rule generation** | `rule_validation.z3_rule_translator.model` | `rule_validation.z3_rule_translator.model_lambda_hook_arn` | **Generate RuleJSON** for a Z3 policy rule in the schema builder (`generateRuleJson`), and the notebook or standalone translator |
| **Z3 value extraction** (notebook or standalone) | `rule_validation.z3_value_extraction.model` | `rule_validation.z3_value_extraction.model_lambda_hook_arn` | Value extraction when the Z3 engine runs outside the pipeline |
| **Class discovery** | `discovery.without_ground_truth.model_id` | `discovery.without_ground_truth.model_lambda_hook_arn` | Discovering a class schema from a sample document |
| **Class discovery** (with ground truth) | `discovery.with_ground_truth.model_id` | `discovery.with_ground_truth.model_lambda_hook_arn` | Discovering a class schema from a sample and its expected values |
| **Auto-split** | `discovery.auto_split.model_id` | `discovery.auto_split.model_lambda_hook_arn` | Detecting section boundaries in a discovery sample |
| **Policy discovery** | `discovery.rules.model` | `discovery.rules.model_lambda_hook_arn` | Discovering rules from a policy document; the agentic path (`rules.agentic.enabled`) sends a [Converse request with tools](#converse-requests-with-tools) per turn |
| **Classification** (section embeddings) | `classification.split_then_classify.section_classification.embeddings.model` | `classification.split_then_classify.section_classification.embeddings.model_lambda_hook_arn` | The embedding requests of section classification by embeddings (`method: embeddings`); an [`embed` request](#embedding-requests) |
| **Evaluation** (SEMANTIC method) | `evaluation.semantic_method.model_id` | `evaluation.semantic_method.model_lambda_hook_arn` | The embeddings a `SEMANTIC` field is compared with (Evaluation section, *SEMANTIC method*); an [`embed` request](#embedding-requests) |
| **Multi-document discovery** (embeddings) | `discovery.multi_document.embedding_model_id` | `discovery.multi_document.model_lambda_hook_arn` | The document embeddings clustering runs on (YAML or JSON only); an [`embed` request](#embedding-requests) |

These hookable calls are not selected by a configuration setting of their own:

| Feature | How the hook is chosen |
|---------|------------------------|
| idp-cli bootstrap and SDK config.bootstrap (catalog matching and schema authoring) | `--model-lambda-hook-arn` on the CLI, `model_lambda_hook_arn` in the SDK |
| Multi-document discovery reflection report | `discovery.multi_document.model_lambda_hook_arn`, used when `discovery.multi_document.analysis_model_id` is `LambdaHook`. That value is refused today, because the cluster analysis agent has no hook path (see the next table), so a job started through `startMultiDocDiscovery` does not reach this hook; the reflection's hook branch remains for a profile stored or written past those checks |

A class schema can name a model for that class alone, in place of a setting (the
evaluation keys sit on one property: `model` on an LLM-judged one, `model_id` on a
`SEMANTIC` one, and that method config may also carry its own
`model_lambda_hook_arn`).
Each of these keys follows the overridden setting's hook when it is `LambdaHook`.
A Bedrock model id in one of them is called on Bedrock for that class, even when
the setting itself is `LambdaHook`:

| Schema key | Overrides | Hook ARN field |
|------------|-----------|----------------|
| `x-aws-idp-extraction-model` | `extraction.model` | `extraction.model_lambda_hook_arn` |
| `x-aws-idp-extraction-escalation-model` | `extraction.validation.escalation_model` | `extraction.model_lambda_hook_arn` |
| `x-aws-idp-confidence-escalation-model` | `extraction.confidence.escalation_model` | `extraction.confidence.model_lambda_hook_arn` |
| `x-aws-idp-evaluation-method-config.model` | `evaluation.llm_method.model` | `evaluation.llm_method.model_lambda_hook_arn` |
| `x-aws-idp-evaluation-method-config.model_id` | `evaluation.semantic_method.model_id` | `evaluation.semantic_method.model_lambda_hook_arn` |

### When a hookable setting still reaches Bedrock

- **The two escalation models follow their step's hook.** Set
  `extraction.validation.escalation_model` to `LambdaHook`, or leave it empty so
  escalation reuses `extraction.model`; either way the call reads
  `extraction.model_lambda_hook_arn`. Set `extraction.confidence.escalation_model`
  to `LambdaHook` to escalate through `extraction.confidence.model_lambda_hook_arn`
  (empty turns escalation off). A Bedrock model id in either is called on Bedrock.
- **A class-schema model key** (above) naming a Bedrock model is called on Bedrock
  for that class. A `SEMANTIC` field that names its own `model_id` in its method
  config is the common case: it keeps that model even when
  `evaluation.semantic_method.model_id` is `LambdaHook`.
- **The section-embeddings low-confidence fallback** classifies a section with
  `section_classification.llm`, which has its own model and hook ARN; hook it too
  if direct Bedrock calls are denied.
- The Z3 rule-generation request reads only the model and hook of the active
  profile's `rule_validation.z3_rule_translator` block; its prompts are the
  packaged ones. With no such block it uses the packaged model. When the active
  profile cannot be read, **Generate RuleJSON** returns an error and calls no model.

### Model calls that cannot use a hook yet

With direct Bedrock calls denied, these calls fail. The ones with an issue
number will move to the tables above when that issue is done.

| Setting or feature | Why it does not reach the hook | Issue |
|--------------------|--------------------------------|-------|
| `discovery.multi_document.analysis_model_id` | The per-cluster analysis agent reads it and is a Strands agent that calls Bedrock directly. The picklist does not offer `LambdaHook`, and the value is refused where it can be set or used: `idp-cli config-validate` and `config-upload`, a profile save that submits it (including copying a profile that has it, or saving one as default), and starting a multi-document discovery job whose profile has it | — |
| `extraction.agentic.review_agent_model` | Deprecated and ignored: no review agent is run, so it names no model call | — |
| `discovery.rules.agentic.review_agent_model` | Deprecated and ignored: no review agent is run | — |
| `agents.chat_companion.model_id` | The agent companion chat's agents are Strands agents that call Bedrock directly; only agentic extraction and agentic policy discovery use the hook's Strands provider so far | — |
| `agents.error_analyzer.model_id` | The error analyzer is a Strands agent that calls Bedrock directly | — |
| Agent companion chat's sample calculator agent | A Strands agent on the fixed default agent model id, which no setting selects | — |
| Web UI Quick Start | A Strands agent with tools and no model setting | — |
| Workflow agent steps | The model comes from the `WORKFLOWS_AGENT_MODEL_ID` stack setting, which has no hook ARN beside it | — |
| Synthetic test-set generation in idp-cli bootstrap | The generator calls Bedrock through its own clients. With `--model-lambda-hook-arn` the configuration profile is still created and the test set is skipped, with a message saying so | — |
| Local class discovery and auto-split (SDK and CLI local mode) | Reads only the shipped defaults and an optional model id, and takes no hook ARN; run discovery against a stack to use the hook | — |
| `classification.split_then_classify.splitting.boundary_model` | Not a Bedrock call: an external model behind its own endpoint (backend `lambda` invokes a `GENAIIDP-` function directly) | — |
| `classification.split_then_classify.section_classification.decision_model` | Not a Bedrock call: an external model behind its own endpoint | — |
| `extraction.confidence.decision_model` | Not a Bedrock call: an external model behind its own endpoint | — |
| Knowledge Base query | Bedrock Knowledge Bases `retrieve_and_generate` is a managed retrieval service that calls its model itself | — |
| Blueprint mode (Bedrock Data Automation, Textract Insights) | A managed blueprint service runs OCR, classification and extraction itself | — |
| Bedrock Data Automation OCR backend (ocr.backend bda) | Bedrock Data Automation is a managed service that runs its own models on the document | — |
| SageMaker classification backend | Calls a SageMaker endpoint the deployment owns, not Bedrock | — |
| Section search embeddings (classification.section_vectors, #2176) | The stack pins one embedding model for its section vector index, because vectors from different models cannot be compared; no profile setting chooses the model, so there is no hook ARN to send the call to | — |
| Feature-platform extensions that call a model (PII anonymizer, data generator) | Separately deployed, with their own Bedrock clients and no hook setting | — |

These tables are written to match one source,
`lib/idp_common_pkg/idp_common/config/lambda_hook_coverage.py`, and
`scripts/tests/test_lambda_hook_coverage.py` fails when this page, that
inventory, the configuration model or the code that builds model clients
disagree.

### A denied direct call is an error, not a score

When any hookable setting of the profile, or a class-schema model key, is
`LambdaHook`, evaluation treats a **denied** model call as an error rather than as
a result. If the LLM judge's call, or a SEMANTIC field's embedding request, is
refused with `AccessDeniedException` or HTTP 403 (for example because
`evaluation.llm_method.model` was left on a Bedrock model while the deployment's
policy permits only the hook), the section's evaluation is marked failed with
`failure_type: model_call_failed` and the cause, instead of the field scoring 0 or
being compared as strings. The whole section is marked failed, including fields
that a deterministic method had scored, so the gap cannot be read as an accuracy.
The same applies when the judge is on the hook and the evaluation function is not
allowed to invoke it; the reason then says the LambdaHook function could not be
invoked. Every other failure keeps its previous handling: a throttle or timeout is
retried, and a validation error, a hook that runs and returns an error, or a reply
that cannot be used scores 0 (judge) or falls back to string equality (SEMANTIC). With no hookable setting on
`LambdaHook`, a denial is handled the same way as before too.
A SEMANTIC field compared through a hook is also marked failed when the hook's
reply does not follow [protocol version 2](#embedding-requests) or the hook has no
valid `model_lambda_hook_arn`.

## Hook-only profiles

Hooking only some calls is a supported configuration. A deployment where every
model call must go through the hook (for example, because a model gateway logs and
approves each request and direct Bedrock calls are denied) can make that a rule of
the configuration profile instead of something each editor has to remember:

```yaml
model_routing:
  require_lambda_hook: true
```

In the web UI this is **Require the LambdaHook for every model call** in the
**Model routing** section of the Configuration page. It is off by default, and with
it off nothing on this page changes.

### What a hook-only profile may not select

Saving a hook-only profile is refused when it selects any of the following, and the
refusal names each offending setting. The same check runs on every save path: the
Configuration page, the `updateConfiguration` API, `idp-cli config-validate`, and
`idp-cli config-upload` (with or without `--no-validate`).

- **A hookable setting that is not `LambdaHook`**, for every setting in the
  [Supported Steps](#supported-steps) table whose call the profile can make. A
  setting is not checked when its call cannot be made: the OCR model unless
  `ocr.backend` is `bedrock`; the combined or the split-then-classify models
  according to `classification.strategy`; the section-embeddings model unless
  `section_classification.method` is `embeddings`; the validation escalation model
  unless `fail_action` is `escalate`; the confidence models when
  `extraction.confidence.mode` is `off`; the chat model when `chat.enabled` is
  false; `evaluation.semantic_method.model_id` when no `SEMANTIC` field relies on
  it. An empty `extraction.validation.escalation_model` (escalate on
  `extraction.model`) or `extraction.confidence.escalation_model` (no escalation)
  is accepted. An empty value elsewhere means the step's default Bedrock model and
  is refused. `rule_validation.z3_rule_translator.model` (YAML or JSON only) is
  checked, because **Generate RuleJSON** otherwise uses its packaged Bedrock model.
  `rule_validation.z3_value_extraction.model` is not, because only the notebook
  or standalone Z3 engine reads it. Apart from chat and confidence, a step that is turned off
  (summarization, evaluation, rule validation) is still checked: the check skips a
  setting only where it is sure no call is made, and it does not try to prove that
  for those steps. Set them to `LambdaHook` as well.
- **`LambdaHook` with no hook ARN**: each `model_lambda_hook_arn` that a
  `LambdaHook` setting reads must be set.
- **A class-schema model override that is not `LambdaHook` or empty**: any of the
  keys in the schema-key table above, on a class or on a property.
- **An option whose model calls cannot use a hook**:

| Setting | Refused value | Why |
|---------|---------------|-----|
| `use_aws_blueprints` | `true` | Blueprint mode runs OCR, classification and extraction on a managed service that calls its own models |
| `ocr.backend` | `bda` | The Bedrock Data Automation OCR backend runs its own models on the document |
| `classification.section_vectors.enabled` | `true` | Section search embeds each section with the stack's pinned Bedrock embedding model, which no profile setting can route through a hook |

The settings a routing rule's `run_from` action
[overrides for a run](./review-routing.md#overriding-settings-for-the-run) are held
to the same rules, under the profile that run uses. So are the settings an
`override` action
[changes in the run in progress](./review-routing.md#overriding-settings-in-this-run).

Agentic extraction, SEMANTIC evaluation and classification by embeddings are
accepted, as long as their models are `LambdaHook`: they all have hook paths.

### Features turned off while the active profile is hook-only

These features call Bedrock directly and have no hook path yet. While the **active**
configuration profile is hook-only, the web UI does not offer them, and their routes
refuse a request with a message saying the active profile is hook-only, before any
model is called:

| Feature | Where it is refused |
|---------|---------------------|
| Quick Start | The agent chat routes, for a Quick Start turn |
| The agent companion chat | The agent chat routes, Agent Analysis jobs, and the MCP gateway's search tool |
| The error analyzer (Troubleshoot) | Agent Analysis jobs for the error analyzer agent |
| Multi-document discovery | Starting a multi-document discovery job (also refused when the target profile is hook-only) |
| The Knowledge Base query | The Knowledge Base query |
| Workflow agent steps | Each agent step of a workflow case, which refers the case |

The settings that belong only to these features
(`agents.chat_companion.model_id`, `agents.error_analyzer.model_id` and the
`discovery.multi_document` models) are not checked when a hook-only profile is
saved, because the features do not run; the Configuration page shows them disabled.
As a last line of defence, building any Strands agent on Bedrock is refused while
the active profile is hook-only, whichever route asked for it. An agent built for a
particular profile is also refused when that profile is hook-only, active or not:
agentic extraction and agentic policy discovery with a model other than
`LambdaHook`, and each cluster analysis of a multi-document discovery job.
Separately from those agent refusals, each step of a multi-document discovery
job that calls a model checks the job's profile before its call: the embedding
step, each cluster analysis and the save step's reflection report, of which only
the cluster analysis builds an agent. A profile made hook-only while a job runs
therefore stops that job at the next of those steps.
`scripts/tests/test_strands_agents_hook_only.py` scans the source for every
Strands agent and model it can find and fails on one whose model is not built in
one of these refusing places or on the hook; its docstring lists the shapes the
scan does not follow. Agentic extraction and agentic policy discovery check the
configuration they are already running with, so there is no separate read to
fail. When a profile cannot be read and no earlier reading is known, the other
refusals apply as well, with a message saying to retry (see
[What a hook-only profile does not do](#what-a-hook-only-profile-does-not-do)).

The other entries of [the table above](#model-calls-that-cannot-use-a-hook-yet)
need nothing from a hook-only profile: the review-agent settings are ignored, the
decision and boundary models call your own Lambda function rather than Bedrock, and
local SDK discovery, synthetic test-set generation and the SageMaker classifier run
outside the stack or are not selected by a profile.

⚠️ **The feature-platform extensions that call a model are not covered.** A
hook-only profile checks the model settings in the tables above when it is saved
and refuses the features listed here; it reads nothing of an extension's own.
The PII anonymizer's preprocessing hook runs in the processing of every document
whose profile names it in its `preprocessing` section, and it calls
`bedrock-runtime` itself, with its own client, on the model its hook entry's
`model_id` argument names (Claude Haiku 4.5 when the argument is not set). The
tokenizer the anonymizer uses in tokenize-and-restore mode holds its own
`bedrock-runtime` client too. A hook-only profile neither checks the hook's
arguments when it is saved nor refuses the hook while it runs, and the call does
not go through the profile's `LambdaHook`. The anonymizer's Config Pairing wizard
writes that model into the profile it derives in the redaction modes, and in
tokenize-and-restore mode when the LLM detection method is chosen, and in those cases
warns before saving when the base profile it starts from is hook-only. The data generator's feature API calls
Bedrock directly when it suggests scenario themes for a test set, outside any
profile. On a deployment that
must not call Bedrock directly, do not install the extensions that call a model,
or deny Bedrock to their functions' roles in IAM.

These rules are derived from the same inventory as the tables above,
`lib/idp_common_pkg/idp_common/config/hook_only.py` reading
`lambda_hook_coverage.py`, so a setting that gains a hook path moves out of these
lists in the same change. `lib/idp_common_pkg/tests/unit/config/test_hook_only.py`
fails when this section and that module disagree.

### What a hook-only profile does not do

- **It is not an IAM control.** It is a check when the profile is saved and a
  refusal at the routes above. A deployment that must never reach Bedrock should
  also deny it in IAM.
- **It does not follow a document to another profile.** A routing rule's
  [`run_from` action](./review-routing.md#running-a-document-again) can name a
  profile that isn't hook-only, and the save is accepted. That run uses the named
  profile's models, which can call Bedrock directly. Only an Admin can write such a
  rule. To keep the document on hooks, name a profile that is hook-only too.
- **The setting is not inherited from `default`.** A profile is hook-only only
  when its own configuration says so. A profile saved before the setting existed
  stays as it is when `default` is made hook-only, because it was never checked;
  save it with the setting on to make it hook-only. A profile created from
  `default` (Save as with a partial configuration) or reset to `default` takes
  `default`'s setting, and the first of these is checked when it is saved. A
  profile with nothing stored of its own (a name with no record, or a record
  that holds no settings) is `default` in every respect: the Configuration page
  shows `default`'s value, the profile list and the routes read it (multi-document
  discovery's check of the profile it saves into too), and making `default`
  hook-only restricts it within the 15 seconds below. Its first save starts from
  `default` and is checked, whoever makes it: the Configuration page, classes
  discovery, the BDA blueprint optimizer or `idp-cli bootstrap`. A class that one
  of those writers would add with a model override other than `LambdaHook` is
  refused, naming the profile and the setting, and the discovery job, the
  optimization result or the command reports the refusal; nothing is written.
- **Reset to default and restoring a revision are not checked.** Both copy a
  configuration that was checked when it was saved, and both are how an
  administrator gets out of a bad profile.
- **The routes read the active profile at most 15 seconds late, and by key
  only.** Each check reads the active-profile record and then that profile with
  `GetItem`, never a scan of the configuration table, so its cost does not grow
  with the number of profiles. Every deployment writes the active-profile record
  if it is missing. Should it still be missing, the features above are refused
  with a message asking you to activate a configuration profile once, because
  without it the check cannot tell that the active profile is not hook-only. The
  features are refused too when the active profile has nothing stored and the
  `default` profile it follows cannot be found, with a message asking you to update
  the stack, which restores `default`.
  These two refusals are unchanged by what follows: both come from a read that
  worked and found a record missing.
- **A read that fails uses the last state that was read.** When reading the
  active-profile record or the profile fails (a throttle or a network error, for
  example), the check answers with the last state that Lambda function read for
  that profile, however long ago, and does not read the active profile again
  until the 15 seconds have passed. When it is the active-profile record that
  cannot be read, the check cannot tell which profile is active, so the answer is
  the last state it read for the profile that was active then; a profile
  activated since is read once the record can be read again. When the function
  has read no state for the profile since it started, the features above are
  refused with a message saying the model-routing policy could not be confirmed
  and to retry, and they do not run. That refusal is told apart from the hook-only one: `startMultiDocDiscovery`
  and `queryKnowledgeBase` answer it with HTTP 503 and
  `errorType: "HookOnlyPolicyUnconfirmed"`, the streaming chat route with 503 and
  `Retry-After`, a chat turn on the REST route with the message as its reply,
  Agent Analysis jobs retry it before failing the job, workflow agent steps retry
  it before the case refers, the embedding, cluster analysis and save steps of a
  multi-document discovery job retry it three times before failing the job, and the MCP
  gateway's search tool replies with the message. The cost falls on deployments
  with no hook-only profile too: one of these features can be refused when the
  read fails before any state is known for the profile, typically on a function's
  cold start, and a retry once the read works succeeds. The same applies to
  multi-document discovery's check of the profile it saves into. A read that can
  never succeed (the function denied access to the configuration table, for
  example) is refused the same way, saying to retry, in a function that has
  read no state for the profile; one that read a state before the reads began
  failing keeps answering with that state. The function logs
  each failed read as `event=hook_only_state_unreadable` or
  `event=active_profile_setting_unreadable`, with the exception's type as
  `reason` and not its message, and for a DynamoDB access denial that type is
  the generic `ClientError`, so the line shows that a read failed rather than
  why.
- **The web UI decides from the profile list.** A user whose profile scope does
  not include the active profile still sees the features; their routes refuse.

## Configuration

### Web UI

1. Navigate to the **Configuration** page
2. Select the step you want to customize (e.g., Extraction)
3. In the **Model** dropdown, select **"LambdaHook"** (first option)
4. Enter your Lambda function ARN in the **Model Lambda hook ARN** field
5. Save the configuration

For **Classification** there is one *Model* dropdown per model call, and which
ones appear depends on **Strategy**: *Split and classify together (one call)*
(`strategy: combined` in the JSON and YAML views) shows one, and *Split first, then
classify each section* (`strategy: split_then_classify`) shows one under *Splitting*
and one under *Section classification*. Hooking only one of
the two leaves the other on its Bedrock model, which is a supported
configuration — the hook receives a different `context` for each, so one Lambda
can serve both.

### Config YAML

```yaml
extraction:
  model: "LambdaHook"
  model_lambda_hook_arn: "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-my-custom-extractor"
  temperature: 0.0
  system_prompt: "You are a document extraction expert..."
  task_prompt: "Extract the following attributes..."
```

### Lambda Function Naming Convention

Your Lambda function name **must start with `GENAIIDP-`**. This naming convention enables secure, scoped IAM permissions — the IDP stack's Lambda functions are granted `lambda:InvokeFunction` permission only for functions matching `GENAIIDP-*`.

**Valid examples:**
- `GENAIIDP-sagemaker-inference`
- `GENAIIDP-api-proxy`
- `GENAIIDP-custom-extraction`

**Invalid examples:**
- `my-custom-function` (missing `GENAIIDP-` prefix)
- `genaiidp-lowercase` (case-sensitive)

## Request Payload

Your Lambda function receives a **Converse API-compatible** payload:

```json
{
  "modelId": "LambdaHook",
  "messages": [
    {
      "role": "user",
      "content": [
        {
          "text": "Extract the following attributes from this Bank Statement document:\n\n..."
        },
        {
          "image": {
            "format": "jpeg",
            "source": {
              "s3Location": {
                "uri": "s3://working-bucket/temp/lambdahook/abc123.jpeg",
                "bucketOwner": "123456789012"
              }
            }
          }
        }
      ]
    }
  ],
  "system": [
    {
      "text": "You are a document extraction expert. Respond only with JSON..."
    }
  ],
  "inferenceConfig": {
    "temperature": 0.0,
    "maxTokens": 10000,
    "topK": 5
  },
  "context": "Extraction"
}
```

### Key Differences from Bedrock Converse API

1. **Images use S3 references** — To avoid the Lambda 6MB payload limit, inline image bytes are automatically uploaded to S3 and replaced with `s3Location` references. Your Lambda needs `s3:GetObject` permission on the working bucket.

2. **Documents use S3 references too** — A Converse `document` block (class,
   policy and auto-split discovery send the sample PDF this way) is uploaded to S3
   and replaced with `document.source.s3Location`; `format` and `name` are kept.
   A JSON payload cannot carry the bytes, so a document that cannot be staged
   fails the call rather than being sent inline. Processing functions stage in
   the working bucket and the discovery functions in the discovery bucket, both
   under `temp/lambdahook/`, so your Lambda needs `s3:GetObject` there (and
   `kms:Decrypt` on the stack's key). `idp-cli discover` and the SDK, run
   against a stack, stage in that stack's discovery bucket too, with your own
   credentials, so those need `s3:PutObject` on its `temp/lambdahook/` prefix
   and `kms:GenerateDataKey` on the key. Run another way, set `WORKING_BUCKET` or
   `DISCOVERY_BUCKET` to a bucket the hook can read. The stack expires what is
   staged under `temp/lambdahook/` in its working and discovery buckets after a
   day, noncurrent versions included, so the hook must read the object during
   the call rather than keep the reference for later.

   ```json
   {"document": {"format": "pdf", "name": "document_messages",
     "source": {"s3Location": {"uri": "s3://discovery-bucket/temp/lambdahook/abc123.pdf"}}}}
   ```

3. **`<<CACHEPOINT>>` tags are stripped** — These Bedrock-specific tags are removed from text content before sending to your Lambda.

4. **`context` field is added** — Indicates which stage is calling: `OCR`,
   `Classification`, `Splitting`, `SectionClassification`, `Extraction`,
   `Assessment` or `Summarization` for the pipeline steps;
   `Evaluation`, `RuleValidation`, `Z3ValueExtraction`, `Z3RuleTranslation`,
   `ClassesDiscovery`, `ClassesDiscoveryWithGroundTruth`, `AutoDetectSections`,
   `RulesDiscovery`, `discovery/reflection`, `CatalogMatch`, `SchemaAuthor` and
   `ChatWithDocument` for the others. A Chat with Document turn is not added to the
   document's metering, as with a Bedrock chat model. ⚠️ Classification contributes **three**
   possible values, because the context names the stage rather than the step. A
   `combined` configuration calls your hook with `Classification`; a
   `split_then_classify` configuration calls it with `Splitting` for the splitting call
   and `SectionClassification` for section classification, and never with
   `Classification`. A hook that branches on `context == "Classification"` falls
   through under split-then-classify — match all three.

## Expected Response

Your Lambda function must return a **Converse API-compatible** response:

```json
{
  "output": {
    "message": {
      "role": "assistant",
      "content": [
        {
          "text": "{\"account_number\": \"12345\", \"balance\": \"$1,250.00\"}"
        }
      ]
    }
  },
  "usage": {
    "inputTokens": 1500,
    "outputTokens": 200,
    "totalTokens": 1700
  }
}
```

### Response Fields

| Field | Required | Description |
|-------|----------|-------------|
| `output.message.role` | Yes | Must be `"assistant"` |
| `output.message.content[0].text` | Yes | The model's response text |
| `usage.inputTokens` | No | Input token count (for cost tracking) |
| `usage.outputTokens` | No | Output token count (for cost tracking) |
| `usage.totalTokens` | No | Total token count |

If `usage` is not provided, zeros will be recorded for metering. `usage` values must be
JSON numbers: metering sums and prices them, so non-numeric members (strings, booleans,
lists, objects) are ignored rather than recorded.

### Optional: structured OCR output (confidence + geometry)

For the **OCR** step, a hook may additionally return a top-level `textractBlocks`
object in **Amazon Textract response format** (a `DocumentMetadata` object plus a
`Blocks` list of `PAGE`/`LINE`/`WORD` blocks with `Confidence` and normalized
`Geometry.BoundingBox`). When present and non-empty, the OCR service persists it as
the page's `rawText.json` and `textConfidence.json` instead of the default "no
confidence data" placeholder, and folds it into the consolidated per-page
`pageData.json` (so the confidence/geometry surfaces in the Web UI page Visual
Editor). This carries real per-line/word OCR confidence into
**Assessment** (the `{OCR_TEXT_CONFIDENCE}` prompt placeholder used for extraction
confidence) and makes bounding-box **geometry** available for UI highlighting — the
same data the native Textract backend produces. Text-only hooks are unaffected
(they still get a text-only `pageData.json`). See the
[consolidated OCR page data](../lib/idp_common_pkg/idp_common/ocr/README.md#consolidated-ocr-page-data-pagedatajson)
docs for the `pageData.json` schema.

`Confidence` and `Geometry` are **independently optional** on every block, so a hook
contributes whatever its backend has. A block with no `Confidence` is reported as
`N/A` in the confidence table (not `0.0`), so a geometry-only backend does not
signal to the assessment model that every line was unreliable — see
**GENAIIDP-cohere-parse-hook**, which has geometry but no confidence.

A hook may also return `usage.pages` (in addition to / instead of token counts) to
enable per-page cost metering. See **GENAIIDP-mistral-ocr-hook** for a worked example.

## Protocol versions

Every request above is **protocol version 1**, and it carries no version field:
a hook written for it keeps receiving exactly that payload. A call the version 1
payload cannot express is sent as **protocol version 2**, which adds two
top-level fields:

| Field | Value | Meaning |
|-------|-------|---------|
| `protocolVersion` | `2` | Absent means version 1. Set per call, not per hook, so one hook can receive both |
| `operation` | `converse` (default) or `embed` | What the request asks for |

A hook written for version 1 ignores fields it does not know, so it may answer a
version 2 request as if it were a version 1 one. The accelerator therefore
requires every version 2 reply to **echo `protocolVersion: 2`**; a reply without
it fails the call with an error naming the hook, and is not retried. A version 1
hook that instead raises on a request it does not recognise (as
`GENAIIDP-bedrock-proxy` does on an `embed` request, which has no `messages`) is
a function error, which is retried with backoff like any other before the call
fails. To serve both versions from one function, branch on
`event.get("protocolVersion")` and `event.get("operation")`.

## Embedding requests

The embedding settings in the [Supported Steps](#supported-steps) table send an
`embed` request, one per text or image to embed:

```json
{
  "protocolVersion": 2,
  "operation": "embed",
  "modelId": "LambdaHook",
  "inputs": [
    {
      "image": {
        "format": "png",
        "source": {"s3Location": {"uri": "s3://working-bucket/temp/lambdahook/abc123.png"}}
      }
    }
  ],
  "inputType": "search_document",
  "context": "SectionClassification"
}
```

- **`inputs`** holds one object per vector to return. Each has a `text`, an
  `image` (a Converse image block passed by S3 reference, staged like the images
  above), or both. The accelerator sends one input per request today.
- **`inputType`** is the purpose the caller states — `search_document` for the
  section-embeddings references and SEMANTIC values, `search_query` for a section
  being classified, `clustering` for multi-document discovery. Cohere Embed reads
  it; a model that does not distinguish purposes can ignore it.
- **`context`** is `SectionClassification`, `Evaluation` or `discovery/embedding`.
  An image that cannot be staged (no staging bucket) fails the call, rather than
  being sent inline.

The reply must echo the version and return one vector per input, in order:

```json
{
  "protocolVersion": 2,
  "embeddings": [[0.0123, -0.0456, 0.0789]],
  "usage": {"inputTokens": 12}
}
```

A reply without `protocolVersion: 2`, without an `embeddings` list, with a
different number of vectors than inputs, or with a vector that is not a non-empty
list of finite numbers fails the request with an error naming the hook. In
SEMANTIC evaluation, with a hook in the profile, such a reply — or a hook model
with no valid `model_lambda_hook_arn` — marks the section's evaluation failed
(`failure_type: model_call_failed`) rather than comparing the values as strings.
A hook that runs and raises keeps the fallback to string equality, as described
under [A denied direct call is an error, not a score](#a-denied-direct-call-is-an-error-not-a-score).

`usage` is optional. Section classification and SEMANTIC evaluation meter each
request under `<context>/lambda_hook/<function name>` from its `inputTokens`;
multi-document discovery records no metering for its embeddings, on the hook or
on Bedrock.

Every vector one feature compares must come from the same model, because cosine
similarity between two models' vectors means nothing: section classification
compares a section with reference vectors it embedded through the same hook, and
caches those per hook ARN. Pick the hook's model once; changing it invalidates
the `temperature` fitted for section classification by embeddings, as changing a
Bedrock embeddings model does.

```yaml
classification:
  split_then_classify:
    section_classification:
      method: embeddings
      embeddings:
        model: "LambdaHook"
        model_lambda_hook_arn: "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-bedrock-embeddings-proxy"
evaluation:
  semantic_method:
    model_id: "LambdaHook"
    model_lambda_hook_arn: "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-bedrock-embeddings-proxy"
discovery:
  multi_document:
    embedding_model_id: "LambdaHook"
    model_lambda_hook_arn: "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-bedrock-embeddings-proxy"
```

`discovery.multi_document.model_lambda_hook_arn` is also the hook of the
reflection report when `analysis_model_id` is `LambdaHook`, which receives a
version 1 Converse request; a function serving both branches on `operation`.
`analysis_model_id: LambdaHook` is refused until the cluster analysis agent takes
a hook, so a job started through `startMultiDocDiscovery` sends it only the
embed requests; the reflection's hook branch remains for a profile stored or
written past those checks. The
multi-document embed function stages images in the discovery bucket under
`temp/lambdahook/`, so the hook needs `s3:GetObject` there as well.

## Converse requests with tools

**Agentic extraction** (`extraction.mode: advanced`) and **agentic policy
discovery** (`discovery.rules.agentic.enabled`) run a Strands agent that calls
tools over several turns. With `extraction.model` (or `discovery.rules.model`)
set to `LambdaHook`, every turn of that agent is sent to the hook as a protocol
version 2 `converse` request, and no Bedrock model is called. The request is the
Converse request the agent would have sent Bedrock, with the whole conversation
so far:

```json
{
  "protocolVersion": 2,
  "operation": "converse",
  "modelId": "LambdaHook",
  "messages": [
    {"role": "user", "content": [
      {"text": "Extract ..."},
      {"image": {"format": "png", "source": {"s3Location": {"uri": "s3://working-bucket/temp/lambdahook/abc.png"}}}}
    ]},
    {"role": "assistant", "content": [
      {"toolUse": {"toolUseId": "tooluse_1", "name": "extraction_tool", "input": {"extraction": {"InvoiceNumber": "INV-7"}}}}
    ]},
    {"role": "user", "content": [
      {"toolResult": {"toolUseId": "tooluse_1", "content": [{"text": "Extraction succeeded, the data format is correct"}]}}
    ]}
  ],
  "system": [{"text": "You are a useful assistant ..."}],
  "inferenceConfig": {"temperature": 0.0},
  "toolConfig": {
    "tools": [{"toolSpec": {"name": "extraction_tool", "description": "...", "inputSchema": {"json": {}}}}],
    "toolChoice": {"auto": {}}
  },
  "context": "Extraction"
}
```

- **`messages`** carries every turn: the assistant's `toolUse` blocks and the
  `toolResult` blocks answering them, whose content can include an image (the
  `view_image` tool returns one). Images and documents are passed by S3
  reference in every turn; the same page re-sent on a later turn reuses its first
  upload.
- **`toolConfig`** holds the agent's tool specs and `toolChoice` unchanged.
- **`inferenceConfig`** carries the sampling settings; `maxTokens` is sent only
  when the caller sets one, because the accelerator does not know which model the
  hook calls. A hook should apply its model's output limit when it is absent.
- **`context`** is `Extraction`, `ExtractionEscalation` (the validation
  escalation in agentic mode) or `RulesDiscovery`.
- Bedrock-only parts of the request are not sent: `cachePoint` blocks, the
  guardrail and the service tier.

The reply is a Converse response with the version echoed:

```json
{
  "protocolVersion": 2,
  "output": {"message": {"role": "assistant", "content": [
    {"toolUse": {"toolUseId": "tooluse_2", "name": "view_buffer_data", "input": {}}}
  ]}},
  "stopReason": "tool_use",
  "usage": {"inputTokens": 1500, "outputTokens": 200, "totalTokens": 1700}
}
```

**`stopReason` is required and must be accurate.** The agent runs the requested
tools and sends the next turn on `tool_use`, finishes on `end_turn`, and treats
`max_tokens` as a truncated answer (agentic extraction's existing handling); a
reply without a valid `stopReason`, without `protocolVersion: 2`, without an
assistant message, with a `toolUse` block lacking `toolUseId`, `name` or an
object `input`, or with `tool_use` and no `toolUse` block fails the run with an
error naming the hook. A hook written for protocol version 1 is therefore refused
rather than read as a final answer. Each turn is metered under
`<context>/lambda_hook/<function name>` from its `usage`.

A `toolResult` block keeps its `status` (`success` or `error`); Bedrock accepts
it for Claude models only, so a hook forwarding to another model drops it (the
sample does). Images are fitted to Bedrock's request size before staging, as for
a Bedrock agent. A turn is not started in the last seconds of the extraction
Lambda's invocation, but one already started runs to its end, and a throttled or
failed turn is retried by the agent's own retry ladder, not by a second ladder
per turn: a Lambda throttle, service error or resource conflict, an unhandled
function error (a crash or timeout of the hook) and a dropped connection are
retried by that ladder. An unhandled function error (any exception your hook
does not catch, which Lambda reports as `Unhandled`) is re-invoked once at once
and then fails the turn without further retries, so a hook that always fails is
not retried for the length of the workflow; a refused reply is not retried. Each turn is metered with `requests` and any unit the hook reports, as
a version 1 call is.

The hook returns one reply per turn; streaming is not part of the protocol. The
payload limit of a Lambda invocation (6 MB) applies to the whole conversation,
images excluded since they travel by reference; a very long agent run on a large
document can reach it. Agentic policy discovery stages its policy document in the
discovery bucket. The other Strands agents (Quick Start, the agent companion
chat, the error analyzer, the multi-document cluster analysis) still call Bedrock
directly; see the table above.

## Sample Lambda Functions

Ready-to-deploy sample Lambda hook functions are provided in [`samples/lambda-hook-inference/`](../samples/lambda-hook-inference/):

| Sample | Description |
|--------|-------------|
| **GENAIIDP-bedrock-proxy** | Forwards to Bedrock Converse API — use as a starting template for custom hooks with pre/post processing |
| **GENAIIDP-sagemaker-hook** | Calls a SageMaker real-time inference endpoint — shows format conversion between Converse API and SageMaker |
| **GENAIIDP-chandra-ocr-hook** | Calls the [Datalab Chandra OCR 2](https://github.com/datalab-to/chandra) hosted API for high-quality OCR — converts page images to structured Markdown, JSON, or HTML |
| **GENAIIDP-mistral-ocr-hook** | Calls the hosted [Mistral OCR](https://mistral.ai/news/ocr-4/) API for high-quality OCR — returns Markdown **plus per-word confidence and bounding-box geometry** (Textract format) for explainability, with per-page cost metering. Fully serverless |
| **GENAIIDP-cohere-parse-hook** | Calls the hosted [Cohere Parse](https://cohere.com/blog/parse) API for low-cost OCR ($1.50 / 1,000 pages) — converts Cohere's HTML tables to Markdown pipe tables and returns **table/figure bounding boxes**, but **no confidence scores** (Parse provides none). Fully serverless |
| **GENAIIDP-bedrock-embeddings-proxy** | Answers protocol version 2 `embed` requests with a Bedrock embeddings model (Cohere Embed v4, US profile, by default; set `TargetModelId` elsewhere); see [Embedding requests](#embedding-requests) |
| **GENAIIDP-bedrock-converse-v2-proxy** | Forwards protocol version 2 `converse` requests (agentic extraction and agentic policy discovery) to Bedrock Converse unchanged and echoes the version; answers version 1 requests too. See [Converse requests with tools](#converse-requests-with-tools) |
| **GENAIIDP-w2-copy-consistency** | **Assessment** hook (not OCR): deterministically flags Form-W2 fields that disagree across duplicate copies of the same employee on one page (hand-filled Copy B vs Copy C). Pure Python comparison — no LLM call, no added inference cost. No-op passthrough for every other document class |

Each sample includes:
- Well-commented Python code with clearly marked customization points
- A SAM template (`template.yaml`) for one-click deployment with proper IAM permissions
- S3 image download handling (since images arrive as S3 references)

```bash
# Deploy the samples
cd samples/lambda-hook-inference
sam build && sam deploy --guided --stack-name GENAIIDP-lambda-hooks
```

See the [samples README](../samples/lambda-hook-inference/README.md) for full deployment instructions.

## Chandra OCR Integration

[Chandra OCR 2](https://github.com/datalab-to/chandra) by [Datalab](https://www.datalab.to) is a state-of-the-art VLM-based OCR model that converts images into structured Markdown, JSON, or HTML. It supports 90+ languages, math, tables, forms (including checkboxes), handwriting, and complex layouts.

The **GENAIIDP-chandra-ocr-hook** sample integrates the Datalab hosted API with the LambdaHook feature for OCR. The Datalab API uses an asynchronous pattern:

1. **Submit**: `POST /api/v1/convert` with the page image (multipart form) → returns a `request_check_url`
2. **Poll**: `GET request_check_url` until `status: "complete"` → returns OCR result

### Configuration

```yaml
ocr:
  backend: bedrock
  model_id: "LambdaHook"
  model_lambda_hook_arn: "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-chandra-ocr-hook"
```

### Deployment

```bash
cd samples/lambda-hook-inference/GENAIIDP-chandra-ocr-hook
sam build
sam deploy --guided \
  --stack-name GENAIIDP-chandra-ocr-hook \
  --parameter-overrides \
    IDPWorkingBucket=<your-idp-working-bucket-name> \
    CustomerManagedEncryptionKeyArn=<your-kms-key-arn> \
    ChandraApiKey=<your-datalab-api-key>
```

**Getting an API key**: Sign up at [datalab.to](https://www.datalab.to) to get your API key.

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `CHANDRA_API_KEY` | (required) | Datalab API key |
| `CHANDRA_API_URL` | `https://www.datalab.to` | Datalab API base URL |
| `OUTPUT_FORMAT` | `markdown` | Output format: `markdown`, `json`, or `html` |
| `CONVERSION_MODE` | `accurate` | Quality mode: `fast`, `balanced`, or `accurate` |
| `POLL_INTERVAL` | `3` | Seconds between polling attempts |
| `MAX_POLL_ATTEMPTS` | `60` | Maximum polling attempts before timeout |

### Local Testing

Test locally before deploying:

```bash
cd samples/lambda-hook-inference/GENAIIDP-chandra-ocr-hook
pip install pdf2image Pillow
export CHANDRA_API_KEY="your-api-key"
python test_local.py ../../insurance_package.pdf --pages 1,2
```

## Mistral OCR Integration

[Mistral OCR 4](https://mistral.ai/news/ocr-4/) is a document-understanding model
that returns markdown-structured text together with paragraph-level bounding boxes,
typed-block classification, and per-page / per-word confidence scores across 170
languages. The **GENAIIDP-mistral-ocr-hook** sample calls the hosted Mistral OCR
API (`POST https://api.mistral.ai/v1/ocr`, Bearer-key auth) — fully serverless, no
SageMaker endpoint or GPU required.

This hook is the reference implementation of the [structured OCR output](#optional-structured-ocr-output-confidence--geometry)
pattern: it requests `include_blocks=true` and `confidence_scores_granularity=word`,
then translates Mistral's response into Amazon Textract block format (normalizing
the pixel bounding boxes against page dimensions to Textract's 0–1 scale) and returns
it under `textractBlocks`. The result: OCR confidence flows into Assessment and bounding-box
geometry is available to the UI, just like the native Textract backend.

### Configuration

```yaml
ocr:
  backend: bedrock
  model_id: "LambdaHook"
  model_lambda_hook_arn: "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-mistral-ocr-hook"
```

**Getting an API key**: Sign up at [console.mistral.ai](https://console.mistral.ai) to get your API key, provided as `MistralApiKey` at deploy time.

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `MISTRAL_API_KEY` | (required) | Mistral API key (Bearer token) |
| `MISTRAL_API_URL` | `https://api.mistral.ai/v1/ocr` | Mistral OCR endpoint |
| `MISTRAL_OCR_MODEL` | `mistral-ocr-latest` | OCR model id |
| `INCLUDE_BLOCKS` | `true` | Request paragraph bounding boxes (geometry) |
| `CONFIDENCE_GRANULARITY` | `word` | Confidence granularity: `word` or `page` |
| `REQUEST_TIMEOUT` | `120` | Per-request timeout (seconds) |

### Cost metering

The hook returns `usage.pages` (from Mistral's `usage_info.pages_processed`). Add a
pricing entry keyed on `lambda_hook/<function-name>` (Mistral OCR list price is
$4 / 1,000 pages):

```yaml
  - name: lambda_hook/GENAIIDP-mistral-ocr-hook
    units:
      - name: pages
        price: "0.004"
```

The `lambda_hook/` prefix matches the metering key the pipeline emits
(`{context}/lambda_hook/{function-name}` — see
[Metering and Cost Tracking](#metering-and-cost-tracking) below). A key of just
`GENAIIDP-mistral-ocr-hook` also resolves, because the lookup walks the
`/`-delimited suffixes of the metering key, but the prefixed form is what
`config_library/pricing.yaml` ships and is unambiguous.

### Local Testing

```bash
cd samples/lambda-hook-inference/GENAIIDP-mistral-ocr-hook
pip install pdf2image Pillow
export MISTRAL_API_KEY="your-api-key"
python test_local.py ../../insurance_package.pdf --pages 1,2   # markdown + confidence + geometry
python test_translation.py                                     # offline unit tests (no API/AWS)
```

## Cohere Parse Integration

[Cohere Parse](https://cohere.com/blog/parse) (`parse-v5.0`) is a 2.3B-parameter
vision language model that converts document images into Markdown, with tables as
HTML and bounding boxes on tables and figures. The
**GENAIIDP-cohere-parse-hook** sample calls the hosted Parse API
(`POST https://api.cohere.com/v2/parse`, Bearer-key auth) — fully serverless, no
SageMaker endpoint or GPU required. At **$1.50 / 1,000 pages** it is the cheapest
of the OCR hooks (2.7× cheaper than Mistral OCR, the same list price as Textract
`DetectDocumentText`).

### What it does and does not give you

| | Cohere Parse hook | Mistral OCR hook |
|---|---|---|
| OCR confidence | **none** — Parse returns no scores | per LINE and per WORD |
| Geometry | tables and figures only | paragraph-level, all text |
| Tables | HTML → converted to Markdown pipe tables | Markdown |
| Languages | 9 stable, others zero-shot | 170 |
| API accepts | images only (no PDF) | images or PDF |
| List price / page | $0.0015 | $0.004 |

**The confidence gap is the thing to decide on.** With no OCR scores, the
`{OCR_TEXT_CONFIDENCE}` placeholder reports `N/A` per line, so
[Assessment](./extraction-and-confidence.md) cannot ground extraction confidence
in OCR quality — confidence comes from the assessment model alone. Don't tune HITL
thresholds against OCR confidence on this backend. Use the Mistral hook if that
grounding matters to you.

**HTML tables are converted to Markdown by default.** Parse emits tables as HTML;
the accelerator's deterministic table parser (agentic extraction) reads Markdown
pipe tables. Without conversion every table would silently fall back to pure-LLM
extraction and lose the row-completeness guarantee — so the hook converts them
(`CONVERT_HTML_TABLES=false` to opt out). `colspan` is expanded into the first
spanned column. A table Markdown *cannot* represent faithfully — one using
`rowspan`, or a nested table — is left as raw HTML rather than converted: Markdown
has no vertical span, so the covered rows would each lose a cell and every later
value would shift one column left, landing under the wrong header with a plausible
cell count and no warning. A pipe inside a cell becomes U+2502 (│) rather than an
escaped `\|`, because the deterministic table parser splits on a bare `|` and would
otherwise gain a phantom column and truncate the row's last value.

**Geometry.** The hook requests `output_format=blocks` and attaches each table's
or figure's normalized box to every line derived from it. The OCR service
recognizes a box shared across lines as paragraph-level geometry
(`geometrySource: "paragraph"`), so tables and figures highlight in the Web UI
Visual Editor while body text has no overlay. Parse's pixel `bounding_box` is
ignored — normalizing it would require source-image dimensions the response does
not carry.

### Configuration

```yaml
ocr:
  backend: bedrock
  model_id: "LambdaHook"
  model_lambda_hook_arn: "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-cohere-parse-hook"
  # Required when moving an existing config from Textract to any OCR LambdaHook:
  task_prompt: |
    Extract all text from this document image. Preserve the layout, including
    paragraphs, tables, and formatting.
    {DOCUMENT_IMAGE}
```

⚠️ **Switching an existing profile from `backend: textract` needs `{DOCUMENT_IMAGE}`
in `ocr.task_prompt`.** A Textract-based profile has no reason to carry the
placeholder, and config validation rejects the save without it (correctly — the
hook would receive no image). Note that the error message's suggestion to "remove
task_prompt to use system defaults" does **not** resolve it when the stack's
`default` profile is itself Textract-based, because the inherited default has no
placeholder either. Set it explicitly, as above.

**Getting an API key**: Sign up at [dashboard.cohere.com](https://dashboard.cohere.com/api-keys) to get your API key, provided as `CohereApiKey` at deploy time.

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `COHERE_API_KEY` | (required) | Cohere API key (Bearer token) |
| `COHERE_API_URL` | `https://api.cohere.com/v2/parse` | Parse endpoint |
| `COHERE_PARSE_MODEL` | `parse-v5.0` | Parse model id |
| `OUTPUT_FORMAT` | `blocks` | `blocks` (table/figure geometry) or `markdown` (no usable geometry) |
| `CONVERT_HTML_TABLES` | `true` | Convert HTML tables to Markdown pipe tables |
| `MAX_RETRIES` | `2` | Retry attempts for 429 / 5xx / timeout / connection errors |
| `RETRY_BASE_DELAY` | `1` | Initial backoff in seconds, doubled per attempt |
| `REQUEST_TIMEOUT` | `120` | Per-request timeout (seconds) |

### Service limits and latency

Images only (`document.type: "image_url"`; PDFs are not accepted — fine, since the
accelerator sends page images), 20 MB / 50 megapixels per image, and a flat
**500 requests/minute** for trial *and* production keys, hence the built-in
429/5xx retry with exponential backoff. Trial keys are additionally capped at
1,000 calls/month. Headers, footers and font hierarchy are not identified, and
charts get a description rather than extracted data series.

⚠️ **The hosted API is slow per page.** Measured on a bank statement page:
**~50–90 seconds per page**, and it does not improve with a smaller image (150 dpi
took 55.6s, 300 dpi took 50.9s — the cost is model time, not upload). The blog's
"4.5 pages/second" is a *self-hosted 8×H100 vLLM* figure and does not describe the
hosted API.

Two consequences:

- The pipeline waits up to 900s for a hook (see the LambdaHook read-timeout note
  in the CHANGELOG). Older releases waited only 60s — the boto3 default — and
  would abandon then re-invoke a slow hook, re-running the paid Cohere call while
  the first was still going. If you are on a release before that fix, this hook
  will not complete.
- Cohere Parse's output is not deterministic: repeat calls on the same page
  returned differing block counts and one transcribed an account number
  differently between runs. Don't expect byte-identical OCR across runs.

### Cost metering

The hook returns `usage.pages` (from Parse's `meta.billed_units.pages`).
`config_library/pricing.yaml` ships the entry:

```yaml
  - name: lambda_hook/GENAIIDP-cohere-parse-hook
    units:
      - name: pages
        price: "0.0015"
```

The $1.50 / 1,000 pages figure comes from the [Parse announcement](https://cohere.com/blog/parse)
("access Parse through the Cohere API for just $1.50 per 1,000 pages"), not from
[cohere.com/pricing](https://cohere.com/pricing), which lists no per-page rate for
Parse — it prices Model Vault per dedicated instance ($4.00/hr Medium, $7.00/hr XL).
**Confirm the current rate against your own Cohere invoice**, and override this
entry if you self-host on Model Vault or SageMaker, where cost is per
instance-hour rather than per page.

### Local Testing

```bash
cd samples/lambda-hook-inference/GENAIIDP-cohere-parse-hook
export COHERE_API_KEY="your-api-key"
python test_local.py ../../old_cal_license.png   # markdown + table/figure geometry
python test_translation.py                       # offline unit tests (no API/AWS)
```

### Self-hosting option

Parse is also offered on **Amazon SageMaker** and Cohere's Model Vault (it is not
on Amazon Bedrock). A SageMaker deployment keeps document images inside your own
account and VPC, and Cohere quotes 23–61% lower cost at sustained GPU
utilization. That is a different hook — start from
[`GENAIIDP-sagemaker-hook`](../samples/lambda-hook-inference/GENAIIDP-sagemaker-hook/)
and reuse this hook's response translation.

## Example Implementations

The following examples show how to build Lambda hooks for various inference providers. For deployable versions, see the samples above.

### SageMaker Endpoint

```python
import json
import boto3

sagemaker_runtime = boto3.client('sagemaker-runtime')
s3_client = boto3.client('s3')

def lambda_handler(event, context):
    """Proxy inference to a SageMaker endpoint."""
    
    # Extract prompts from Converse-compatible payload
    system_text = event['system'][0]['text']
    user_content = event['messages'][0]['content']
    
    # Build prompt for your model
    user_text = ""
    images = []
    for item in user_content:
        if 'text' in item:
            user_text += item['text']
        elif 'image' in item:
            # Download image from S3
            s3_uri = item['image']['source']['s3Location']['uri']
            bucket, key = s3_uri.replace('s3://', '').split('/', 1)
            img_data = s3_client.get_object(Bucket=bucket, Key=key)['Body'].read()
            images.append(img_data)
    
    # Format for your SageMaker model
    payload = {
        "inputs": f"{system_text}\n\n{user_text}",
        "parameters": {
            "temperature": event.get('inferenceConfig', {}).get('temperature', 0.0),
            "max_new_tokens": event.get('inferenceConfig', {}).get('maxTokens', 4096),
        }
    }
    
    response = sagemaker_runtime.invoke_endpoint(
        EndpointName='my-model-endpoint',
        ContentType='application/json',
        Body=json.dumps(payload)
    )
    
    result = json.loads(response['Body'].read())
    
    return {
        "output": {
            "message": {
                "role": "assistant",
                "content": [{"text": result['generated_text']}]
            }
        },
        "usage": {
            "inputTokens": result.get('input_tokens', 0),
            "outputTokens": result.get('output_tokens', 0),
            "totalTokens": result.get('total_tokens', 0),
        }
    }
```

## IAM Permissions

### Your Lambda Function Needs

Your custom Lambda function needs read access to the IDP working bucket (for S3-referenced images):

```json
{
  "Effect": "Allow",
  "Action": ["s3:GetObject"],
  "Resource": "arn:aws:s3:::idp-working-bucket-*/temp/lambdahook/*"
}
```

### IDP Stack Grants

The IDP stack automatically grants its Lambda functions:
- `lambda:InvokeFunction` on `arn:aws:lambda:*:*:function:GENAIIDP-*`
- `s3:PutObject` on the working bucket `temp/lambdahook/` prefix (for image uploads)

## Error Handling

The Lambda Hook includes built-in retry logic:
- **Transient errors** (throttling, timeout): Retried with exponential backoff (same as Bedrock)
- **Function errors**: Retried for unhandled exceptions (cold start issues, etc.)
- **Permanent errors**: Raised immediately (invalid ARN, missing permissions, etc.)

One request makes at most `max_retries + 1` invocations of your hook, whatever mix of
these failures it meets, where `max_retries` is the IDP Bedrock client's retry count
(7 unless the caller sets another, so at most 8 invocations). An agent turn
([Converse requests with tools](#converse-requests-with-tools)) is retried
differently: by the agent's own retry ladder, one invocation per attempt within
its backoff allowance, so the number of invocations per turn depends on that
allowance rather than on `max_retries`; agentic policy discovery also keeps
Strands' own throttle retries. Each retry re-runs whatever the hook charges for, so the
bound is worth knowing when you price a hook. A function error followed by a
throttle or a timeout used to be retried at more than one level at once: measured,
one request could make 40 invocations at the default retry count.

The client publishes `LambdaHookRequestsFailed` to CloudWatch once for each request
that ends in failure, after its retries, and never for one that recovers. A request
that met a function error used to be counted several times over, up to 11 times for
one request at the default retry count.

## Metering and Cost Tracking

Lambda Hook invocations are tracked in the document's metering data under:
```
{context}/lambda_hook/{function-name}
```

For example, a hook configured as
`arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-extractor` is metered as
`Extraction/lambda_hook/GENAIIDP-extractor`.

Note that the key carries the **bare function name**, not the ARN you configured
in `model_lambda_hook_arn` — the ARN is normalized down to the function name (any
alias or version qualifier is dropped as well). This matters for pricing. An ARN
embeds an account id and a region, so a pricing entry keyed on one could never
ship as a default and would break the moment the stack was redeployed into another
account. An ARN also delimits the function name with `:` rather than `/`, and the
pricing lookup resolves a key by walking the `/`-delimited suffixes of the metering
key — so an ARN-keyed metering row is simply unpriceable, and both shipped hook
rows recorded a NULL cost until this was fixed
(GitHub issue [#926](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/926)).

Token usage from the Lambda response's `usage` field is included in metering for cost calculations.

## Limitations

1. **Lambda payload limit**: The 6MB synchronous invocation payload limit is mitigated by uploading images to S3, but extremely large text content (>5MB of text alone) may still hit the limit.
2. **Lambda timeout**: Lambda functions have a maximum timeout of 15 minutes. For very large documents, consider chunking.
3. **Cold starts**: Lambda cold starts add latency to the first invocation. Use provisioned concurrency for consistent performance.
4. **No cachePoint support**: Bedrock's prompt caching feature is not available with Lambda hooks.
5. **No guardrails**: Bedrock Guardrails are not applied to Lambda hook invocations.