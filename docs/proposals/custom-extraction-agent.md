Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Proposal: a `custom` extraction mode that calls a customer's own agent

**Status:** proposed. This is a design only, and nothing in it is built. It answers the
five questions that
[issue #2877](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2877)
left open. Building the mode is planned for a later release.

Advanced extraction runs one built-in agent. A configuration profile can change that
agent's task prompt, its model, its shard limits and some of its tool settings. It cannot
change the agent's core instructions, its tools, when it asks follow-up questions, or how
several agents divide the work. This proposal adds a third value for `extraction.mode`,
`custom`, beside `simple` and `advanced`. For each section, the pipeline sends a
customer-owned agent the locations of that section's pages, the class schema and the
profile's settings for the agent. It takes back JSON, validates it against the class
schema, and from then on treats the result like a result from either built-in mode.
Confidence, review, evaluation, reporting and Test Studio therefore work unchanged, and
a custom agent can be compared with the built-in ones on the same test set.

Throughout this page, **verified** means "checked against the code on `develop` when
this was written", with the file named. **Proposed** means a decision this design makes.

---

## 1. What exists today

These are the facts the design builds on. All of them are verified.

- **Mode selection.** `extraction.mode` accepts only `simple` and `advanced`
  (`ExtractionConfig` in `lib/idp_common_pkg/idp_common/config/models.py`). Whenever it
  is set it decides `agentic.enabled`.
- **The per-section path.** Pipeline mode extracts each section inside the
  `ProcessSections` Map of `patterns/unified/statemachine/workflow.asl.json`.
  `ExtractionPlanStep` (the shard runtime in `plan` mode) decides whether a section is
  sharded. A Choice then runs either `ExtractionShardMap`, a distributed Map of shard
  tasks, or `ExtractionStep`, the extraction Lambda. `PostExtractionHook` and the
  assessment step follow. The extraction Lambda has a 900-second timeout. Its retriers
  give a Lambda timeout or an out-of-memory kill one attempt only, because neither is
  transient (#917). They retry `TransientError`, throttling and Lambda service errors
  with backoff.
- **A section that already has a result is not extracted again.** The extraction
  Lambda (`patterns/unified/src/extraction_function/index.py`) skips any section whose
  `extraction_result_uri` is set. The assessment step skips any section whose result
  already carries `explainability_info`.
- **Results live in S3.** Results are written to S3, and the section carries only the
  URI. `inference_result` holds the values, and `explainability_info` holds per-field
  confidence with thresholds attached by `enrich_assessment_with_thresholds`.
- **Schema validation.** `idp_common.extraction.validation.validate_extraction` already
  validates a result against the full JSON Schema, including `format`, collects every
  violation with a readable path, and backs the escalation gate.
- **The model-call hook.** `model: LambdaHook` replaces one model call. The pipeline
  invokes a function whose name starts with `GENAIIDP-`, sends it a Converse-shaped
  request, and expects a Converse-shaped reply with an optional `usage` block, which is
  metered under `<context>/lambda_hook/<function-name>`
  ([Lambda Hook Inference](../lambda-hook-inference.md)). The request carries a
  `protocolVersion` field, and a version 2 reply must echo it back.
- **Pipeline hooks.** A pipeline hook is a Lambda the `PipelineHooksDispatcherFunction`
  calls at a named point. Its `lambda:InvokeFunction` permission covers only functions
  tagged `idp:feature-id` or named `GENAIIDP-*`. A hook may return an
  `updatedDocument`, and the dispatcher refuses any change to the document's identity,
  any change to `config_version`, and any inline document over 5 MB
  ([Feature Platform: pipeline hooks](../feature-platform.md#pipeline-hooks)).
- **Long-running tasks.** The workflow already waits for a callback: Blueprint mode's
  `InvokeDataAutomationStep` is a `lambda:invoke.waitForTaskToken` task with a timeout
  set from a stack parameter.

## 2. The configuration (proposed)

```yaml
extraction:
  mode: custom
  custom:
    target: arn:aws:lambda:us-east-1:111122223333:function:GENAIIDP-my-extractor
    invocation: sync            # sync | callback
    timeout_seconds: 840        # sync: under the extraction Lambda's 900 s
                                # callback: up to custom.max_callback_seconds
    settings:                   # opaque to IDP, passed to the agent as-is
      model: us.anthropic.claude-sonnet-5
      instructions_version: "2"
    on_invalid: fail            # fail | review
    pass_ocr_text: true
    pass_images: true
```

`settings` is the agent's own configuration. IDP stores it in the profile and passes it
through, so customers can change the agent's behaviour per profile without redeploying
it. Everything outside `settings` is read by IDP. The configuration validator refuses
`mode: custom` without a `target`, refuses a target that is not a `GENAIIDP-` function or
a tagged feature function (see section 4), and refuses `invocation: callback` with
`timeout_seconds` above the stack's maximum.

Confidence keeps its existing controls. With `confidence.mode: separate`, the standalone
assessment step scores the custom agent's values exactly as it scores a Simple-mode
result. With `integrated`, the agent may return confidence itself (see section 6), and a
result without it falls back to the assessment step. With `off`, no confidence is
computed.

## 3. Question 1: where the agent runs, and the call contract

**Decision: the contract is defined once and carried over two transports. A synchronous
Lambda call is the default; a callback carries any agent that needs longer than a Lambda
call allows.**

The extraction step owns the call in both cases. That keeps the result handling in one
place: validation, writing to S3, metering and the skip-on-retry rule.

- **`sync`.** The extraction Lambda invokes the target with `RequestResponse` and waits.
  This covers an agent that runs in Lambda and finishes within the extraction Lambda's
  own time limit. `timeout_seconds` must leave the extraction Lambda time to validate
  and write the result, so it is capped below 900 seconds. The agent itself may be
  anything that answers within the time: one Strands agent, a supervisor with
  sub-agents, a LangGraph graph, or a thin proxy to a service the customer already
  runs.
- **`callback`.** For an agent that runs longer, for example on Amazon Bedrock AgentCore
  Runtime, in its own Step Functions workflow, or on a container service, the
  `ProcessSections` Map gains a Choice branch for `mode: custom` with
  `invocation: callback`. The branch runs a `lambda:invoke.waitForTaskToken` task, as
  `InvokeDataAutomationStep` does. A small IDP-owned starter Lambda receives the task
  token, sends the agent the request (directly, or through the customer's starter
  function when the target is not a Lambda), and returns. The agent finishes by calling
  `SendTaskSuccess` with the response body, or `SendTaskFailure`. The task's
  `TimeoutSeconds` comes from `timeout_seconds`, bounded by a new stack parameter. The
  branch then rejoins `ExtractionStep` with the agent's reply in its input, so the
  extraction Lambda validates and stores the reply exactly as it does on the sync path.
  The Lambda makes no model call in that case.

Callback requires the state machine change, so it is phase 2. Sync works with the
existing state machine, because the extraction Lambda already sits at the right point.

**The request** (protocol version 1, proposed):

```json
{
  "protocol": "idp.custom-extraction",
  "protocolVersion": 1,
  "requestId": "<execution id>/<section id>/<attempt>",
  "document": { "id": "...", "configVersion": "...", "numPages": 12 },
  "section": {
    "id": "3",
    "class": "BankStatement",
    "pages": [
      { "pageId": "4", "textUrl": "https://...presigned...", "imageUrl": "https://...presigned...",
        "textConfidenceUrl": "https://...presigned..." }
    ]
  },
  "schema": { "...": "the class's JSON Schema with x-aws-idp-* extensions kept" },
  "settings": { "...": "extraction.custom.settings, verbatim" },
  "deadline": "2026-12-24T18:04:00Z"
}
```

**The response:**

```json
{
  "protocolVersion": 1,
  "result": { "...": "an instance of the class schema" },
  "confidence": { "AccountNumber": { "confidence": 0.97, "confidence_reason": "..." } },
  "usage": [
    { "key": "bedrock/us.anthropic.claude-sonnet-5", "inputTokens": 18000, "outputTokens": 900,
      "cacheReadInputTokens": 12000 }
  ],
  "notes": "optional free text, shown in the processing flow"
}
```

The reply must echo `protocolVersion`, for the same reason `LambdaHook`'s version 2
reply must: an agent written for a later version must not be read as if it had answered
an earlier one. Fields IDP does not know are ignored. A later protocol version is sent
only to a target whose profile opts in.

## 4. Question 2: permissions

**Decision: the stack may invoke only functions it can already invoke as hooks, and an
agent reads only the pages it was sent, through presigned URLs that expire.**

**Calling the agent.** The extraction Lambda's role gains `lambda:InvokeFunction` on the
same two classes of function the pipeline hooks dispatcher may call: functions named
`GENAIIDP-*` in the stack's account and Region, and functions tagged `idp:feature-id`,
with the dispatcher's explicit deny on functions tagged `idp:api-resolver`. That reuses
a boundary that already exists, is already reviewed, and is already enforced by IAM
rather than by code. An agent that runs elsewhere (AgentCore, a container, another
account) is reached through a `GENAIIDP-` Lambda the customer owns, which calls it with
its own role. The stack's role therefore never holds credentials for anything outside
the account. On the callback path, `states:SendTaskSuccess` and `SendTaskFailure` are
granted to the customer's role, not to the stack's: the customer adds them to their
agent's role, scoped to the state machine's ARN, which the stack outputs.

**What the agent can read.** The request carries presigned `GetObject` URLs for that
section's page text, page images and text confidence files, and for nothing else. They
expire at the request's deadline plus a margin. The agent therefore needs no IAM access
to any of the stack's buckets, and it cannot list or read other documents. This mirrors
the way `LambdaHook` stages an image by reference, rather than granting the hook a
bucket. Three things follow:

- Anyone holding a URL can read that page until it expires. The URLs travel only in the
  request, and the agent's own logs are the customer's responsibility. The documentation
  will say not to log the request body.
- The KMS key that encrypts the buckets is used by the presigning role (the extraction
  Lambda's), so the agent needs no KMS permission either.
- The schema and `settings` are sent in the clear in the request. Neither should hold a
  secret. An agent that needs credentials reads them from its own secret store.

**Data leaving the stack.** The section's text and images leave the stack's control as
soon as the agent reads them. Where the agent sends them is the customer's decision, as
it is for `LambdaHook` today. The profile editor will say this beside the mode.

## 5. Question 3: failure handling

**Decision: one taxonomy, shared by both transports, with the existing retriers doing
the retrying.**

| What happened | Treated as | Result |
|---|---|---|
| Lambda throttle, Lambda service error, or the agent's reply has `"error": {"retryable": true}` | transient | raised as `TransientError`, so `ExtractionStep`'s existing retrier retries the section with backoff |
| `sync` call exceeds `timeout_seconds` | deterministic | the section fails. Not retried, for the reason the existing timeout retrier gives (#917) |
| Callback not received within `TimeoutSeconds` | deterministic | `States.Timeout`, not retried, and the section fails naming the target |
| The agent raises, returns `"error": {"retryable": false}`, or calls `SendTaskFailure` | agent failure | the section fails, with the agent's message in its error. A function error is retried once, because it can also be a cold-start fault |
| The reply is not JSON, lacks `result`, or does not echo `protocolVersion` | contract violation | the section fails. Not retried: the same reply would come back |
| `result` fails schema validation | invalid result | depends on `on_invalid`, below |

**Schema validation is the boundary.** `validate_extraction` runs on every reply, with
the same coercions the built-in modes apply. With `on_invalid: fail` (the default), the
section fails, and its error lists every violation with its path. With `on_invalid:
review`, the result is stored with the violating fields set to null, the violations are
recorded as a processing issue, and the section is routed to human review whatever its
confidence. Nothing in between is offered. In particular, IDP never asks a built-in
model to repair a custom agent's output, because that would mix two agents' work in one
result and make the comparison in section 8 meaningless.

There are no partial results. A reply either has a `result` for the whole section or it
is a failure. An agent that wants to give up on some fields returns null for them, which
the schema then judges like any other null.

## 6. Question 4: cost reporting

**Decision: the agent reports its own usage in the reply, keyed the way IDP already
keys metering, and IDP adds its own costs beside it.**

Each `usage` entry names a key and unit counts. IDP prefixes the key with the
extraction context and the target's name, so `bedrock/us.anthropic.claude-sonnet-5`
from `GENAIIDP-my-extractor` is recorded under
`Extraction/custom/GENAIIDP-my-extractor/bedrock/us.anthropic.claude-sonnet-5`. The
pricing lookup already walks the `/`-delimited suffixes of a metering key, so the
existing `bedrock/<model>` rows in `config_library/pricing.yaml` price it without a new
row. Units the lookup has no price for are recorded but unpriced, as `LambdaHook` usage
is today, and the cost report shows them as such rather than as zero. Unit values must
be JSON numbers; anything else is ignored, the same rule `LambdaHook` applies.

IDP's own work is metered as today: the extraction Lambda's duration, the starter
Lambda on the callback path, and the assessment step if it runs. The agent's
infrastructure cost (its Lambda duration, AgentCore runtime, containers) is not
reported by IDP, because IDP cannot see it. An agent that wants it in the document's
cost reports it as a usage entry, for example `lambda/GENAIIDP-my-extractor` with
`gbSeconds`, and the customer adds the price.

The usage is reported, not measured, so a wrong report produces a wrong cost. The
documentation will say this plainly. The built-in agent's template (section 9) reports
its usage correctly and serves as the reference.

## 7. Question 5: how this relates to `model: LambdaHook` and to pipeline hooks

The three mechanisms replace different amounts of the pipeline, and they compose.

- **`model: LambdaHook` replaces one model call.** IDP keeps the agent loop, the tools,
  the prompts, sharding and validation, and the hook answers one Converse request at a
  time. It suits a customer who wants a different model behind the built-in agent.
- **`mode: custom` replaces the whole extraction step for a section.** The customer owns
  the loop, the tools and the prompts. IDP keeps everything before and after
  extraction: page preparation, schema validation, storage, confidence, review,
  evaluation and reporting. A custom agent may itself call Bedrock, or may call
  `LambdaHook` targets of its own.
- **Pipeline hooks change the document between steps.** They see whole documents, or
  for `postExtraction` one section, and they cannot be the extraction step.

**The `postClassification` prototype.** The issue suggests prototyping with a
`postClassification` hook that writes results and returns an updated document. The
mechanics needed for that exist and are verified: the dispatcher accepts an
`updatedDocument`, and the extraction Lambda skips a section whose
`extraction_result_uri` is set. Four limits make it a prototype rather than the
feature, and they are why this design puts the call inside the extraction step:

1. The hook runs once per document, before the `ProcessSections` Map, so every section
   is extracted serially inside one hook invocation and its 900-second limit, instead
   of in parallel with per-section retries.
2. Nothing validates what the hook writes. The extraction step's validation is skipped
   along with the extraction.
3. The hook's model usage is not metered unless the hook adds it to the document's
   `metering` itself, and nothing checks that it did.
4. A reprocess that starts at extraction does not fire `postClassification`, so the
   built-in extractor would run instead of the custom agent.

A prototype along those lines is still worth building first. It tests the request and
response shapes with real agents, before the state machine changes, at the cost of
those four limits. The prototype is unverified: nobody has run it.

## 8. Test Studio and evaluation

Evaluation reads the stored `inference_result`, which has the same shape for every
mode, so it needs no change. Test Studio compares configuration profiles, so comparing
a custom agent with the built-in agent means running one test set under two profiles
that differ only in `extraction.mode`. The run's configuration snapshot records the
target and `settings`. It does not record the agent's code, so the documentation will
recommend putting a version in `settings` (as `instructions_version` above does), so
that two runs of "the same" profile against different agent builds can be told apart.

## 9. Publishing the built-in agent as a template

The built-in agent ships as a deployable sample beside the existing Lambda hook samples:
a `GENAIIDP-` Lambda that implements the protocol by calling the same
`idp_common.extraction` agent code the Advanced mode uses. The template is useful for
three reasons. It is the reference implementation of the contract. It is the starting
point a customer copies and changes. And it gives a check that can be run: under
`mode: custom`, the template must match Advanced mode's accuracy on the same test set
within run-to-run noise, which is what shows the contract loses nothing. The template is
versioned with the release and published as a sample, not deployed by the stack.

## 10. Security

- **The agent's output is untrusted.** It is document-derived model output from code
  IDP does not control. Schema validation is the only gate IDP applies to it. The
  values then flow where every extraction result flows, into the UI, reports and rule
  validation, which already receive extracted values from a model and must treat them as
  untrusted text. The custom mode adds no new rendering path.
- **Prompt injection is the agent's problem, contained by the contract.** A document
  can carry instructions to the agent. The contract limits what a hijacked agent can do
  to IDP to returning a wrong result for its own section. It holds no IDP credentials,
  its URLs expire and name only its own pages, and IDP reads nothing from the reply
  except `result`, `confidence`, `usage` and `notes`. `notes` is displayed as plain
  text.
- **The reply size is bounded.** The extraction Lambda refuses a reply over a fixed
  size before parsing it, and refuses `notes` over a short length.
- **The agent capability manifest gains an entry.** `scripts/tests/agent_capabilities.yaml`
  records the mode as an output to an external function carrying document text, with
  the presigned URLs and the schema validation as its controls.

## 11. Out of scope

- A visual editor for agent flows. Look first at what customers change in the template.
- Calling a custom agent in Blueprint mode, which has no extraction step of IDP's.
- Repairing an invalid result with a built-in model (see section 5).
- Running customer code inside the stack's own roles. The agent always runs with its own
  role.

## 12. Open questions

1. Should `on_invalid: review` be offered at all in the first release, or only `fail`?
   `review` is more useful but adds a path to the HITL routing.
2. Should the presigned URLs be replaced by a short-lived, scoped role session that the
   agent assumes? That would let an agent read a very large section without one URL per
   file, at the cost of a trust relationship to the customer's role.
3. Should an agent be able to choose its own pages, for example to see an adjacent
   section for context? This design says no: it sends exactly the section's pages.
4. Is a per-profile maximum cost, enforced from the reported usage, worth adding? It
   would only be as reliable as the agent's report.

## 13. Phases

1. **Prototype.** A `postClassification` hook sample that implements the request and
   response shapes against the built-in agent, run against a test set, to settle the
   contract.
2. **Sync mode.** `extraction.mode: custom` with `invocation: sync`: the configuration
   model and validator, the call and validation in the extraction Lambda, presigned
   page URLs, the IAM grant, the metering keys, the built-in agent template,
   documentation in both tiers, and the capability manifest entry.
3. **Callback mode.** The `ProcessSections` Choice branch, the starter Lambda, the
   timeout parameter, and the state machine ARN output for `SendTaskSuccess` grants.
4. **Comparison.** A Test Studio run of the template under `custom` against Advanced
   mode, recorded as the evidence that the contract loses nothing.
