---
title: "Workflows design"
description: "The design decisions behind workflows, which run a business process as a case over document processing, DMN decisions and human judgment"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Workflows design

Workflows let a business process run on the IDP Accelerator as a **case**. A case runs the
existing document processing steps under chosen profiles, evaluates DMN decisions over the
results, puts judgment calls in front of people, waits for missing documents, and ends
with a **verdict** that cites the rules and source pages it rests on. This page records the
design decisions for the open-source core: what was decided, why, and what is still
unverified. The operations are specified in [Workflow API](workflows-api.md).

Workflows are off by default. The `EnableWorkflows` stack parameter (`false` by default)
creates the `nested/workflows` stack. The DMN engine's stack, `nested/dmn-engine`, is
created either way, because a [review routing table](review-routing.md#engines) can name
the `kie` engine too.

## Decisions

### Definition format: `idp-workflow/1`, aligned with the Open Workflow DSL

A workflow definition is an `idp-workflow/1` JSON document. Its field names follow the
Open Workflow Specification DSL (formerly CNCF Serverless Workflow) wherever the two
overlap: `input.schema`, `output.schema`, `export.as` into a shared context, and named
tasks. It is not itself a DSL document. The alternative was to write definitions as DSL
1.1 documents and compile a subset of the DSL.

We checked the DSL's `main` branch (schema `$id` `…/schemas/1.1.0/workflow.yaml`) on
2026-12-05. These facts decided it:

1. **JSONata is permitted, but a runtime that cannot evaluate jq is not conformant.** The
   DSL says "All runtimes **must** support the default runtime expression language, which
   is `jq`" and "Runtimes **may** optionally support other runtime expression languages",
   selected with `evaluate.language`, which is a free string. A document declaring
   `evaluate.language: jsonata` is therefore valid against the schema (assumption A-26
   holds for documents). However, these workflows compile to Step Functions, which
   evaluates JSONata natively and jq not at all. A runtime built that way breaks the
   MUST, so calling the format "Open Workflow DSL" would claim a conformance the runtime
   does not have.
2. **The DSL does not say how its runtime arguments bind in another language.** `$context`,
   `$input`, `$output` and the rest are defined for jq. Their meaning in JSONata would be
   ours to define in any case.
3. **There is no maintained Python SDK for DSL 1.x.** The Python SDK conforms to DSL 0.8,
   and its last PyPI release was in 2022. Validation would have to be built from the raw
   schema either way.
4. **The custom-function call form is ambiguous for our step kinds.** A catalog call is
   `{name}:{version}@{catalog}`, so `idp:run_profile` (a colon and no `@`) reads as a
   malformed catalog reference, and the DSL does not say what a runtime does with a call
   it cannot resolve.
5. **The conformance kit has no `listen`, `wait` or `fork` features**, which are the parts
   we most need, so a DSL subset would be untested exactly where it matters.

A DSL export (an `idp-workflow/1` revision written as a DSL 1.1 document with
`evaluate.language: jsonata` and a catalog of IDP functions) remains possible later,
because the data-flow fields already line up.

### Expressions: JSONata for flow, FEEL for decisions

* **JSONata** maps data and decides branches. Expressions are written `{% … %}`, the form
  Step Functions' JSONata states use, so they compile into the state machine with no Lambda
  between steps.
* **FEEL**, inside DMN models, makes every decision and does all arithmetic. FEEL numbers
  are decimals, so money is exact.

A definition contains no code: DMN models are checked before they are stored (see below),
JSONata runs only inside Step Functions, and FEEL runs only inside the DMN engine.

### Decision engine: Apache KIE Drools DMN in a Java 21 Lambda

The engine is `nested/workflows/src/dmn_engine`, a Maven project around Apache KIE Drools
DMN 10.2.0 (Apache-2.0). It evaluates every hit policy, full FEEL, literal expressions,
business knowledge models and decision requirement graphs. It runs in a Java 21 Lambda
with SnapStart. A static initializer compiles and evaluates a small model, so the snapshot
holds a warmed engine. In Asia Pacific (New Zealand) and Asia Pacific (Taipei), which have no
SnapStart, the stack leaves it off.

It is registered as `kie` in `idp_common.decision_tables.ENGINES`, beside `builtin`, and
implements the same `Engine` protocol. The client is
`idp_common/decision_tables/kie.py`. It is loaded only when a table names `kie`, so a
routing table on `builtin`, the default, imports nothing new. Workflow decision steps call
`KieEngine.evaluate_model`, which evaluates whole models rather than one table.

**Build path.** Neither CI image (`python:3.13-bookworm`) nor the publishing environment
has a JDK, and the publisher must not need one. So the publisher builds the engine jar
with Maven inside the pinned Maven container, running the engine's JUnit suite as it
does, and packages the jar into an arm64 container image on the AWS Lambda java21 base,
as it does every function's image. The root stack's image bootstrap copies the image
into the stack's repository, and the function pulls it by digest. SnapStart applies to
an image on that base, so the function keeps it. Locally, `make -C nested/workflows
dmn-engine` runs Maven and the engine's JUnit suite in a `maven:3-amazoncorretto-21`
container, so a developer needs Docker but no JDK.

**Operations.** The engine stack is created on every deployment except a headless one,
which has no review queues and no workflows to call it. Its function is named
`<StackName>-dmn-engine` and logs to `/<engine stack>/lambda/DmnEngineFunction`. The
workflows stack receives the `live` alias's ARN as a parameter and exports it as
`<StackName>-DmnEngineFunctionArn`, and the main stack reports it as its
`DmnEngineFunctionArn` output. With `DeployInVPC` on, the
function runs in the stack's VPC subnets. It is traced with X-Ray when
`EnableXRayTracing` is `true` (the default). The published version records the image
digest, the tracing setting, the log level and the security group, so changing one of
them publishes a new version. Two alarms, on the function's
Lambda `Errors` and `Throttles`, notify the main stack's `AlertsTopic`. The engine
answers a refused or invalid model in its response, so a Lambda error means an
unhandled exception, a timeout or running out of memory. The workflows IAM API's stage
writes execution logs at `ERROR` to `API-Gateway-Execution-Logs_<api id>/v1`, which the
stack creates with its key and retention, under the same condition as its access logs
(`LogLevel` `INFO` or `DEBUG`).

**Numbers.** On the wire between Python and the engine, amounts are JSON numbers written
as plain decimal text. Python reads and writes them as `Decimal` (`dumps_exact` and
`loads_exact`, which refuse a `float`), and Java reads them as `BigDecimal`. FEEL numbers
carry no scale: KIE returns 486.00 as `486` and 3780 as `3.78E+3`. The engine writes them
in plain notation (`3780`), and presenting an amount at two decimal places is the job of
whoever displays it.

**Dates.** A top-level input whose `typeRef` is `date`, `time` or `date and time` is
converted from ISO-8601 text. A date nested inside a structure stays text, and the model
converts it with FEEL's `date()`.

### Refusing code in DMN models

DMN lets a model name code. The engine refuses a model containing any of the following:

* a function definition or business knowledge model whose `kind` is not FEEL;
* a FEEL `external` function;
* an `import` of anything other than another DMN model in the same revision;
* a DTD.

It also refuses a model larger than 512 KB. The same rules exist twice:
`idp_common.workflows.dmn_guard` applies them before a model is stored, and `ModelGuard`
in the engine applies them before KIE loads anything. Both are tested against the same
malicious fixtures (`src/test/resources/malicious/`).

`dmn_guard` also refuses two things that are not code, and the engine has no copy of
them: a model whose `<definitions>` element has no name (`dmn.NO_MODEL_NAME`), and two
models of one revision with the same namespace and definitions name
(`dmn.DUPLICATE_MODEL_NAME`). A decision step addresses the engine by that namespace
and name rather than by the key the model is stored under, so either would leave the
step unable to say which model it means; a decision step on such a stored model refers.

### Decision steps never pass on a missing value

A `decision` step names the decisions it `required`. Each of them must succeed with a
non-null result, otherwise:

* **Information not found.** When the null traces back, through the engine's trace, to an
  input that was missing or null, the step ends in `info_not_found`. The outcome names
  each missing input once, with a decision that needed it.
* **Refer.** Anything else refers, with the reason: a FEEL error, a decision that was not
  evaluated, an engine refusal, or a model that does not compile.

Both outcomes come from `idp_common.workflows.decision.interpret`.

A missing value is detected at the top level of the DMN context. A definition's `inputs`
expression therefore maps each fact a decision needs to its own input data element (for
example `'Date of service': $context.facts.bill.date_of_service`), rather than passing a
whole structure, so that a missing field is a missing input.

When an input is absent, KIE does not evaluate the decisions that depend on it and marks
them `SKIPPED`. It does not compute them as null. The trace still records each one with
the inputs it would have read, and that record is what `interpret` walks.

KIE skips a decision only for an absent input, or for a decision it needs that was
skipped or failed, not for a null input. So under a skipped decision, `interpret` names
only the absent inputs: an input that is null by design, such as an optional date sent
as `null`, is not reported beside a missing one. When KIE evaluated a decision and it
gave null or failed, the trace does not say which null input caused it, so `interpret`
names the null inputs that decision read.

The `decision_evaluated` event records each decision with the inputs it read, its result
and the table rows it matched. A later reprocess of a document therefore cannot change
what a case was decided on.

### Data in the engine's tests is the data the Python side is tested against

`nested/workflows/src/dmn_engine/src/test/resources/golden/` holds requests and the
engine's real responses to them. The Java test `GoldenResponsesTest` fails if the engine's
answer to a recorded request drifts. The Python tests (`tests/unit/workflows/`) read the
same files as the engine's answers, so the semantics are tested against what the engine
actually returns, without a JDK in the Python suite. Regenerate them with
`make -C nested/workflows golden` and review the diff.

## Runtime: compilation and execution

An approved workflow revision runs as one AWS Step Functions **STANDARD** state machine
with `QueryLanguage: JSONata`. `idp_common.workflows.compiler.compile` turns a revision
into Amazon States Language. It is a pure function of the definition, the step function's
ARN and the state machine's name, and the golden file
`lib/idp_common_pkg/tests/unit/workflows/golden/claim.asl.json` records its output for a
definition that uses every executable step type.

### Compile, activation, retirement and naming

A revision is drafted, compiled, tested and activated, as software is built, checked and
released.

`compileRevision` checks that a draft can run and builds what it runs on. It validates
the document, has the decision engine compile its DMN models (the engine's `validate`
action compiles them without inputs, so a model KIE cannot compile, such as one that reads
a member of a variable typed `context`, fails here rather than at the first case), checks
the template's `requires` (below), refuses a step this release cannot run, a binding
outside the stack, an agent model other than the stack's and a step no transition
reaches, and then, for a workflow, compiles the revision and creates its state machine
`<StackName>-wf-<workflowId>-r<n>` (or updates it to the draft's current text). It
records the result on the revision as `compiled`, with errors, which stop it, and
warnings, which do not, and changes nothing else: no trigger, binding or live revision.
The record is written only if the revision is still the draft it compiled, and saving
the draft again removes it, so a compile always describes the text it checked. The
designer may compile, as an Author may.

`activateRevision` makes a compiled draft live: for a workflow it wires the triggers and
writes the bindings, and it records `activated: {at, by, checks}`, where `checks` is the
compile result and a summary of the latest calibration run of that text on the set's
current version, or `not run`. It needs a compile without errors and nothing else
(decision D-23, see [Activation (D-23)](#activation-d-23)), and only a person in the
Admin group activates. The last write is one DynamoDB transaction, conditional on the
revision still being the draft the caller read (same status and same `updatedAt`) and on
the workflow still pointing its draft at it. Two activations therefore cannot both win,
and a draft edited after it was compiled cannot go live under the state machine compiled
from the earlier text. The previously live revision stays approved, because cases pin
their revision for their whole life. A rule set revision is compiled and activated the
same way, with no state machine.

**A rule set against a template's `requires`.** A workflow definition's `requires`
names the terms (each with its type) and the DMN decisions it needs from the rule set a
case binds. A rule set reaches a case through the lookup that binds it, so no
definition says which rule sets a workflow is used with; the pairings a compile checks
are the ones the workflow's calibration cases record, through the rule set each case's
fixture policy names (`policy.ruleSet.id`). Compiling a workflow revision checks its
`requires` against the live revision of each rule set its calibration cases name, and
compiling a rule set revision checks the revision against the `requires` of the live
revision of each workflow whose calibration cases name the rule set. Activating a rule set
revision checks it again, because a workflow may have gone live since the compile. Either
way the error names each pairing and each required term the rule set lacks, each term it
has as another type (both types are named), and each required decision no model of the
rule set defines. A required term may have any source (see [Parameters](#parameters));
only its type is checked. The message names terms, types and decisions, never a term's
value. Saving a draft does not run this check. A pairing no calibration case records is
not checked: such a case refers at the decision step that needs the missing term or
decision, and a workflow with `requires` and no such pairing compiles with a warning
that says so.

`retireRevision` marks an approved revision `retired`. If it was the live revision, the
workflow or rule set has no live revision afterwards. `startCase` refuses a retired
revision. Cases already running on it continue, and its state machine is left in place
for them.

State machines are named `<StackName>-wf-<workflowId>-r<n>`, and the one a calibration
run compiles from a draft `<StackName>-wf-<workflowId>-d<n>`. Step Functions allows 80
characters, and a compile records an error (and a calibration run answers `Conflict`) for
a revision whose name would be longer, naming the length; the remedy is a shorter
workflow id.

### Bindings

The definition language has four variables. The compiler rewrites exactly these four
and leaves every other part of an expression as written:

| In a definition | In the state machine | Meaning |
|---|---|---|
| `$context` | `$context`, a Step Functions variable (inside a fork branch, the branch's own variable, `$ctx_<n>`) | The case context |
| `$input` | `$context.inputs` | The workflow input |
| `$output` (in an `export.as` only) | `$states.result.output` | The step's result |
| `$item` (in the `inputs` of a decision with `forEach` only) | `$states.input.value` | One item of the step's list (see [Decisions over a list](#decisions-over-a-list)) |

`$states` is not part of the definition language. `validate_definition` refuses a
definition that reads it, one that reads `$output` anywhere but the export of a step
that has a result (a switch, a fork and a verdict do not), and one that reads `$item`
anywhere but the `inputs` of a decision with `forEach`. Inside a fork branch the
context is a variable of the branch's own, because Step Functions refuses an inner scope
that assigns a variable the outer scope holds.

### Data flow and the case store

The execution's input is the case context as the case store folds it after
`case_started`: `{caseId, workflow, ruleSet, inputs, identifiers, policy: null, facts: {},
decisions: {}, answers: {}, accumulators: {}, documents: [], verdict: null}`. A `Pass`
state assigns it to `$context`.

Every Lambda-backed step is a `Task` that invokes one function, `WorkflowStepsFunction`,
with `{caseId, stepId, kind, step, args, context}`. `step` is the step's definition with
its expressions removed, because Step Functions evaluates any `{% … %}` string in a
task's arguments; the evaluated expressions travel in `args` (a decision's `inputs`, a
lookup's `args`, an accumulate's `deltas`, a verdict's `amount`, `reasons` and
`missing`). The function answers `{status, output, reason, missing}`, where `status` is
`ok`, `refer`, `info_not_found` or `not_found`. The task's `Assign` then sets
`$context`, and a `Choice` routes on the status:

| Status | Goes to |
|---|---|
| `ok` | The next step |
| `refer` | The step's `onRefer` or `onError`, else the workflow's `refer` step, else the built-in refer verdict |
| `info_not_found` | The built-in information-not-found verdict |
| `not_found` (a lookup) | The step's `onNotFound`, else the built-in information-not-found verdict |

An export applies only when the status is `ok`. It is always merged as
`$merge([$context, export])`, so an export can add or replace top-level keys but can
never remove one, and the keys the runtime owns (`caseId`, `workflow`, `ruleSet`,
`verdict`) are put back after it. These keys are written by the runtime rather than by
an export, in both the execution and the case store:

* `decisions.<stepId>` after a decision step, whatever its outcome (for a decision with
  `forEach`, the list of the items' results);
* `accumulators.<name>` after an accumulate step, with the totals after the write;
* `ruleSet` after a lookup that binds the case to a rule set: a policy lookup, or a
  record lookup whose record names one. The case summary (`getCase`) shows the same
  `{id, revision}`.
* `agentOutputs` after an agent step that answered: the step's id is appended, so the
  context says which of its values came from a model (see [Agent steps](#agent-steps)).
  The key is absent until the first agent step runs, and an export may not write it.

A `run_profile` step that succeeds also writes `facts.<stepId>` and appends its entry to
`documents`, which is what the case store's fold does with the step's `document_result`
event (see [Running a profile on a document](#running-a-profile-on-a-document)).

**Recording exports.** Exports are evaluated in Step Functions, so the step function
records them. Before each step it folds the case's events, compares the result with the
context it was given, and appends one `context_exported` event holding every top-level
key whose value differs. The context a step receives is the context after the previous
step's export, so replaying the case store (`getCaseState`) gives the execution's
`$context` at every top-level step. Inside a fork branch the function compares only the
keys that branch writes, because a sibling branch's writes are already in the case store
but not in this branch's context; the join's result is recorded by the next top-level
step.

**Whose export it was.** The event is recorded by the step after the one that exported,
so it names both. Every task receives `previousStepId`, the id of the last step whose
result or export was applied: the state machine keeps it in a `last_step` variable
(inside a fork branch, the branch's own `last_<n>`, seeded from the outer one), which
the start state sets to `""` and which each Lambda-backed step, each switch that exports,
and each fork's join set to their own id. The `context_exported` event's `stepId` is that
id, and its `output.recordedBy` is the id of the step that recorded it. When no
Lambda-backed top-level step runs between several exports (a lookup followed directly
by a fork, whose branch steps record only their own keys, then a switch), they are
recorded together in one event under the last of those steps. An invoke that carries
no `previousStepId` records its exports with no step named.

`test_replay_equivalence.py` checks this property: it compiles a definition, runs the
state machine in a small ASL interpreter whose tasks call the real step runner against
moto tables and the engine's recorded answers, and compares the fold with `$context` at
every Lambda-backed state. The interpreter evaluates JSONata with a subset evaluator
written for the test. The test proves that the compiled data flow, the export recording
and the fold agree. It does not prove that Step Functions evaluates the same JSONata the
same way; only a deployed stack exercises that (`nested/workflows/scripts/e2e_live.py`).

### Steps

| Step | State machine | What the step function does |
|---|---|---|
| `decision` | `Task` and a routing `Choice` | Evaluates the step's model (a workflow model, or `ruleset:<name>` from the case's rule set) with the KIE engine, applies the required-output rules, and records `decision_evaluated`. The engine is sent the namespace and name on the model's `<definitions>` element, so the key a model is stored under need not equal its name; a model with no definitions name, or two with the same namespace and name, is refused when the revision is validated (see [Refusing code in DMN models](#refusing-code-in-dmn-models)) |
| `decision` with `forEach` | Inline `Map` of item tasks, then a `Task` and a routing `Choice` | Evaluates the decision once per item, as above, then combines the items' outcomes. See [Decisions over a list](#decisions-over-a-list) |
| `lookup` (`policy`) | `Task` and a routing `Choice` | Reads the policy; resolves its rule set (the pinned revision, or the rule set's live revision) and the rule set's parameters (see [Parameters](#parameters)); records `lookup_result` with the parameters that applied, and binds the case to the rule set |
| `lookup` (`accumulator`) | `Task` and a routing `Choice` | Reads the running totals of every accumulator the case's rule set declares, for the policy year containing `on` |
| `lookup` (`record`) | `Task` and a routing `Choice` | Reads the JSON record `<prefix><id>.json` from the InputBucket, and records `lookup_result` with its key and version ID. A record that names a rule set binds the case to it as a policy does |
| `accumulate` | `Task` and a routing `Choice` | Applies the deltas, and records `accumulator_applied` |
| `switch` | `Choice` with a JSONata `Condition` per case | None. The switch's export, if any, is applied on whichever path is taken. No default refers with the reason |
| `fork` | `Parallel` | None. See the merge rule below |
| `verdict` | `Task`, then `Succeed` | Records `verdict` and closes the case with its verdict summary |
| `run_profile` | `Task` that waits for a task token, and a routing `Choice` | Copies the document into the InputBucket under the step's profile, records `document_submitted`, and returns; the document signal function resolves the token with the document's facts and its sections once the host has processed the document. See below |
| `human_task` | `.waitForTaskToken` Lambda `Task`, a timeout task and a routing `Choice` | Puts the case's review item in its queue and returns; the execution waits until the item's result resumes it. See [Human tasks](#human-tasks) |
| `wait_document` | `.waitForTaskToken` Lambda `Task`, a timeout task and a routing `Choice` | Registers a waiter for the case's identifier, records `wait_started` and returns; the document signal function resolves the token when a document carrying that identifier has been processed. See [Waiting for a correlated document](#waiting-for-a-correlated-document) |
| `action` | `Task` and a routing `Choice` | Checks the target against the revision's approved bindings, validates the payload, sends the message to the bound SQS queue and records `action_sent`. See [Action steps](#action-steps) |
| `agent` | `Task` and a routing `Choice` | Sends the step's declared context values and prompt to the stack's agent model, validates the answer against the output schema (retrying once), and records `agent_output`. See [Agent steps](#agent-steps) |

A policy lookup's output is the policy record itself, with `ruleSet` resolved to
`{id, revision}` and a `terms` object (`{name: value}`, every parameter but the computed
ones) added, so a definition reads `$context.policy.policyNumber` and
`$context.policy.terms.<name>` after exporting it as `policy`. An accumulator lookup takes
`{policyNumber, on}` and returns
`{periodStart, accumulators: {<name>: {plan, used, remaining}}}`; the conventional
export is `{'accumulators': $output.accumulators}`, which keeps the runtime's write
after an accumulate step in the same place.

A record lookup reads a JSON file from the InputBucket, so another system's data can
reach a case as a file. Its `prefix`, a folder under `workflow-records/`, is fixed in
the definition, so an approver can see which records the workflow reads. It takes
`{id}` and reads `<prefix><id>.json`: with the prefix `workflow-records/tms/loads/` and
the id `48213`, the file `workflow-records/tms/loads/48213.json`. The id must be one
key segment, so case data cannot reach another folder, and a missing id ends in
information not found. The output is the record, a JSON object of at most 240 KiB, in
which a number with a fraction is decimal text, as in a policy record. A missing file
is `not_found`. A file that is not a JSON object, or is too large, refers the case.
`lookup_result` records the file's key and version ID, so the case names the exact
file it read, and a later step reads the file as it is then.

A record that names a rule set, `ruleSet: {id, revision?}`, binds the case to it as a
policy does (see [Parameters](#parameters)): the output adds `ruleSet` and `terms`,
`lookup_result` adds `ruleSet` and `parameters`, and the same refusals apply. A record
without `ruleSet` binds nothing, and a `ruleSet` that is not `{id, revision?}` refers
the case.

**Forks.** Each branch runs with its own copy of the context and ends by returning the
keys it writes. After the `Parallel` state, the context is the context before the fork
merged with each branch's writes in branch order, and with every branch's
`decisions.<stepId>`. A key written by two branches is a validation error, so the order
never decides a value. For the join to know what a branch writes, an export inside a
fork must have the literal shape `$merge([$context, {'key': …, …}])`; an accumulate
step counts as writing `accumulators`, and a policy or record lookup as writing
`ruleSet`, so two branches that look up records or policies are a validation error. A
branch cannot end the case itself: a refer or an information-not-found inside a branch
raises an error that the `Parallel` state's `Catch` sends to the built-in verdict.

**The built-in verdicts.** `Refer` and `InfoNotFound` are verdict tasks with the verdict
`refer` or `info_not_found`, the reason, and the missing items when there are any.

**Naming what is missing.** A verdict step's optional `missing` expression gives what
the case still needs, as a list of `{item, required_by}`, the shape a decision step gives
for a missing input. An entry without `required_by` gets the verdict step's id, and a
single object counts as a list of one. A value of another shape fails the step: its
error is recorded and the case refers. A hold verdict, for example, can name the invoice
it waits for with `"missing": "{% [{'item': 'itemised invoice'}] %}"`. The `verdict`
event and the case's verdict summary carry the list, and a calibration case can pin it
with `expected.missing`.

### Decisions over a list

A decision step with `forEach` evaluates its decisions once per item of a list. `forEach`
is a JSONata expression that gives the list, and the step's `inputs` reads the current
item as `$item`:

```json
{"id": "lines", "type": "decision", "model": "ruleset:claim-assessment",
 "required": ["Payable amount"],
 "forEach": "{% $context.facts.bill.line_items %}",
 "inputs": "{% {'Billed amount': $item.amount, 'Deductible remaining': $context.totals.deductible.remaining} %}"}
```

The step's output is a list with one entry per item, in the list's order. An entry holds
that item's decision results, as a decision step without `forEach` returns them. The list
is `$output` in the step's export, and the runtime writes it to `decisions.<stepId>`.
`forEach` follows JSONata: a list with one item can come back as the item itself, and a
list with no items as no value. The step reads one value as a list of one, and a missing
list as a list with no items.

**How the items decide the step.** The required-output rules of
[Decision steps never pass on a missing value](#decision-steps-never-pass-on-a-missing-value)
apply to the items one by one. The step evaluates the whole list before it decides,
then:

* if any item refers, the step refers. Its reason names the items that referred, for
  example `item 2 of 3: required decision 'Payable amount' failed: …`;
* if no item refers and an item is missing a value, the step ends in `info_not_found`,
  naming the missing values and the decisions that needed them, and its reason names
  the items that lacked them;
* otherwise the step passes. A list with no items passes, with an empty list as output.

So one item with a FEEL error refers the case, and one item missing a value ends it in
`info_not_found`, even when the other items decided. A refer also carries the values
other items were missing, as a decision step without `forEach` does.

**In the state machine.** The step compiles to an inline `Map` state named after the
step, with a `MaxConcurrency` of 10, then a task `<stepId>.join` and the route
`<stepId>.route`. The `Map`'s `Items` is `$append([], …)` around the `forEach`
expression, which makes the list an array. Its item task `<stepId>.item` invokes the
step function with the kind `decision_item`, the item's position and the inputs
evaluated for that item. The join invokes it with the items' results, and its `Assign`
and route are those of a decision step. The item tasks record no exports; the join
records the exports of the steps before it. When an item's invoke fails after its
retries, the `Map` fails, and its `Catch` records the error and refers, as for any task.

**In the case store.** The function records a `decision_evaluated` event per item, with
the item's inputs, trace and outcome, and `item`, its position from 0. After the items,
the join records the step's own `decision_evaluated`, whose `outputs` is the list and
whose `outcome`, `reason` and `missing` are the step's. Replay reads the step's event
and skips the items' events, so `decisions.<stepId>` replays as the list. Calibration
reads rule hits from the items' events, as from any decision.

### Parameters

A rule set's `terms` are its **parameters**: named, typed values the rules read by name
when a case runs, instead of numbers written into a DMN model. Each one says where its
value comes from in `source`:

| `source` | Value | The term also holds |
|---|---|---|
| `document` (the default) | In the rule set | `cite`, with a non-empty `section` |
| `owner` | In the rule set | `note`, saying why; `setBy` and `setAt`; `cite` is optional, for the document value it replaced |
| `lookup` | Read when the case runs from the record that binds the rule set: the policy, or a record lookup's record | `lookup: {service, field}`, where `service` is `policy` or `record` and `field` is a dotted path such as `declarations.deductible_annual`; `value`, if given, is the default |
| `computed` | Worked out by the DMN | `expression`, the FEEL shown to people, and no `value`. Some model of the rule set has a decision named after the parameter |

Any parameter can have a `label`, the name people see. Parameter names are lowercase
words: letters, digits and `_`, starting with a letter, at most 64 characters. A term in
`declarationsOverride` is a lookup of `declarations.<name>` with its value as the
default, so it cannot be computed, or a lookup of another field. A parameter that lacks
what its source needs is a validation issue with a `term.` code (see
[`validateDraft`](workflows-api.md#validatedraft)). A term that names no source is a
`document` term.

**At the lookup that binds the rule set** the step resolves the parameters. `document`
and `owner` take their value, `lookup` reads its field from that lookup's record and
falls back to its value, and `computed` is left to the DMN. A lookup that finds nothing
and has no default refers the case, and the reason names the parameter by its label
(or its name). So does a looked-up value of the wrong type.

**Into the DMN.** The lookup's output carries the values at `terms`, so a decision step
passes them all with `'Parameters': $context.policy.terms` in its `inputs`, and the
model reads `Parameters.<name>`. Decimal text becomes a FEEL number, as for any input. A
computed parameter is the decision named `<name>`.

**What the case records.** The `lookup_result` event holds every resolved parameter in
`parameters` (`{<name>: {value, source, field?, usedDefault?}}`): `field` is the one a
lookup read (a term in `declarationsOverride` shows as a lookup of
`declarations.<name>`), and `usedDefault` is `true` when the record had no value.
`decision_evaluated` records the `Parameters` each decision read. Like every case value,
parameters are never logged.

### Accumulators and amounts

A rule set declares its running totals in `accumulators`, a map from an accumulator name
(a lowercase word, such as `deductible` or `dental_illness`) to `{term: <term name>}`.
Validation refuses an accumulator whose term is missing, is not a `money` term, or is
computed. The policy service stores only the amount **used**, per accumulator, per
policy year. The plan amount is the term's value as the policy lookup resolves it (see
[Parameters](#parameters)), so a looked-up deductible is also the deductible's plan.
**Remaining is derived** (plan minus used) every time it is read, and is never stored.

An `accumulate` step's `deltas` are amounts of used, keyed by accumulator name. They are
computed by a DMN decision, not in JSONata, and the step accepts decimal text and integer
amounts. It refers when a value is a binary float with a fraction or is not a decimal,
and when a non-zero delta names an accumulator the rule set does not declare. A zero
delta is valid: it is recorded in the `accumulator_applied` event and not written, so it
changes no version, and a zero delta for an undeclared name is ignored. Before writing,
the step re-reads the totals and refers if any total it would change differs from the
value the case read in its accumulator lookup, because deltas computed from stale totals
would be wrong. That comparison takes off the case's own entries made since the lookup,
so a case may apply at several accumulate steps after one lookup, and only another case's
write counts as a change. The write is conditional on each total's version; on a conflict
the step re-reads and tries once more, then refers.

The policy service records each delta in the total as an entry keyed by the **visit**,
`<caseId>#<stepId>#<enteredTime>`, where `enteredTime` is when the state machine entered
the step's state (`$states.context.State.EnteredTime`, which the compiler passes to every
accumulate task). Step Functions retries a task inside the same state entry, so a retried
invoke carries the same entry time and applies nothing twice, while a different
accumulate step, or the same step reached again, has its own entry and applies. An
accumulate invoke that carries no entry time keys its entry on the bare case id, so that
case applies once in all.

**Deltas are final at the accumulate step**: nothing confirms them later, and no later
step changes them. `reverseCaseVerdict`, an Admin's operation on a case that has reached
its verdict, undoes a case's deltas, all of its visits at once, and records a
`verdict_reversed` event with the reason (`docs/workflows-api.md`).
`confirmCaseVerdict` records that the system of record accepted the verdict and changes
no total.

Whenever a step refers because it cannot do its work (this refusal, or an unknown policy,
an unusable delta, a refused model answer, a document whose facts do not match the step's
output schema), the case history records an `error` event with the code `StepRefused`
(or `InfoNotFound` when the step named what was missing) and the reason, unless the step
recorded a more specific error of its own. A decision step's refusal is in its
`decision_evaluated` event instead. When the refer reaches one of the definition's own
`refer` verdicts, that verdict lists the reason last, as `{"rule": "workflow/routed",
"text": …}`, after the reasons it declares.

**Amounts are never computed in JSONata.** JSONata numbers in Step Functions are binary
floating point, so arithmetic on money belongs in DMN decisions, whose FEEL numbers are
decimals, and JSONata only moves values. Every amount the step function returns is
decimal text (`"486"`, `"150.00"`), including every number a DMN decision returns, so a
definition never needs arithmetic on one. A verdict amount that is a binary float with a
fraction is refused rather than rounded.

### Running a profile on a document

A `run_profile` step runs one document through the host's existing pipeline under a
named configuration profile, and waits for its result. It adds nothing to the host: it
uses the host's supported submission path, an object in the InputBucket with
`config-version` metadata, and the objects the host already writes when a document has
been processed.

**Submission.** The step compiles to a `Task` on
`arn:<partition>:states:::lambda:invoke.waitForTaskToken`, with `TimeoutSeconds` set to
the step's `timeoutSeconds` (a day by default). The payload is the one every step
receives, and its `args` carry the evaluated `document` expression, the task token and
the time the state was entered. The step function:

1. resolves `document`, which is an `s3://` URI in the stack's InputBucket or
   OutputBucket, or a key in the InputBucket; a calibration case's may also be in the
   stack's TestSetBucket, and no other case's may. It refuses a source in any other bucket,
   a profile that is not a configuration profile of the stack (it reads the profile's
   head item in the configuration table, `Configuration = Config#<profile>`, as the
   host's ingest does), an empty object, and an object over 5 GiB, which is both the
   host's own upload limit and the largest object one `CopyObject` call copies. A
   missing `document`, or an object that does not exist, ends the case in
   `info_not_found`, naming `document`;
2. stores the task token under the case (`TOKEN#<stepId>`), and a
   `DOCWAIT#<objectKey>` item holding the case id, the step id, the token, the
   submission time and the deadline (`expiresAt`, the submission time plus
   `timeoutSeconds`, which is also the case table's time-to-live attribute), plus the
   step's output schema when it has one;
3. copies the object to `InputBucket/workflows/<caseId>/<stepId>/<name>`, where `<name>`
   is the source's last path segment with any character outside `[A-Za-z0-9._-]`
   replaced by `_` (the extension, from which the host reads the file type, is kept).
   The copy carries `config-version=<profile>`, `config-revision=<n>` when the step
   pins a revision, and the case id, the step id and the case's identifiers as
   [document attributes](document-attributes.md) (`idp-attr-case-id`,
   `idp-attr-step-id`, `idp-attr-claim-number`, …, which the host reads as `case_id`,
   `step_id`, `claim_number`). When those attributes cannot be inline metadata, they
   go in the document's `.idp-attributes.json` sidecar, which is written first. A
   source already in the InputBucket is copied all the same, because S3 metadata
   cannot be changed in place. It never sets `submission-source`, so the document is an
   ordinary upload to the host, and every rule the host applies to uploads applies;
4. records `document_submitted`, sets the case `waiting` with `waitingOn` naming the
   step, and returns. The task waits.

A refused document does not wait: the step function records an `error` event
(`DocumentRefused`, with the reason) and resolves the token at once with the refusal,
so the route sends it to the step's `onError` or the workflow's refer step. A retried
invoke of the same state (the same entry time) renews the token without copying the
document again; a second visit to the step (a new entry time) submits it again.

**The signal.** `DocumentSignalFunction` resolves the token. An EventBridge rule on the
OutputBucket's Object Created events invokes it for two keys the host writes, which
for a submitted document are under `workflows/`, because the host's output key is the
document's input key:

* `<key>/runs/<run_id>/manifest.json`, written by the workflow tracker when a
  document's execution succeeds (`record_document_run` in
  `src/lambda/workflow_tracker/index.py`; the key is built in
  `idp_common.document_versions.snapshot_output_versions`). It is written on every
  successful execution, including phase 1 of a document held for review, and not when
  a review rejected the document;
* `<key>/review/status.json`, the [review status object](../lib/idp_common_pkg/idp_common/review_queues/README.md#review-status-contract),
  written as the document's review moves.

On either event the function reads the `DOCWAIT` item for the document, then the
document's tracking row (`PK = doc#<key>`, `SK = none`) through the host's document
service, `DocumentDynamoDBService.get_document`, with a consistent read, and decides
on `ObjectStatus` and `HITLStatus`:

| Tracking row | Outcome |
|---|---|
| `ObjectStatus` `COMPLETED`, no open review | `document_result`, then the token succeeds with the document's facts |
| `FAILED`, `ABORTED`, `REJECTED`, `QUARANTINED`, `MALWARE_SCAN_FAILED`, `REDACTED_SUPERSEDED`, or a review status object saying `rejected` | `document_result` with that status, then the token fails with `DocumentFailed` and the status as the cause |
| `HITL_IN_PROGRESS`, or `HITLStatus` `in_review` (or a legacy pending review) | Nothing is recorded; the step keeps waiting |
| Any status the pipeline is still in | Nothing; the step keeps waiting |

A review status object saying `complete` or `not_reviewed` is treated as success after
review: by the time the host writes it, the tracking row and the reviewed results are
final, so the facts read then are the reviewed values. A failed document goes through
the step's error recorder like any failed task: an `error` event (`DocumentFailed`,
with the status) and then the step's `onError`, or refer.

**The sweeper.** A schedule invokes the same function every 15 minutes. It pages through
every `DOCWAIT` item and resolves each from its tracking row as above, which covers the
documents that end with no manifest at all (one that failed, or one refused at ingest,
which the host records as `FAILED`), a signal that was missed, and a stack with
document versioning turned off. It fails, with `DocumentTimedOut`, an item past its
`expiresAt`, and with `DocumentFailed` (cause `NOT_TRACKED`) one that still has no
tracking row an hour after it was submitted (a preprocessing hook that replaces a
document by a redacted copy deletes the original's row). A tracking row recorded more
than 5 seconds before the submission belongs to an earlier document at the same key and
is ignored.

**Timeouts.** A timeout, Step Functions' own (`States.Timeout`) or the sweeper's
`DocumentTimedOut`, is recorded as an `error` event and goes to the step's `onTimeout`,
or else to the workflow's refer step or the built-in refer verdict.

**Idempotency.** The signal claims the `DOCWAIT` item with a conditional write before
it records anything, so an event and the sweeper resolving the same document do not
both act. A `document_result` already recorded for the same submission is not recorded
again, and the waiting items are deleted only when their token is the one resolved. A
claim older than five minutes belongs to a signal that stopped part-way and may be
taken again. Step Functions' answer for a token it no longer holds (`TaskTimedOut`,
`InvalidToken`, `TaskDoesNotExist`) is logged at warning, without the token, and
swallowed. Neither function logs a token, an identifier value, an object key or a fact.
Once no step of the case waits any more, the case returns to `running`.

**The result.** A run_profile step's `$output` is:

```json
{"status": "COMPLETED", "class": "Invoice",
 "facts": {"invoice_number": "INV-7", "total_amount": "486.10",
           "line_items": [{"amount": "400.00", "description": "Exam"}]},
 "sections": [{"class": "Invoice", "pages": [1, 2],
               "facts": {"invoice_number": "INV-7", "total_amount": "486.10",
                         "line_items": [{"amount": "400.00", "description": "Exam"}]}}],
 "documentKey": "workflows/c-01JF…/read/invoice.pdf"}
```

* `facts` maps each top-level field of the document's extraction results to its value,
  across its sections in page order; a field two sections both extract keeps the first
  section's value. The results are read from each section's `extraction_result_uri`
  (`OutputJSONUri` on the tracking row) with every JSON number parsed as a `Decimal`,
  and every number is returned as decimal text, so an amount is never a binary float.
* `sections` lists the document's sections in page order as `{class, pages, facts}`,
  where `facts` holds that section's own values. A packet with two invoices has two
  `Invoice` sections, so the step returns both invoices' values; the top-level `facts`
  keeps the first one's. A section whose result lies outside the document's output
  prefix has no facts.
* `class` is the first section's class.
* The `document_result` event also records, per section, its id, class, pages, facts,
  the fields it contributed, and the confidence and the pages the host recorded for
  each field in its `explainability_info`. The id, fields, confidence and pages per
  field are in the case store, not in `$output`.

When the step has an `output` schema, the facts are validated against it (JSON Schema
2020-12) before the token is resolved. Facts that do not match refer the case, with a
reason naming the first failing path and rule and never a value, recorded as a
`StepRefused` error event and carried onto the refer verdict. Remember that amounts are
decimal text, so an amount field is `"type": "string"` in that schema, and that
extraction returns `null` for a field the document does not have, so a field that may be
absent needs `"type": ["string", "null"]` (or the matching pair) rather than `"string"`
alone: otherwise every document missing it refers. Facts whose result would be larger
than a step result can hold (about 240 KB, `sections` included) also refer, and the
`document_result` event then records no values.

**Limitations.**

* **Blueprint-mode and Pipeline-mode profiles.** The section results are at the same place in both
  modes, `<key>/sections/<sectionId>/result.json` in the OutputBucket (the pipeline's
  extraction service and the BDA results function both write there), with the fields
  under `inference_result`, so `facts` has the same shape. The confidence and page
  evidence come from `explainability_info`, whose contents differ between the two:
  pipeline mode records them only when assessment runs, and Blueprint mode records what BDA
  returns. A field with no recorded confidence simply has none in the event.
* **The host's routing still applies.** A prefix mapping whose conflict mode is
  `mapping` and that governs `workflows/` assigns its own profile over the step's, and a
  scope or tenant rule can refuse the document at ingest, which fails the step.
* **A document referenced in the InputBucket is processed twice**: once when it was
  uploaded, and once under the step's profile at its workflow key.
* **Order of `documents` across fork branches.** The join appends the branches'
  documents in branch order, while the case store appends them in the order they were
  submitted. When the two differ, the next step records `documents` in branch order
  with a `context_exported` event.

### Waiting for a correlated document

A `wait_document` step waits for a document the case did not submit: one that arrives
on its own through any ordinary upload to the host (the web UI, the SDK, the CLI, a
direct S3 upload), and carries the case's identifier. Once the host has processed it,
the step's result is the one a `run_profile` step gives, and the document is read where
the host wrote it; nothing is copied.

```json
{"id": "vet", "type": "wait_document", "title": "Vet notes",
 "correlateBy": "claim_number", "documentClass": "VetNotes",
 "matchFact": "claim_number", "timeoutSeconds": 604800, "onTimeout": "ask-again",
 "export": {"as": "{% $merge([$context, {'vet': $output.facts}]) %}"}}
```

| Field | Meaning |
|---|---|
| `correlateBy` | The case identifier to wait on, a lowercase word (`claim_number`). Validation refuses any other shape, because identifiers are stored lowercase and an attribute key decodes to that shape |
| `documentClass` | Optional. Only a document whose class (its first section's) is this one, compared without regard to case, resolves the wait |
| `matchFact` | Optional. The extracted field compared with the identifier when the document carries no attribute for it; empty means the identifier's own name |
| `timeoutSeconds`, `onTimeout` | The deadline (14 days by default) and where a timeout goes; empty means refer |
| `profile` | Optional. Only a document the host processed under this configuration profile resolves the wait. The host records the profile its intake chose on the document's tracking row (`ConfigVersion`): the upload's `config-version` metadata, a prefix or attribute mapping, or the stack's active profile. A document processed under another profile leaves the wait going, so reprocessing it under this profile resolves the wait. Empty means any profile |

**Registration.** The step compiles to a `Task` on
`arn:<partition>:states:::lambda:invoke.waitForTaskToken` with `TimeoutSeconds` set to
the step's `timeoutSeconds`, as a run_profile step does. The step function reads the
case's identifier named by `correlateBy`; a case without one refers at once (an `error`
event, `WaitRefused`, and the token resolved with the refer). So does a step whose
`profile` the stack does not have, checked as a run_profile step checks its profile.
Otherwise it writes, in `CasesTable`:

* `WAIT#<correlateBy>#<value>` / `CASE#<caseId>#<stepId>`, the **waiter**: `caseId`,
  `stepId`, the task token, `documentClass`, `matchFact`, `profile`, `since` and
  `expiresAt` (the deadline, which is also the table's time to live);
* `CASE#<caseId>` / `TOKEN#<stepId>` with `kind: wait_document`, the same token item a
  run_profile step stores, naming the waiter's key;
* `WAITFACTS` / `<correlateBy>#<matchFact>`, which fields the correlator reads for an
  extracted match, kept for as long as the longest-lived waiter that needs it.

It records `wait_started` (`{waitingFor, correlateBy, matchFact, documentClass, profile,
since, expiresAt}`, never the identifier's value), sets the case `waiting` with
`waitingOn` `{kind: "document", stepId, since, expiresAt, waitingFor: <correlateBy>,
documentClass, profile, title}`, and returns. A sender can read there which profile to
upload under.
A retried invoke of the same state renews the token and registers nothing new.

**Correlation (decision D-18).** The OutputBucket rule that serves run_profile steps
matches every document's run manifest and review status object, not only those under
`workflows/`. For a document outside `workflows/`, `DocumentSignalFunction` reads the
document's tracking row with a consistent read and goes on only when its `ObjectStatus`
is `COMPLETED` with no open review (a review status object saying `complete` or
`not_reviewed` also counts). A failed, rejected or held document resolves nothing, and
the wait goes on. It then looks for waiters in two passes:

1. **Identifier.** The host stores the attributes it read at intake on the tracking row
   as `DocumentAttributes` (`idp_common.dynamodb.service`, written on create and read
   back into `Document.attributes`). An upload sent with the S3 metadata
   `idp-attr-claim-number: CLM-7` carries `claim_number: "CLM-7"`, because intake turns
   `-` in the metadata name into `_` (see [Document attributes](document-attributes.md)).
   Each attribute whose key is an identifier name and whose value is text or an integer
   names one partition, `WAIT#<key>#<value>`, which is read.
2. **Extracted.** Only when the first pass found no live waiter: for each `WAITFACTS`
   registration, the document's extracted field `matchFact` (a top-level field of its
   facts, read as a run_profile step reads them) names `WAIT#<correlateBy>#<value>`,
   and only waiters with that `matchFact` count. A `correlateBy` the document carries
   as an attribute is skipped here, so an attribute that names another claim is never
   overruled by an extracted value.

A waiter counts when it is before its deadline, when the document was processed under
its `profile` if it names one (the tracking row's `ConfigVersion`; a row with none
matches no profile), and when the document is of its `documentClass` if it names one.
The profile is compared first, because the class and the facts are what the document's
own profile read. Then:

| Waiters that count | Outcome |
|---|---|
| None | Nothing is recorded anywhere, and the waiters go on waiting. The function logs, without any value, that no step waits, or how many waiting steps it passed over because they read another profile's documents |
| Exactly one | The waiter is claimed with a conditional write; `wait_resolved` (`{method: "identifier"` or `"extracted", documentKey, correlateBy}`) and `document_result` (as a run_profile step's, plus `label` and `method`) are recorded on its case, the token succeeds with `{status, class, facts, sections, documentKey}`, and the waiter and token items are deleted. The case returns to `running` when no other step of it waits |
| Two or more | The document is attached to no case. Nothing is recorded on any case, the `WorkflowCorrelationAmbiguous` metric (namespace `IDP/Workflows`, dimension `StackName`) is incremented, and the log records how many matched, without the value |

Two steps of the same case waiting on the same value count as two, so they are
ambiguous too, unless their profiles or classes tell them apart. Facts larger than a
step result can hold refer, as for run_profile.

A document under another profile does not refer the step, because the same document can
still be read the step's way: reprocessing it with the step's profile chosen (the web
UI's **Reprocess** and the API's `reprocessDocument` both offer the choice) announces it
again, and then it resolves the wait. A refer would end the wait for good, and any
upload carrying the identifier could cause one.

**Replay.** The state machine's `Assign` for an `ok` result writes `facts.<stepId>` and
appends `{stepId, key, class, label, status}` to `documents`, and the case store's fold
of `document_result` does the same, adding the entry when the case has none for that
step and key (a run_profile step's entry already exists from `document_submitted`).
`test_correlation.py` runs a compiled wait, at the top level and inside fork branches,
through the test interpreter and checks the fold against the execution at every step.

**Timeouts and the sweeper.** Step Functions' own timeout, or the sweeper's
`DocumentTimedOut`, goes through the step's timeout task to `onTimeout` or refer, and
that task (like the step's error task) deletes the waiter, so a document arriving later
resolves nothing. The 15-minute sweep reads the waiters and registrations in the same
scan as the run_profile items: a waiter past its deadline is claimed and its token
failed with `DocumentTimedOut`; a waiter whose case has closed or failed, or whose
token is no longer the step's, is deleted; an expired `WAITFACTS` registration is
deleted.

**Idempotency** follows the run_profile signal: the claim comes before anything is
recorded, a claim older than five minutes may be taken again, `wait_resolved` and
`document_result` are not recorded twice for the same wait, and a spent token is logged
at warning and swallowed. Nothing logs a token, an identifier value, an object key or a
fact.

**What an operator needs.** Nothing beyond enabling workflows: correlation reads the
attributes from the document's own tracking row, so the host's
[indexed attribute keys](document-attributes.md#choosing-the-indexed-keys) are not
needed, and indexing `claim_number` changes nothing here (it serves the document
lookups in the UI and the API). The uploader must send the attribute (or the profile
must extract the field the step's `matchFact` names), and, when the step names a
`profile`, upload under it, with `config-version` metadata or through a prefix or
attribute mapping that assigns it. The host's document versioning must be on (the
default), because the run manifest is the event that announces a completed document; a
document that is not reviewed and has no manifest is not seen.

**Not done in this slice.**

* **Triage.** SPEC §6.3 sends a document with no waiting case, or with two or more, to a
  triage task in the workflow's triage queue, or starts a new case when a trigger
  accepts its class. Here, no match is ignored and an ambiguous match is counted and
  logged; the triage queue is a later slice.
* **A document that arrived first.** Only documents processed after the waiter exists
  are seen; one processed before the step started is not looked up. A later reprocess
  of it announces it again, and then it can resolve the wait.
* **Re-running under the step's `profile`.** The step does not run its profile on a
  document uploaded under another one. That would need a copy under `workflows/`, as
  run_profile makes, and the document signal function reads only the OutputBucket. A
  definition gets the same result with a `run_profile` step after the wait, whose
  `document` is the awaited document's `documentKey`.
* **A sweep for missed events.** The sweeper fails and cleans waiters but cannot find a
  document whose event was missed, because no index maps a value to documents without
  the host's attribute index; a reprocess announces the document again.

### Steps that do not run yet

`collect_set` steps, an `action` whose target is an `https` binding, a `lookup` of
`cases`, and a `human_task` or an `agent` step inside a fork branch validate, so a
definition can be written ahead of them, but this release does not run them. The
compiler turns each into a `Pass` state that refers with the reason, and a compile
records an error for a revision that uses one, so it cannot be activated. There is no
override: no API flag activates such a revision. A
human task inside a fork waits because two branches would both write `answers`, and the
join does not merge that key per step as it does `decisions`. An agent step inside a fork waits
for the same reason with `agentOutputs`.

### Human tasks

A `human_task` step puts a judgment call in front of a person as a **review item** in
the host's review queues, and the case waits until the person submits or rejects the
item, or its time runs out. The person works the item in Review Studio (see
[Review items for workflow cases](review-queues.md#review-items-for-workflow-cases)).

**Task types.** A definition declares its kinds of task in a top-level `taskTypes` map,
and a `human_task` step names one as `taskType`; validation refuses a step whose task
type does not exist. A task type is:

| Field | Meaning |
|---|---|
| `title` | What the task asks for, shown when the step has no `title` of its own |
| `queue` | The review queue its items wait in, by its id (lowercase letters, digits, `_`, `.`, `-`). Empty means the workflow's own queue, `wf-<workflowId>`. A step's `queue` replaces it |
| `questionnaire` | The questions, in the host review queues' questionnaire format (`{"questions": [...]}`, snake_case, as [Review queues](review-queues.md#questionnaires) describes). It is checked by the host's own validator, so the question types, keys generated from labels, **Show when** rules and the 64 KB bound are the review queues' own. A task type needs at least one question |
| `content` | The content part types its tasks show, in order: the review queues' `reason`, `facts`, `line_items`, `citation`, `checks`, `prior_results`, `totals`, `draft` and `document`. `policy_clause`, `prior_cases` and `accumulators` are accepted for `citation`, `prior_results` and `totals` |
| `sla_seconds` | When a task is due, in seconds after it is created. It is the item's due date, not an expiry: a task expires when its step's `timeoutSeconds` passes. A due date later than the step's timeout is a validation problem |
| `override` | Optional. `{"when": "{% … %}"}`, a JSONata condition saying when an answer overrides what the workflow routed, evaluated in the state machine once the task is answered, over the context with the answer merged and the task's result as `$output`. True counts a `ReviewerOverride` metric; it changes nothing about the case. See [Workflow API](workflows-api.md#metrics) |

**The queue and its questions.** The item answers its queue's questionnaire: the
questionnaire's id is the queue's id, and its version is the queue's version when the
item was created. A workflow does not write its queues' questions yet, so create the
queue once from the task type's questionnaire, for example with `idp-cli review-queues
create --questionnaire-file` or the SDK's `review_queues.create`. The step refers the
case when the queue is missing, is switched off, or asks other questions than the task
type.

**Content parts.** The step's `context` expression builds what the task shows. Its value
is either a list of parts, each an object with a `type` (written `{type, data}`, or with
the part's fields beside its `type`, as the insurance claims extension writes them), or an
object keyed by part type. The step keeps only the types its task type declares (the
`task_created` event lists the ones left out), names a part by the review queues' type
when it is written with another accepted name, and refuses content over 200 KB. The content is computed
once, when the task is created, so a task shows what the case knew at that moment. The
review item keeps the parts, and Review Studio shows them beside the questionnaire, in
order. The fields of each part type that it shows are in the review queues module
README ("Content parts"); a `document` part names a document by its key, such as a
`run_profile` step's `documentKey`, and opens its pages. The text of a `draft` part
whose `editable` is true is one the person may edit.

**The answer flow.**

1. The step's state is a `lambda:invoke.waitForTaskToken` task with `TimeoutSeconds` set
   to the step's `timeoutSeconds`. The step function records `task_created`, puts the
   review item `CASE#<caseId>#<stepId>` in the queue, keeps the task token in the case
   table, sets the case to `waiting` (`waitingOn: human_task`) and returns. The item
   holds the case and its title, the workflow's revision and name, the step and its
   title, the task id as its correlation id, the reason, the due and timeout times, and
   `test` when a test case created it. The case's title is its identifiers in words, by
   name ("Order number 1042 · Region west"), or "Case" and the end of its id when it
   has none. Review Studio names the item by it. A retried invoke of the same state
   finds the live item, gives it the newer token, and creates nothing.
2. A person claims the item in Review Studio and submits or rejects it. The review
   queues check the answers against the item's questionnaire version (required
   questions, types, choice keys, ranges, lengths, and `null` for a hidden question; a
   Reject does not require answers), save the result, and write it to
   `cases/<caseId>/<stepId>/review/result-<cycleId>.json` in the OutputBucket.
3. That object's event reaches `DocumentSignalFunction`. It checks that the result
   names the case, step and cycle its key names, and that its correlation id is the task
   id of the token the step waits with. It takes the token from the case table, sets the
   case back to `running`, and calls `SendTaskSuccess` with
   `{"status": "ok", "output": {"answers", "answeredBy", "answeredAt",
   "questionnaireVersion", "drafts"}}`, adding `"outcome": "rejected"` for a Reject. It
   then records `task_answered`. `answeredBy` is `{"kind": "user", "id", "email"}` with
   the person's email address as `id`, because the review queues name the person by
   email. `drafts` holds the person's edits of the item's editable `draft` parts, by the
   part's `name`, and is `{}` when there are none.
4. The state's `Assign` writes the answers to `answers.<stepId>`, which is where replay of
   `task_answered` puts them, and applies the step's export, in which `$output` is the
   object above. A routing `Choice` continues to the next step. When the task type
   declares `override`, two Task states sit between the task and its route: the first
   evaluates `override.when` and passes the result to the step function, which counts a
   `ReviewerOverride` metric when it is true; if the condition fails to evaluate, its
   `Catch` goes to the second, which tells the step function so it logs the failure.
   Both pass the task's result through unchanged and catch everything, so the case
   reaches its route whatever happens in them.

A result can arrive twice: the review queues write it again when the item did not end
after the first write, and EventBridge can deliver an event twice. The second resumes
nothing, because the first took the token. If Step Functions answers `TaskTimedOut`,
`TaskDoesNotExist` or `InvalidToken`, the execution no longer waits, and a
`task_expired` event is recorded. Any other failure of `SendTaskSuccess` puts the token
back and the case back to `waiting`, and the event's retry tries again. If recording
`task_answered` fails after `SendTaskSuccess` succeeded, the answer is still in the
item's result, and the next step's export recording records `answers` as
`context_exported`, so replay still matches the execution.

**Expiry.** Step Functions' own timeout drives the case: `States.Timeout` goes to a task
that withdraws the item with the reason `expired`, records `task_expired`, sets the case
back to `running`, and goes to the step's `onTimeout` (or refers, with "no answer …
within its time"). Any other failure of the state goes through the error task, which
also withdraws the item. A failed, timed-out or aborted execution withdraws its case's
open items. The review queues refuse a Submit or Reject after the item's timeout time.
The expiry also takes the step's task token, so an item a person submitted just before
its step timed out keeps its result, and that result resumes nothing. There is no
sweeper.

**Who works a task.** The review queues' roles decide: Admins work and assign items,
the Annotators listed on a queue work its items, and Reviewers work production queues
(see [Annotators and review queues](rbac.md#annotators-and-review-queues)). A review item
has no configuration profile, so a person whose `allowedConfigVersions` is set does not
see it. A result comes from a signed-in person, the review queues' `PERSON_REQUIRED`
rule.

**Storage.** The item is a case item in the host's review table: its partition is
`CASE#<caseId>#<stepId>`, and the review queue paths that need a document skip it (see
"Case items" in `lib/idp_common_pkg/idp_common/review_queues/README.md`). The step
function's role may write only `CASE#*` partitions there, read queue definitions and
questionnaire versions, and give back a claim when it withdraws a claimed item
(`WorkflowStepsReviewItemsPolicy` in `nested/workflows/template.yaml`). The case table
keeps the task token as `CASE#<caseId>` / `TASKTOKEN#<stepId>`, with the sequence number
of the `task_created` event it belongs to. The token carries no index keys and no
operation returns it. The step's resume or its expiry takes it, whichever comes first,
and only that one records how the task ended.

A step that runs again starts a new cycle of its item once the earlier one has ended,
with a new `task_created` event. The task id encodes the case, the step and that event's
sequence number, so a result for the earlier cycle no longer matches the token.

**Tasks in the case table.** Before review items, a human task step wrote its task to
the case table (`CASE#<caseId>` / `TASK#<stepId>`, listed through the `Tasks` index),
and the Workflow API's task operations work those tasks (see
[Workflow API](workflows-api.md#human-tasks)). A step writes none now.

### Action steps

An `action` step sends one message to a **target** the definition binds, at least once
(SPEC section 6.7).

**Bindings.** A definition declares its targets in a top-level `bindings` map, and an
action step names one as `target`; validation refuses a step whose target is not bound.

```json
"bindings": {
  "letters": {"kind": "sqs", "queueArn": "arn:aws:sqs:us-east-1:111122223333:rfi-out"},
  "clinic":  {"kind": "https",
              "apiDestinationArn": "arn:aws:events:us-east-1:111122223333:api-destination/clinic/…"}
}
```

⚠️ **Only SQS targets are sent to in this release.** An `https` binding (an EventBridge
API destination) validates, but a compile records an error for a revision with an action
that sends to one, and the compiler turns such a step into a refer. Sending through an API destination
needs a stack-owned event bus with one rule per approved target and a role that invokes
the destination, created and removed with the revision; that is left to a later
release rather than shipped half-built.

**Why a draft cannot send anywhere.** Three checks stand between a definition and a
send, and each is independent of the others:

1. `compileRevision` records an error for a binding whose queue is in another
   partition, Region or account than the stack's, and `activateRevision` writes the
   revision's `approvedBindings` (`{targetId: {kind, arn}}`) in the same conditional
   write that makes it live. An approved revision's bindings never change again, and
   only a person in the Admin group activates.
2. The step function reads the case's revision from the definitions table and sends
   only when the revision is approved (or retired, for the cases already running on
   it) and the step's target has a binding equal to its `approvedBindings` entry.
   Anything else refers the case with the reason. A test case on a draft revision does
   not execute at all, except a calibration run's case, whose message is captured and
   never sent (see [Calibration](#calibration)).
3. The step function's role may call `sqs:SendMessage` only on queues in the stack's
   account and Region that carry the tag `idp:workflow-target` = `true`. The queue's
   owner sets that tag, so a binding to a queue nobody tagged fails with
   `AccessDenied` even after activation.

The definition supplies the ARN, so the role's resource is every queue name in the
account and Region; the tag condition is what narrows it to the queues meant for
workflows. A queue encrypted with a customer managed key also needs the role in the
key's policy; the role holds `kms:GenerateDataKey` and `kms:Decrypt` only through SQS
(`kms:ViaService`).

**The message.** The step's `payload` expression is evaluated in the state machine and,
when the step has a `payloadSchema`, validated against it with `jsonschema`; a payload
that fails refers the case, naming the failing paths and keywords but no values. The
body is:

```json
{"caseId": "c-…", "stepId": "send", "workflow": {"id": "rfi", "revision": 3},
 "idempotencyKey": "c-…:send:1", "payload": { … }}
```

**Idempotency.** Delivery is at least once, so a consumer deduplicates on
`idempotencyKey`, `<caseId>:<stepId>:<visit>`. `visit` counts the step's sends in the
case. The compiler passes the state's entered time with the arguments, which a retried
invoke shares and a second visit does not: a retried invoke finds the `action_sent`
event of its own visit and returns it without sending again, and a definition that loops
back to the step sends under the next key. If the send succeeded but recording it did
not, the retry sends again under the same key. A FIFO queue (a name ending `.fifo`) also
gets `MessageGroupId` (the case id) and `MessageDeduplicationId` (the SHA-256 of the key),
so SQS drops that duplicate itself within its five-minute window.

**Retries and failure.** The SQS client retries throttling (standard mode, five
attempts); throttling that outlasts it is re-raised as `TransientError`, which the task
retries. Any other refusal (`AccessDenied`, a missing queue, a KMS error) fails the
invoke with `ActionDeliveryFailed` naming the error code, and the step's error task
records an `error` event and refers the case. That error event is the record of the
failed delivery, so there is no dead-letter queue.

**What is recorded.** `action_sent` holds `{target, kind, messageId, idempotencyKey,
captured, payloadSha256, payloadBytes}`, and the payload itself when it is at most
64 KB; a larger one is recorded by its hash and size only. The step's output (`$output`
in its export) is the same without the payload. No payload is logged.

**Test cases.** A test case on an approved revision runs its action steps but sends
nothing: the message is recorded as `captured` with no `messageId`, which is the capture
sink SPEC section 9 describes for test runs. A calibration run's cases are test cases, so
the same holds for them.

### Agent steps

An `agent` step is one Bedrock Converse call with everything it sees and produces
declared in the definition (SPEC section 6.7, decision D-21):

| Field | Meaning |
|---|---|
| `prompt` | The instruction. `{{ path }}` places the value of one of `reads`; a placeholder naming anything else is a validation problem |
| `reads` | Dotted paths into the case context (`inputs.clinic`, `decisions.assess`, `facts.readBill.total`), not JSONata. These values, and nothing else from the case, are sent to the model |
| `output` | A JSON Schema of `"type": "object"`, inline or by `ref`. Its property names must be ones Bedrock tool use accepts (letters, digits, `_`, `.`, `-`) |
| `model` | An inference profile id. Empty means the stack's `WorkflowsAgentModelId` parameter, whose default is the solution's default extraction model, `us.anthropic.claude-sonnet-5` |

**What an agent sees.** The compiler evaluates exactly the declared paths in the state
machine (`` {'reads': {'inputs.clinic': $context.`inputs`.`clinic`, …}} ``), so the values
are visible in the compiled state and an approver reads the list in the definition; a
missing path is sent as `null`. The step function sends the instruction with its
placeholders filled, then the read values it did not place as a JSON block inside
`<case-values>` tags, under a fixed system prompt that says case values are data and
not instructions. Nothing else from the case reaches the model, and no tool other than
the answer tool is offered.

**The call.** It goes through the host's `BedrockClient` (`idp_common.bedrock`), so the
retries, the per-model request rules and the metering are the host's. The model is
offered one tool, `respond`, whose input schema is the step's output schema; the tool
choice is left to the model and no temperature is sent, because the current Claude
models refuse a forced tool choice or sampling parameters, and the client's own
per-model rules decide the rest. Bedrock's strict structured-output mode is not used:
the host client does not send it (see `lib/idp_common_pkg/idp_common/bedrock/README.md`),
so the answer is validated instead. A prose answer, or a tool input that fails the
schema, is retried once with the failing paths and keywords named. A second failure
records an `error` event with the code `AgentOutputInvalid` and refers the case.

**The model and its grant.** The step function's role may invoke only the inference
profile `WorkflowsAgentModelId` names, and the foundation models only through that
profile (`bedrock:InferenceProfileArn`). A compile therefore records an error for an agent
step whose `model` names another profile, and the step function refuses it again before calling
Bedrock. The parameter is the workflows stack's, with a default; the main stack does not
pass it. The stack's Bedrock guardrail (`BedrockGuardrailId` and `BedrockGuardrailVersion`)
is passed and applied to the call as the pipeline's are; a guardrail intervention leaves
no tool call, so it is retried once and then refers the case.

**What is recorded.** `agent_output` holds `{model, inputTokens, outputTokens, output,
readsUsed, attempts, metering}`. `metering` is the host's usage map, keyed
`Workflows/bedrock/<model>`. The output reaches the context only through the step's
export, as any step's does. The Bedrock client logs request text at INFO, so its logger
is raised to WARNING for the call: no prompt, read value or output is logged.

**Agent-derived values are marked.** After an agent step answers, the runtime appends its
id to the context's `agentOutputs` (in the state machine and in the case store's fold).
The compiler also works out, for each decision step, which agent steps' exports its
`inputs` may read: an agent step whose export writes literal keys counts when the inputs
read `$context.<key>`, and an agent step with a non-literal export, or inputs that read
`$context` whole, counts always. When such a decision runs after one of those agent
steps answered, its `decision_evaluated` event carries `agentValuesRead` with their ids,
so the decision trace says that a rule read a value a model produced. The detection is
static and by top-level key: it can mark a decision that read only another part of the
same key, and it does not look at switch conditions or verdict amounts.

### Requesting information: agent, task, action

The v1 use of an agent step (D-21) is a request-for-information letter that a person
approves before it is sent. The chain is three steps:

1. An `agent` step drafts the letter, exported as `{'rfi': $output}`.
2. A `human_task` shows it as an editable `draft` part, `{'type': 'draft', 'name':
   'letter', 'label': 'Letter', 'text': $context.rfi.text, 'editable': true}`, and
   exports its answer as `{'approval': $output}`. The answer's `drafts` holds the
   person's edit of an editable draft part, which Review Studio shows as a text box.
3. An `action` step sends `$exists($context.approval.drafts.letter) ?
   $context.approval.drafts.letter : $context.rfi.text`, the person's edit when there is
   one and the model's draft otherwise, after a switch on the task's answer.

`test_actions_and_agents.py` runs this chain in the ASL test interpreter with a stub
model, moto SQS and the review queues, answering the task's review item with and
without an edit of the letter, and checks replay against the execution's context at the
agent, task, action and verdict steps.
`nested/workflows/scripts/e2e_rfi.py` ran it against a deployed stack through
`answerTask`, and does not run against review items yet. Nothing in the runtime
requires the task between the agent and the action: the definition does, and the
approver reads it.

### Calibration

A **calibration set** belongs to one workflow or to one rule set, and holds up to 50
named **cases**, each with the outcome it should reach. A **run** checks one revision, a
draft or an approved one, against the cases, and records for each case what it reached
and how that differs from what was expected. This is the workflow test runner of SPEC
section 9; the operations are in [Workflow API](workflows-api.md#calibration).

**Storage.** In `WorkflowsTable`:

* `CAL#<kind>#<id>` / `META` holds the set's `version`, a counter that every change to a
  case of the set increments (a put that changes nothing does not);
* `CAL#<kind>#<id>` / `CASE#<name>` holds one case, with who last changed it and, once a
  person has edited its expected outcome, `editedBy` and `editedAt`;
* `CAL#<kind>#<id>` / `VER#<n>` keeps version n of the set, written in the same
  transaction as the change that made it: per case its name, a SHA-256 hash of the case as
  stored (keys sorted) and its expected outcome, with the change's time and actor. The
  transaction is conditional on the set still being at the version the change read, so a
  kept version is the set as it was, and of two changes to one set at the same time the
  later answers `Conflict`. The cases of a version are at most 350 KB, which bounds the
  set's expected outcomes together; a change past that is refused;
* `CAL#<kind>#<id>` / `RUN#<startedAt>#<runId>` lists the set's runs;
* `CALRUN#<runId>` / `META` and `CALRUN#<runId>` / `CASE#<name>` hold a run: what it ran
  (kind, id, revision, the set version it read, whether it ran every case), its counts and
  status, and per case the expected outcome copied at the start, the case it started, what
  it reached and the mismatches.

Run and version records have no expiry, so they can be read when a revision is
activated. The cases a run starts do expire (see below).

**A case of a workflow set** carries `inputs` (the workflow input), `documents` (by step
id: an `s3://` URI in the stack's TestSetBucket, InputBucket or OutputBucket to process
in place of the document the definition names, or `{class, facts, sections?, key?}`,
a result to answer with, where `sections` lists `{class, pages, facts}`), `answers`
(by human task step id: `{answers, drafts?}`, or the answers themselves),
`agentOutputs` (by agent step id), `records` (by record lookup step id: the record the
step answers with), `policy` (a fixture policy record, checked as `putPolicy` checks
one), `accumulatorsBefore` (`{name: used}`) and `expected`. **A
case of a rule set set** carries `facts` (the model's input data by name, amounts as
decimal text), optionally `model` (needed when the rule set has more than one),
`outputs` (`{verdict, amount}`, the decisions to read; `Outcome` and `Payable amount` by
default) and `policy` (an object, such as `{declarations}`, that lookup parameters
read), and `expected`. `expected` is `{verdict, amount?, missing?, ruleHits?}`;
`rules` (rule ids, or `<decision>/<rule>`) is accepted beside `ruleHits`.

#### A workflow run

`startCalibrationRun` checks the revision (a draft or approved revision with no problems,
using no step this release cannot run), then picks its state machine: an approved
revision's own, or for a draft one compiled from the draft's current text and named
`<StackName>-wf-<workflowId>-d<n>`, created on the first run and updated by later ones
when the draft has changed. It then records the run and starts every case as a **test
case** on that state machine, in the same request. A run is limited to 50 cases because
starting them must finish within API Gateway's 29 seconds.

A run's case is an ordinary test case with three additions: its META names its run
(`calibration: {runId, name}`), every item of it carries `expiresAt` (the case table's
time to live) seven days after the run started, and it writes no `IDENT#` items, so no
`searchCases`, identifier listing or correlation ever finds it. A Viewer does not see it,
as with every test case. Its script (the case's documents, answers, agent outputs,
records, fixture policy and starting totals) is a `CASE#<caseId>` / `CALIBRATION` item,
written before its execution starts; a step of a calibration case that finds no script
fails rather than run against the live services.

How each step behaves in a calibration case:

| Step | In a calibration case |
|---|---|
| `lookup` (`policy`) | Reads the case's fixture policy, never the policies table. A policy number the fixture does not have is not found. The fixture's rule set may be a draft revision |
| `lookup` (`record`) | Answers with the case's record for the step, read as a file's record is, and never reads the InputBucket. `lookup_result` says `scripted: true`. A step the case gives no record finds none, as a policy number the fixture does not have is not found. The rule set the record names may be a draft revision |
| `lookup` (`accumulator`), `accumulate` | Read and write totals in the case table under `CALRUN#<runId>#CASE#<caseId>#ACC#<policy>#<insured>#<period>`, starting from the case's `accumulatorsBefore`, each with the case's expiry. The totals belong to the one case, so cases of a run that share a policy number neither see each other's deltas nor contend for the same items. The policies table is never read or written |
| `decision`, `switch`, `fork`, `verdict` | As in any case |
| `human_task` | No task is created and nobody is asked. The step checks the script's answers against the task's questionnaire with the host's `check_answers`, records `task_answered` with the actor `{kind: "calibration", id: <runId>}`, and resolves its own task token with `SendTaskSuccess` before it returns, so the execution goes on at once. A step the script does not answer, or answers with something the questionnaire refuses, fails (the error is `CalibrationScriptError`) and the case refers |
| `wait_document` | Registers no waiter. The script's `{class, facts}` for the step is recorded as `wait_resolved` (`method: "calibration"`) and `document_result`, and resolves the token at once. A missing document, or one of another class than the step's `documentClass`, fails the step as above |
| `run_profile` | With a scripted `{class, facts, sections?}`, answered at once as `wait_document` is, and nothing is processed. Otherwise the document (the case's URI for the step, or the one the definition names) is submitted through the host pipeline as for any case, with `submission-source: test-studio` (see below) |
| `action` | Captured, never sent: `action_sent` has `captured: true` and no `messageId`, as for every test case. On a draft revision the step checks only that the target is bound, since a draft has no approved bindings |
| `agent` | With a scripted output for the step, the output is checked against the step's output schema and recorded as `agent_output` with `scripted: true` and no model; otherwise the model is called as for any case, and the event says `scripted: false` |

**Documents and review.** A calibration document is submitted with the S3 metadata
`submission-source: test-studio`, the value the host's own Test Studio copier writes
(`src/lambda/test_file_copier`). From the host's code, with nothing observed on a deployed
stack:

* Review routing never holds such a document in a review queue: `routing_step.decide`
  answers `continue` with the reason `test_studio` before anything else, and
  `review_mode` reads it as legacy. So no review queue item, no claim and no review status
  object is written for it, and it cannot reach `HITL_IN_PROGRESS`. Of the mechanisms
  available this is the one that guarantees no production queue item, which is why it was
  chosen over resolving a hold afterwards.
* The legacy review mode still applies its marking. Under a profile with `hitl.enabled`
  and a section below its confidence threshold, the host sets `HITLStatus` to
  `PendingReview` on the tracking row, as it does for any Test Studio document, and the
  document then shows in the document list's legacy review filter. The document signal
  function does not wait for that mark when the `DOCWAIT` item names a run, because a
  calibration run measures the machine's output; a review-queue hold would still hold.
* Prefix and attribute mappings do not apply (an internal producer pins its own profile),
  so the step's profile is always the one processed.
* Under strict tenant isolation, a document under `workflows/` belongs to no tenant. The
  internal-producer exemption admits it when the step's profile belongs to no tenant
  either; when the profile is a tenant's, the Test Studio exemption needs a Test Studio
  test run record, which a calibration document does not have, so the host refuses it and
  the case refers.
* The document is not part of any Test Studio test run, so it is not scored against a
  baseline or counted in a test run's results.

**Completion.** A run completes asynchronously, recorded by the step function rather than
by a runner of its own. Every execution of a calibration case ends in one of two ways the
step function already sees: a verdict (every path of a state machine ends in one,
including the built-in refer and information-not-found verdicts), or a failed, timed-out
or aborted execution, which `WorkflowExecutionEndedRule` sends to it. At the verdict the
step function compares the case's verdict, amount, missing items and the table rows its
decisions matched with the expected outcome copied into the run, and records the result
with a conditional write, so a retried invoke records nothing twice; a failed execution
records the case as `error`. A case that could not start (inputs that do not match the
input schema, an execution Step Functions refused) is recorded as `error` by the API
when it starts the run. The write that records a run's last case sets the run `passed`
when every case passed, and `failed` otherwise. A separate runner (a Lambda polling the
executions, or a rule of its own) was not needed: it would add a function, a trigger and a
polling interval to learn what these two paths already learn at the moment it happens.
The step function's role may write only `CALRUN#` items of `WorkflowsTable`.

A case whose execution waits, for a document the host is still processing, keeps its run
`running` until the step's own timeout, a day by default. There is no run-level deadline.

**The comparison.** Each field `expected` names is compared, and a field it does not name
is not: the verdict exactly; the amount as a decimal, so `"486.00"` equals `"486"`, and
`"amount": null` expects no amount; `missing` as a set of item names; each of `ruleHits`
(and `rules`) must be among the rows the case's decisions matched. A case whose events
carry a `CalibrationScriptError` fails with that message whatever its verdict, so a case
whose script did not answer a task cannot pass by being referred. A case in which the
decision engine refused a model, such as one that does not compile, is recorded as
`error` whatever its verdict, with the engine's code in its mismatches: it refers as at
runtime, but no rule of the model ran.

#### A rule set run

A rule set run starts no execution. It evaluates the rule set revision's model with the
KIE engine on each case's `facts`, in the request, with the verdict decision required as
a decision step requires its outputs: a missing input gives `info_not_found` and names
the input, and any other null or error gives `refer`. A model the engine refuses refers
too, but the case is an `error`, as in a workflow run. There is no policy lookup, so the
run fills `facts.Parameters` from the revision under test: `document` and `owner`
values, and for each lookup, its field from the case's `policy` when the case has one,
else its default, as a real case reads the policy record. A lookup with neither is left
out. A parameter the case's
`facts.Parameters` gives wins, so a case can test a value of its own. Each result's
`actual.parametersFilled` records what was filled, in the `lookup_result` event's shape
(see [Parameters](#parameters)). The run is complete when
`startCalibrationRun` answers. `facts` are the model's inputs, not a document's extracted
fields: a mapping from extracted fields to inputs is what a workflow's decision step
does, so testing that mapping needs a workflow run.

#### Activation (D-23)

`activateRevision` chooses which revision is live, as activating a
[configuration profile](configuration-profiles.md) chooses the profile new documents are
processed with. It needs a successful compile of the revision and no calibration run, for
a workflow or a rule set, whatever the revision's `source`: a revision the designer
wrote, or one whose run failed, can be made live. A run is information for the person
activating. It records the revision it ran, the set version it read, whether it ran the
whole set, when it started and which cases passed, and activation keeps a summary of the
latest such run in `activated.checks`. A run whose `startedAt` is earlier than the
revision's `updatedAt` tested an earlier text of the revision, and the summary leaves it
out. Activation still refuses a revision that has not compiled (see
[Compile, activation, retirement and naming](#compile-activation-retirement-and-naming)),
and no service role can activate.

#### What a run does not isolate

* **Model calls.** An agent step without a scripted output calls the stack's model, which
  costs what any call costs and sends the step's declared reads to Bedrock.
* **Document processing.** A `run_profile` step without a scripted result processes the
  document through the host pipeline: it is billed like any document, has a tracking row,
  appears in the document list (as a Test Studio document), and is processed under the
  real profile, so the run measures that profile as it is.
* **Definitions.** Each step reads the case's revision when it runs. An edit to a draft
  while its run is in progress can therefore change what later steps of the run read. Such
  a run started before the revision last changed, which its `startedAt` and the
  revision's `updatedAt` show.
* **Expiry timing.** DynamoDB deletes expired items within a few days of `expiresAt`,
  not at it, so a run's cases may be readable for a while after seven days. Run records do
  not expire.
* **State machines.** A draft's `-d<n>` state machine is left in place after the run and
  after activation; like the others, it is not deleted with the stack.

### Retries, errors and failed executions

Every task retries `Lambda.ServiceException`, `Lambda.AWSLambdaException`,
`Lambda.SdkClientException`, `Lambda.TooManyRequestsException` and `TransientError` (a
transient cause the function re-raises under that name) six times, from 2 seconds with
backoff 2 and full jitter. Every task catches `States.ALL` and goes to an error task that
records an `error` event and then refers, so a failure is never a silent pass. If even
the built-in refer verdict cannot be recorded, the execution fails.

A JSONata error in a `Choice` or `Pass` state, or any other failure the state machine
cannot catch, fails the execution. An EventBridge rule on this stack's workflow state
machines sends every `FAILED`, `TIMED_OUT` and `ABORTED` execution to the step function,
which records an `error` event and marks the case `failed`, so no case stays `running`
with nothing running it. `startCase` does the same when `StartExecution` itself fails.

### Starting a case

`startCase` on an approved revision stores the case, then starts an execution of the
revision's state machine named after the case id, with the case-start context as its
input, and stores the execution ARN on the case. A repeated idempotency key returns the
existing case and starts nothing. A test case on a draft revision records
`case_started` and does not execute; only a calibration run executes a draft, on the
draft's own state machine (see [Calibration](#calibration)). A test case on an approved revision executes like
any other case, including its accumulator writes.
A trigger starts a case the same way, through the same code (see
[Triggers](#triggers)).

### Triggers

A definition's `triggers` list starts cases without a `startCase` call (decision D-22).
There are two kinds, and a definition may hold up to ten triggers of either:

```yaml
triggers:
  - id: vet-claims
    kind: s3
    prefix: workflow-intake/pet-claims/
    inputs:
      claim_packet: {from: object_uri}
      claim_number: {from: attribute, name: claim_number}
      channel: {from: key_segment, index: 1}
```

```yaml
bindings:
  claim-intake:
    kind: sqs
    queueArn: arn:aws:sqs:us-east-1:123456789012:claim-intake
triggers:
  - id: claim-messages
    kind: sqs
    queue: claim-intake
```

With `identifiers: [claim_number]` in the definition, both start a case whose
`claim_number` identifier is indexed for correlation and `searchCases`, exactly as if
`startCase` had been called with those `inputs`.

**`s3` triggers.** An object created under `prefix` in the InputBucket starts a case. The
case starts when the object arrives, before the host processes anything, so it exists
even if processing fails; its own `run_profile` step then processes the document.
`inputs` maps each workflow input to where its value comes from. It is declarative,
because triggers run in a Python function and JSONata runs only in Step Functions:

| `from` | Value |
|---|---|
| `object_uri` | `s3://<InputBucket>/<key>`, the form a `run_profile` step's `document` takes |
| `key` | the object's key |
| `key_segment` | one `/`-separated segment of the key: `index` `0` is `workflow-intake`, `1` the next folder, `-1` the file name |
| `attribute` | the document attribute `name`, from the object's `x-amz-meta-idp-attr-<name>` user metadata (`-` in the metadata name is `_` in `name`) or its attributes sidecar, read by the host's own intake reader (`idp_common.document_attributes.read_object_attributes`) |
| `upload_time` | when the object was uploaded, from its `Last-Modified`, in UTC: a date-time such as `2026-12-08T10:22:31Z`, or the date alone (`2026-12-08`) with `format: date` |

A source the object does not have (a missing attribute, a segment past the end of the
key) leaves its input unset, and the input schema decides whether that is allowed. The
inputs are validated against the input schema as `startCase` validates them; a refused
object starts nothing and is counted as `TriggerRefused`. Validation refuses a mapped
input the input schema does not declare, unless the schema sets `additionalProperties`.

**JSON files.** A trigger with `body` takes a case's inputs from a JSON file, so another
system can send a case by uploading its documents, then one JSON file that names them:

```yaml
triggers:
  - id: claim-files
    kind: s3
    prefix: workflow-intake/claim-files/
    body:
      documents: [claim_packet]
    inputs:
      channel: {from: key_segment, index: 1}
```

Uploading `claim.pdf`, then `claim.json` beside it in
`workflow-intake/claim-files/CLM-2026-0001/` with
`{"claim_number": "CLM-2026-0001", "claim_packet": "claim.pdf"}`, starts a case whose
`claim_packet` is `s3://<InputBucket>/workflow-intake/claim-files/CLM-2026-0001/claim.pdf`
and whose `channel` is `claim-files`.

Only an object whose name ends `.json` starts a case. The documents beside it start
nothing and are not counted as `TriggerUnmatched`. The file holds a JSON object of at
most 64 KiB, read as an SQS message's body is, with exact numbers. Its members are the
case's inputs, and the trigger's `inputs` replace members of the same name, so a sender
cannot set what the upload itself says. `documents` names the inputs that hold file
names: a file name, or a list of them, becomes the `s3://` URI of the file beside the
JSON file, the form a `run_profile` step's `document` takes. A name must be one key
segment, so a JSON file cannot name a document in another folder. A document input that
is absent or `null` is left for the input schema to judge.

A file that is not such an object, holds `NaN` or `Infinity`, or names a document with
a path is refused and counted as `TriggerRefused`, as inputs the schema refuses are. The
JSON file starts the case, so the sender uploads the documents first. The trigger does
not check that they exist: a missing one refuses the `run_profile` step that reads it,
and the case shows the refusal. Validation refuses a `documents` name the input schema
does not declare, and one the trigger's `inputs` also map, which would replace the
document.

**The intake root.** Every prefix lies under `workflow-intake/`, below it rather than
equal to it, ends with `/`, and is written in canonical form (no `//`, `.` or `..`
segments). Two prefixes of one definition may not nest. One root means the workflows
stack needs one static EventBridge rule, `WorkflowIntakeRule`, on the InputBucket's
`Object Created` events with the key prefix `workflow-intake/`, rather than a rule per
approved revision. The root is a name of its own, not `cases/` or anything under
`workflows/`: `workflows/` is where `run_profile` steps submit their copies, and a short
common word such as `cases/` is a folder an existing deployment may already upload
ordinary documents to, which would stop being processed the day workflows are switched
on. The root is reserved only while `EnableWorkflows` is `true`.

**Processing an uploaded document once.** The host's queue sender handles every
InputBucket upload, and a triggered case's `run_profile` step copies its document under
`workflows/<caseId>/<stepId>/`, which the queue sender processes too. So the queue sender
skips every key under `workflow-intake/` (its `WORKFLOW_INTAKE_PREFIX` setting, set only
when workflows are enabled), as it already skips attribute sidecars: no tracking row,
no processing, and a GuardDuty verdict for such a key is ignored rather than retried.
The document is processed once, as the case's submission, under the profile its
`run_profile` step names and carrying the case's identifiers; with malware scanning on,
that copy is scanned and gated like any upload. The trigger needs no host prefix
mapping and no arrival profile. Two consequences follow. An object under
`workflow-intake/` that no live trigger claims is processed by nothing and counted as
`TriggerUnmatched`, so the root is for triggered uploads only. And a definition that
never runs its arrival through a `run_profile` step leaves it unprocessed, which is the
definition's choice. Documents outside the root are untouched: they are processed as
before, and a `wait_document` step correlates them as before.

**`sqs` triggers.** `queue` names a key of `bindings` whose binding is an SQS queue in
the stack's account and Region. Each message's body is the case's `inputs` (a JSON
object, validated against the input schema). Messages arrive through an event source
mapping with partial-batch responses: a message that does not start its case (a body
that is not a JSON object or fails the schema, a fault while starting) is reported as a
batch item failure, so it returns to the queue, and after the queue's `maxReceiveCount`
receives it moves to the queue's dead-letter queue. **The queue must have a redrive
policy**, and activation refuses one without it, because without a dead-letter queue a
refused message would be received until it expires. Its visibility timeout must be at
least the trigger function's 60 seconds, which Lambda itself requires. The queue's owner
tags it `idp:workflow-source` = `true`; the trigger function's role may read only
queues that carry the tag, as the step function's may send only to queues tagged
`idp:workflow-target`. A FIFO queue works, in message group order.

**Idempotency.** A trigger passes `startCase` an idempotency key derived from the
arrival, so a redelivery returns the case the first delivery started:

| Kind | Key |
|---|---|
| `s3` | `trigger:<workflowId>/<triggerId>:` and a SHA-256 of the bucket, the key and the event's `sequencer` (the version id or ETag if it has none). An EventBridge redelivery carries the same `sequencer`; a new upload of the same key does not, and starts a new case |
| `sqs` | `trigger:<workflowId>/<triggerId>:` and a SHA-256 of the queue ARN and the SQS `messageId`, which SQS keeps across redeliveries. Two messages with the same body are two cases |

**Wiring.** Activating a revision with triggers writes a claim item per prefix
(`TRIG#S3#<prefix>`) and per queue (`TRIG#SQS#<queueArn>`) in the definitions table, and
the workflow's META `triggers` record, in the same transaction that makes the revision
live. A claim is written only where no other workflow holds it, so two workflows never
both start a case for one object or one message; activation answers `Conflict` naming the
workflow that holds it. Prefixes of different workflows may nest, and the trigger
function then uses the longest claimed prefix of a key, looking each folder of the key
up in one batch read. Before that transaction, activation checks each queue the revision
newly names (readable, a redrive policy, a long enough visibility timeout) and creates
its event source mapping (batch size 10, `ReportBatchItemFailures`); if the transaction
fails, those mappings are deleted again and the previous revision stays live and wired.
A queue the previous revision already read keeps its mapping. After the transaction,
activation deletes the mappings of queues the previous revision read and the new one does
not. Retiring the live revision removes its claims in the retirement's transaction and
then deletes its mappings. A mapping that cannot be deleted is reported in
`triggerMappingsLeft` and starts nothing: the trigger function finds no claim for its
queue and reports each of its messages as a failure. Event source mappings are created
through the API, not by CloudFormation, so deleting the stack does not delete them.

### Infrastructure

The workflows stack adds:

* `WorkflowStepsFunction` (a Python 3.12 container image, arm64), with its own
  KMS-encrypted log group `/<StackName>/lambda/WorkflowStepsFunction`. Its role reads
  the definitions table, writes the cases and policies tables, uses the stack's key and
  invokes the DMN engine's `live` alias;
* `WorkflowStateMachineRole`, the one execution role of every workflow state machine:
  it may invoke `WorkflowStepsFunction` only, deliver logs and write X-Ray segments;
* `WorkflowStateMachineLogGroup`, `/aws/vendedlogs/states/<StackName>-workflows`,
  KMS-encrypted. State machines log at level `ERROR` with `includeExecutionData: false`,
  because execution data carries case values;
* a policy on the Workflow API function's role allowing `states:CreateStateMachine`,
  `DescribeStateMachine`, `UpdateStateMachine`, `TagResource` and `StartExecution` on
  `arn:<partition>:states:<region>:<account>:stateMachine:<StackName>-wf-*` only, and
  `iam:PassRole` on the execution role only, conditioned on `iam:PassedToService` being
  Step Functions;
* `WorkflowExecutionEndedRule`, the EventBridge rule described above;
* for `run_profile` steps, `WorkflowStepsDocumentsPolicy` on the step function's role:
  `s3:GetObject` and `s3:ListBucket` on the InputBucket and the OutputBucket, from which
  sources are read; `s3:PutObject` on `InputBucket/workflows/*` only; `dynamodb:GetItem`
  on the configuration table; and `states:SendTaskSuccess` and `SendTaskFailure` on this
  stack's workflow state machines, to resolve a refused document's token;
* `DocumentSignalFunction`, with its own KMS-encrypted log group
  `/<StackName>/lambda/DocumentSignalFunction`. Its role reads the tracking table
  (`GetItem`) and `OutputBucket/workflows/*`, reads and writes the cases table, uses the
  stack's key, and may send task success and failure on
  `arn:<partition>:states:<region>:<account>:stateMachine:<StackName>-wf-*` only;
* `DocumentResultRule`, the EventBridge rule on the OutputBucket's Object Created events
  for `*/runs/*/manifest.json` and `*/review/status.json` (every document's, so a
  correlated document is seen), and `DocumentSweepRule`, its 15-minute schedule. For
  wait_document steps the signal function's role reads `OutputBucket/*` (read only; a
  correlated document's results can be at any key). The workflow metrics this function,
  the step function and the Workflow API function emit (see
  [Workflow API](workflows-api.md#metrics)) are written in CloudWatch's embedded metric
  format to each function's own log group, so no role holds a metric grant; each
  function's `STACK_NAME` gives their `StackName` dimension.

* for `action` and `agent` steps, `WorkflowStepsActionsPolicy` on the step function's
  role: `sqs:SendMessage` on `arn:<partition>:sqs:<region>:<account>:*` conditioned on
  the queue tag `idp:workflow-target` = `true`; `kms:GenerateDataKey` and `kms:Decrypt`
  on the account's keys conditioned on `kms:ViaService` being SQS in the Region; and
  `bedrock:InvokeModel` on the inference profile `WorkflowsAgentModelId` names and on
  foundation models only through it, and `bedrock:ApplyGuardrail` on the stack's guardrail when one is configured. The function's timeout is 300 seconds, for an
  agent step's two model calls. Both functions receive `WORKFLOWS_AGENT_MODEL_ID`.


The main stack passes the InputBucket, the OutputBucket, the tracking table, the
configuration table and the Bedrock guardrail to the workflows stack as parameters, and
the host REST API's base URL (the API resolver stack's `HttpApiEndpoint`) as
`HostApiUrl`, which the workflows stack exports as `<StackName>-WorkflowsApiUrl` for
clients of the Cognito route.
* for calibration, a `TestSetBucketName` parameter (the main stack's TestSetBucket),
  from which `WorkflowStepsDocumentsPolicy` lets the step function read (`s3:GetObject`
  and `s3:ListBucket`) a calibration case's source documents; `dynamodb:UpdateItem` on
  `WorkflowsTable` for the step function only on items whose key starts `CALRUN#`
  (`dynamodb:LeadingKeys`), where it records a case's result; and `dynamodb:DeleteItem`
  for the Workflow API function on `CAL#` items as well as `SVC#` ones, for
  `deleteCalibrationCase`. The step function resolves a calibration case's task tokens
  with the `states:SendTaskSuccess` grant it already holds for refused documents;
* the `Tasks` index on `CasesTable`, and a policy on the Workflow API function's role
  allowing `dynamodb:Query` on that index and `states:SendTaskSuccess` on
  `arn:<partition>:states:<region>:<account>:stateMachine:<StackName>-wf-*`, the same
  scope the document listener's grant has. That scope is enough: a task token is
  authorized against the state machine whose execution issued it, and the listener's
  identical grant resumed a live case on a deployed stack.

* for triggers, `WorkflowTriggerFunction` (a Python 3.12 container image, arm64,
  60-second timeout), with its own KMS-encrypted log group
  `/<StackName>/lambda/WorkflowTriggerFunction`, and `WorkflowIntakeRule`, the
  EventBridge rule that sends it the InputBucket's `Object Created` events under
  `workflow-intake/`. Its role reads the definitions table (`GetItem`, `BatchGetItem`,
  `Query`); writes the cases table as `startCase` does (`GetItem`, `PutItem`,
  `UpdateItem`, `Query`); uses the stack's key; may `states:StartExecution` on
  `<StackName>-wf-*` only; reads (`s3:GetObject`) `InputBucket/workflow-intake/*` only;
  may `sqs:ReceiveMessage`, `DeleteMessage` and `GetQueueAttributes` on the account's
  queues in the Region conditioned on the tag `idp:workflow-source` = `true`, with
  `kms:Decrypt` through SQS only; and writes X-Ray segments. `WorkflowTriggersApiPolicy`
  on the Workflow API function's role allows `lambda:CreateEventSourceMapping`
  (`Resource: "*"`, because the action accepts no resource ARN) and
  `DeleteEventSourceMapping` and `UpdateEventSourceMapping` on
  `event-source-mapping:*`, each conditioned on `lambda:FunctionArn` naming the trigger
  function, and `sqs:GetQueueUrl` and `GetQueueAttributes` on queues tagged
  `idp:workflow-source` = `true`; its `dynamodb:DeleteItem` grant on the definitions
  table also admits `TRIG#` items. The main stack sets the queue sender's
  `WORKFLOW_INTAKE_PREFIX` to `workflow-intake/` when workflows are enabled.
* for record lookups, the step function reads `workflow-records/` with the
  `s3:GetObject` grant on the InputBucket that `WorkflowStepsDocumentsPolicy` already
  gives it. The main stack sets the queue sender's `WORKFLOW_RECORDS_PREFIX` to
  `workflow-records/` when workflows are enabled, so the host does not process an
  object under that root as a document and ignores its malware verdict.

State machines and trigger event source mappings are created by the Workflow API (by a
compile and at activation), not by CloudFormation, so deleting the stack does not delete them.

## Assumptions and open items

| Id | Item | Status |
|---|---|---|
| A-26 | A document with `evaluate.language: jsonata` is valid DSL | Verified for documents; a runtime that cannot evaluate jq is not conformant, which is why the format is our own |
| A-29 | KIE cold start with SnapStart and warm latency are acceptable | Unmeasured. Measured in M1 on the deployed engine |
| A-4 | Tracking row fields `ObjectStatus` and `HITLStatus` hold a document's terminal status | Verified from code: the row is `PK = doc#<input key>`, `SK = none`, with `ObjectStatus` (the `Status` value) and `HITLStatus` (`in_review`, `complete` or `rejected` for review queues), written by `idp_common.dynamodb.service`. Not yet observed on a deployed stack |
| — | A run_profile step resolves on a deployed stack | Unverified. The submitter and the signal are tested against moto and the compiled wait in the test interpreter; `nested/workflows/scripts/e2e_document.py` exercises a deployed stack and has not been run |
| — | The engine Lambda has no network access | Not yet. With `DeployInVPC` on it runs in the stack's VPC subnets, so it has the VPC's egress; otherwise it runs outside a VPC with the Lambda default egress. Its role grants only its own logs, X-Ray trace segments and, in the VPC, its network interfaces, and it reads no files and calls no service. A VPC without NAT is planned with the deployment hardening |
| — | `jsonata` expressions are checked for syntax at validation time | Not yet. They are checked for their `{% … %}` delimiters only. Syntax errors surface when Step Functions validates the state machine at compile |
| — | Step Functions evaluates the compiled JSONata as the offline tests assume | Unverified. The compiler's output is checked structurally and its data flow by an interpreter with a JSONata subset written for the tests; `nested/workflows/scripts/e2e_live.py` exercises a deployed stack and has not been run |
| — | The case context fits Step Functions' limits | A variable holds at most 256 KiB, and so does a task's input. The context is passed whole to every step; a context that grows past that fails the execution, which marks the case failed |
| — | A wait_document step resolves on a deployed stack | Unverified. The registrar, the correlator and the sweeper are tested against moto and a stub `SendTaskSuccess`, and the compiled wait in the test interpreter; `nested/workflows/scripts/e2e_wait.py` exercises a deployed stack and has not been run. That the EventBridge rule's `*/runs/*/manifest.json` wildcard matches keys at every depth of the OutputBucket is inferred from the EventBridge documentation |
| — | A human task resumes its execution as the offline tests assume | Unverified. The compiled `.waitForTaskToken` state is checked structurally, and the review item, its result and the document signal against moto and a stub `SendTaskSuccess`; `nested/workflows/scripts/e2e_task.py` answers through `answerTask`, does not run against review items yet, and has not been run. In particular, that a function error from the `.waitForTaskToken` invoke reaches the state's `Catch`, that a retried invoke's new token replaces the first, and that the result object's S3 event reaches `DocumentResultRule`, are inferred from the AWS documentation |
| — | Workflow queues have members | No. Every Reviewer sees every workflow queue's tasks (see [Human tasks](#human-tasks)) |
| — | An action step's send and an agent step's model call work on a deployed stack | Unverified. The sender is tested against moto SQS and the agent step against a stub model and the host client over a stub Converse client; no model was called and nothing was deployed. `nested/workflows/scripts/e2e_rfi.py` exercises a deployed stack and has not been run. In particular, that `aws:ResourceTag/idp:workflow-target` conditions `sqs:SendMessage` and that `bedrock:InferenceProfileArn` admits the profile's foundation-model calls are inferred from the AWS documentation |
| — | Agent steps work outside the US geography | No. The default `WorkflowsAgentModelId` is a `us.` profile and the main stack does not pass the parameter, so a stack in another geography refers its agent steps (the profile does not exist there) until the main stack gains a parameter for it |
| — | Deleting the stack removes the workflow state machines | No. They are created through the API by a compile or by a calibration run of a draft; delete `<StackName>-wf-*` state machines by hand |
| — | Triggers start cases on a deployed stack | Unverified. The trigger function's matching, input mapping, idempotency and partial-batch responses, and activation's wiring and rollback, are tested against moto (DynamoDB, S3, SQS) and a stub for Lambda's event source mapping calls, and one test runs a triggered case through the compiled state machine in the test interpreter. Nothing was deployed. In particular, that `aws:ResourceTag/idp:workflow-source` conditions the actions an SQS event source mapping polls with, that `lambda:FunctionArn` conditions `CreateEventSourceMapping` and `DeleteEventSourceMapping` as written, that Lambda accepts a mapping whose function role is tag-conditioned, and that S3's EventBridge events carry the key unencoded and a `sequencer` that a redelivery repeats, are inferred from the AWS documentation |
| — | Deleting the stack removes trigger event source mappings | No. They are created through the API at activation; delete the trigger function's event source mappings by hand, or retire each live revision first |
| — | A calibration run completes on a deployed stack | Unverified. Runs are tested through the ASL test interpreter with the real step runner, moto tables, a stub Step Functions client and the engine's recorded answers; `nested/workflows/scripts/e2e_calibration.py` exercises a deployed stack and has not been run. That a `.waitForTaskToken` state accepts `SendTaskSuccess` sent from inside the invoke it is waiting on is inferred from the Step Functions documentation; the refused-document path relies on the same |
| — | A Test Studio submission source keeps a calibration document out of every review queue | Inferred from the host's code (`review_queues.routing_step.decide`, `routing.review_mode`), not observed on a deployed stack |
