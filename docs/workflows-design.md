---
title: "Workflows design"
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
creates the `nested/workflows` stack, and nothing about the main stack changes while it is
`false`.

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
holds a warmed engine.

It is registered as `kie` in `idp_common.decision_tables.ENGINES`, beside `builtin`, and
implements the same `Engine` protocol. The client is
`idp_common/decision_tables/kie.py`. It is loaded only when a table names `kie`, so review
routing, which uses `builtin`, imports nothing new. Workflow decision steps call
`KieEngine.evaluate_model`, which evaluates whole models rather than one table.

**Build path.** Neither CI image (`python:3.13-bookworm`) nor the publishing environment
has a JDK, and the publisher must not need one. So the workflows stack builds the engine
jar in its own CodeBuild project during deployment, as the unified pattern builds its
container images. The publisher uploads the source as a content-addressed zip. A custom
resource starts the build only when no jar exists for that content hash, then returns the
jar's S3 key, and the function's `Code` names that key. The function is packaged as a zip
rather than an image because SnapStart does not support container images. Locally, `make
-C nested/workflows dmn-engine` runs Maven and the engine's JUnit suite in a
`maven:3-amazoncorretto-21` container, so a developer needs Docker but no JDK.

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

### Decision steps never pass on a missing value

A `decision` step names the decisions it `required`. Each of them must succeed with a
non-null result, otherwise:

* **Information not found.** When the null traces back, through the engine's trace, to an
  input that was missing or null, the step ends in `info_not_found`. The outcome names
  each missing input and the decision that needed it.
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

### Approval, retirement and naming

`approveRevision` compiles a workflow revision, creates its state machine (or updates
it, when an earlier approval created it and then failed), and then marks the revision
approved. The last write is one DynamoDB transaction, conditional on the revision still
being the draft the caller read (same status and same `updatedAt`) and on the workflow
still pointing its draft at it. Two approvals therefore cannot both win, and a draft
edited after it was compiled cannot be approved under the state machine compiled from
the earlier text. The previously live revision stays approved, because cases pin their
revision for their whole life. A rule set revision is approved the same way, with no
state machine.

Approval refuses a revision that has problems or is not a draft, and a revision that
uses a step this release cannot run (see below). It also refuses a revision whose
`source` is `designer`: decision D-23 requires a passing calibration run newer than such
a revision, and calibration is not available yet, so a designer-sourced revision cannot
be approved in this release. A revision stored with `source: manual` can be approved.

`retireRevision` marks an approved revision `retired`. If it was the live revision, the
workflow or rule set has no live revision afterwards. `startCase` refuses a retired
revision. Cases already running on it continue, and its state machine is left in place
for them.

State machines are named `<StackName>-wf-<workflowId>-r<n>`. Step Functions allows 80
characters, and approval refuses a revision whose name would be longer, with a
`Conflict` naming the length; the remedy is a shorter workflow id.

### Bindings

The definition language has three variables. The compiler rewrites exactly these three
and leaves every other part of an expression as written:

| In a definition | In the state machine | Meaning |
|---|---|---|
| `$context` | `$context`, a Step Functions variable (inside a fork branch, the branch's own variable, `$ctx_<n>`) | The case context |
| `$input` | `$context.inputs` | The workflow input |
| `$output` (in an `export.as` only) | `$states.result.output` | The step's result |

`$states` is not part of the definition language. `validate_definition` refuses a
definition that reads it, and one that reads `$output` anywhere but the export of a step
that has a result (a switch, a fork and a verdict do not). Inside a fork branch the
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
lookup's `args`, an accumulate's `deltas`, a verdict's `amount` and `reasons`). The
function answers `{status, output, reason, missing}`, where `status` is `ok`, `refer`,
`info_not_found` or `not_found`. The task's `Assign` then sets `$context`, and a `Choice`
routes on the status:

| Status | Goes to |
|---|---|
| `ok` | The next step |
| `refer` | The step's `onRefer` or `onError`, else the workflow's `refer` step, else the built-in refer verdict |
| `info_not_found` | The built-in information-not-found verdict |
| `not_found` (a lookup) | The step's `onNotFound`, else the built-in information-not-found verdict |

An export applies only when the status is `ok`. It is always merged as
`$merge([$context, export])`, so an export can add or replace top-level keys but can
never remove one, and the keys the runtime owns (`caseId`, `workflow`, `ruleSet`,
`verdict`) are put back after it. Three keys are written by the runtime rather than by
an export, in both the execution and the case store:

* `decisions.<stepId>` after a decision step, whatever its outcome;
* `accumulators.<name>` after an accumulate step, with the totals after the write;
* `ruleSet` after a policy lookup, binding the case to the policy's rule set. The case
  summary (`getCase`) shows the same `{id, revision}`.

**Recording exports.** Exports are evaluated in Step Functions, so the step function
records them. Before each step it folds the case's events, compares the result with the
context it was given, and appends one `context_exported` event holding every top-level
key whose value differs. The context a step receives is the context after the previous
step's export, so replaying the case store (`getCaseState`) gives the execution's
`$context` at every top-level step. Inside a fork branch the function compares only the
keys that branch writes, because a sibling branch's writes are already in the case store
but not in this branch's context; the join's result is recorded by the next top-level
step.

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
| `decision` | `Task` and a routing `Choice` | Evaluates the step's model (a workflow model, or `ruleset:<name>` from the case's rule set) with the KIE engine, applies the required-output rules, and records `decision_evaluated` |
| `lookup` (`policy`) | `Task` and a routing `Choice` | Reads the policy; resolves its rule set (the pinned revision, or the rule set's live revision) and the terms, with the policy's declarations replacing the terms the rule set lists in `declarationsOverride`; records `lookup_result` and binds the case to the rule set |
| `lookup` (`accumulator`) | `Task` and a routing `Choice` | Reads the running totals of every accumulator the case's rule set declares, for the policy year containing `on` |
| `accumulate` | `Task` and a routing `Choice` | Applies the deltas, and records `accumulator_applied` |
| `switch` | `Choice` with a JSONata `Condition` per case | None. The switch's export, if any, is applied on whichever path is taken. No default refers with the reason |
| `fork` | `Parallel` | None. See the merge rule below |
| `verdict` | `Task`, then `Succeed` | Records `verdict` and closes the case with its verdict summary |
| `human_task` | `.waitForTaskToken` Lambda `Task`, a timeout task and a routing `Choice` | Creates the case's task and returns; the execution waits until `answerTask` resumes it. See [Human tasks](#human-tasks) |

A policy lookup's output is the policy record itself, with `ruleSet` resolved to
`{id, revision}` and a `terms` object (`{name: value}`) added, so a definition reads
`$context.policy.policyNumber` and `$context.policy.terms.<name>` after exporting it as
`policy`. An accumulator lookup takes `{policyNumber, on}` and returns
`{periodStart, accumulators: {<name>: {plan, used, remaining}}}`; the conventional
export is `{'accumulators': $output.accumulators}`, which keeps the runtime's write
after an accumulate step in the same place.

**Forks.** Each branch runs with its own copy of the context and ends by returning the
keys it writes. After the `Parallel` state, the context is the context before the fork
merged with each branch's writes in branch order, and with every branch's
`decisions.<stepId>`. A key written by two branches is a validation error, so the order
never decides a value. For the join to know what a branch writes, an export inside a
fork must have the literal shape `$merge([$context, {'key': …, …}])`; an accumulate
step counts as writing `accumulators`, and a policy lookup as writing `ruleSet`. A
branch cannot end the case itself: a refer or an information-not-found inside a branch
raises an error that the `Parallel` state's `Catch` sends to the built-in verdict.

**The built-in verdicts.** `Refer` and `InfoNotFound` are verdict tasks with the verdict
`refer` or `info_not_found`, the reason, and the missing items when there are any.

### Accumulators and amounts

A rule set declares its running totals in `accumulators`, a map from an accumulator name
(a lowercase word, such as `deductible` or `dental_illness`) to `{term: <term name>}`.
Validation refuses an accumulator whose term is missing or is not a `money` term. The
policy service stores only the amount **used**, per accumulator, per policy year. The
plan amount is the term's value, or the policy's declaration of that term when the term
is in `declarationsOverride`. **Remaining is derived** (plan minus used) every time it is
read, and is never stored.

An `accumulate` step's `deltas` are amounts of used, keyed by accumulator name. They are
computed by a DMN decision, not in JSONata, and the step accepts decimal text and integer
amounts. It refers when a value is a binary float with a fraction or is not a decimal,
and when a non-zero delta names an accumulator the rule set does not declare. A zero
delta is valid: it is recorded in the `accumulator_applied` event and not written, so it
changes no version, and a zero delta for an undeclared name is ignored. Before writing,
the step re-reads the totals and refers if any total it would change differs from the
value the case read in its accumulator lookup, because deltas computed from stale totals
would be wrong. The write is conditional on each total's version; on a conflict the step
re-reads and tries once more, then refers. A retried invoke applies nothing twice, since
the policy service records each case's delta in the total.

**Amounts are never computed in JSONata.** JSONata numbers in Step Functions are binary
floating point, so arithmetic on money belongs in DMN decisions, whose FEEL numbers are
decimals, and JSONata only moves values. Every amount the step function returns is
decimal text (`"486"`, `"150.00"`), including every number a DMN decision returns, so a
definition never needs arithmetic on one. A verdict amount that is a binary float with a
fraction is refused rather than rounded.

### Steps that do not run yet

`run_profile`, `wait_document`, `collect_set`, `action` and `agent` steps, a `lookup` of
`cases`, a decision with `forEach`, and a `human_task` inside a fork branch validate, so a
definition can be written ahead of them, but this release does not run them. The
compiler turns each into a `Pass` state that refers with the reason, and approval refuses
a revision that uses one. There is no override: no API flag approves such a revision. A
human task inside a fork waits because two branches would both write `answers`, and the
join does not merge that key per step as it does `decisions`.

### Human tasks

A `human_task` step puts a judgment call in front of a person as a **task** of the case,
and the case waits until the task is answered or its time runs out.

**Task types.** A definition declares its kinds of task in a top-level `taskTypes` map,
and a `human_task` step names one as `taskType`; validation refuses a step whose task
type does not exist. A task type is:

| Field | Meaning |
|---|---|
| `title` | What the task asks for, shown when the step has no `title` of its own |
| `queue` | The queue its tasks wait in, in the review queues' id pattern (lowercase letters, digits, `_`, `.`, `-`). Empty means the workflow's own queue, `wf-<workflowId>`. A step's `queue` replaces it |
| `questionnaire` | The questions, in the host review queues' questionnaire format (`{"questions": [...]}`, snake_case, as [Review queues](review-queues.md#questionnaires) describes). It is checked by the host's own validator, so the question types, keys generated from labels, **Show when** rules and the 64 KB bound are the review queues' own. A task type needs at least one question |
| `content` | The content part types its tasks show, in order: `reason`, `facts`, `line_items`, `policy_clause`, `prior_cases`, `accumulators`, `draft`, `document` |
| `sla_seconds` | When a task is due, in seconds after it is created. It is a due date (`dueAt`, and `overdue` once it has passed), not an expiry: a task expires when its step's `timeoutSeconds` passes. A due date later than the step's timeout is a validation problem |

A task's questionnaire has the id `<workflowId>.<taskTypeId>` and the workflow revision
as its version, because the questions are part of the revision and change only with it.

**Content parts.** The step's `context` expression builds what the task shows. Its value
is either a list of parts, each an object with a `type` (written `{type, data}`, or with
the part's fields beside its `type`, as the insurance claims extension writes them), or an object
keyed by part type. The task stores each part as `{type, data}`, keeps only the types its
task type declares (the `task_created` event lists the ones left out), and refuses content
over 200 KB. The content is computed once, when the task is created, so a task shows what
the case knew at that moment.

**The answer flow.**

1. The step's state is a `lambda:invoke.waitForTaskToken` task with `TimeoutSeconds` set
   to the step's `timeoutSeconds`. The step function writes the task and the task token
   to the case table, records `task_created`, sets the case to `waiting`
   (`waitingOn: human_task`) and returns. A retried invoke of the same state finds the
   live task and gives it the newer token, and creates nothing.
2. `listTasks`, `getTask`, `claimTask` and `releaseTask` work the task (see
   [Workflow API](workflows-api.md#human-tasks)).
3. `answerTask` checks the answers against the task's questionnaire with the host's
   `check_answers` (required questions, types, choice keys, ranges, lengths, and `null`
   for a hidden question), builds the result with the host's `build_result` and checks its
   size with `result_json`, marks the task `answered` with one conditional write, sets the
   case back to `running`, and calls `SendTaskSuccess` with
   `{"status": "ok", "output": {"answers", "answeredBy", "answeredAt",
   "questionnaireVersion", "drafts"}}`. It then records `task_answered`.
4. The state's `Assign` writes the answers to `answers.<stepId>`, which is where replay of
   `task_answered` puts them, and applies the step's export, in which `$output` is the
   object above. A routing `Choice` continues to the next step.

If Step Functions answers `TaskTimedOut`, `TaskDoesNotExist` or `InvalidToken`, the
execution is no longer waiting: the task is marked `expired` with no result, a
`task_expired` event is recorded, and the caller gets `Conflict`. Any other failure of
`SendTaskSuccess` puts the task back as it was (open or claimed) and the case back to
`waiting`, so the person can submit again. If recording `task_answered` fails after
`SendTaskSuccess` succeeded, the answer is still on the task's result, and the next step's
export recording records `answers` as `context_exported`, so replay still matches the
execution.

**Expiry.** Step Functions' own timeout drives the case: `States.Timeout` goes to a task
that marks the task `expired`, records `task_expired`, sets the case back to `running`,
and goes to the step's `onTimeout` (or refers, with "no answer … within its time"). Any
other failure of the state goes through the error task, which also expires the task. A
failed, timed-out or aborted execution expires every live task of its case. A task read
after its `expiresAt` (by `listTasks` or `getTask`) is written `expired` then, so a task
whose time has passed never reads as workable. There is no sweeper.

**Who works a task.** The task operations are for signed-in people only: no service role
admits them. Admins, Authors and Reviewers list and read tasks; Admins and Reviewers claim,
release and answer them. A person claims a task before answering it, except an Admin, who
may answer an open task directly; an Admin takes over a task someone else holds by
claiming it, and then answers it. Only the holder or an Admin releases a claimed task.
Answering needs a signed-in person with an email address, the host's `PERSON_REQUIRED`
rule. Task ids are opaque, and a task a caller may not see answers `ResourceNotFound`
exactly as an unknown id does.

⚠️ **A Reviewer sees the tasks of every workflow queue.** Workflow queues have no
membership of their own in this release, so the queue is a label for filtering, not a
boundary. The host's review queues give Reviewers every queue as well, so this matches the
host for Reviewers; what it does not have is the host's per-queue Annotator membership,
and Annotators are not admitted to task operations at all.

**Storage: the case table, not the host's review table.** SPEC H-3 proposes a task as a
new kind of item in the host's review table, keyed `CASE#<caseId>#TASK#<stepId>`, beside
the documents' queue items. Tasks are instead kept in the workflows stack's `CasesTable`,
reusing the review queues' questionnaire and result code rather than their store. The
host's queue item is a document's review cycle: its key is the document key, and the
listing (`QueueIndex`, `OwnerIndex`), the claim counters, the five-minute sweeper (which
withdraws an item whose tracking row is missing, and replays phase-1 and finalize events
to the workflow tracker), the status object, the finalize run and Review Studio all read
an item as a document. A document-less item there would be withdrawn by the sweeper or
mis-rendered by Review Studio unless each of those paths learned to skip it, and a missed
one would touch the document flow. The workflows stack also does not hold the review
table's name or any grant on it. In the case table a task sits in its case's partition,
is listed through the `Tasks` index, and shares the case's lifetime and encryption. The
result shape is the host's (`results.build_result`), whose typed `content` parts were
designed for items that show no document (issue #1980), so a later move of tasks into the
host's queues changes where they are stored and not what a result looks like.

**Items.** In `CasesTable`:

* `CASE#<caseId>` / `TASK#<stepId>`: the task: `taskId`, `caseId`, `stepId`, `taskType`,
  `title`, `queue`, `content`, `questionnaire` (the whole version), `status` (`open`,
  `claimed`, `answered` or `expired`), `claimedBy`, `createdAt`, `dueAt`, `expiresAt`,
  and once answered `result` and `output`. Every change is conditional on the task's
  `version` and status. `taskIndexPk` (`TASKS#<status>`) and `taskIndexSk`
  (`<createdAt>#<caseId>#<stepId>`) key the `Tasks` index;
* `CASE#<caseId>` / `TASKTOKEN#<stepId>`: the task token, with the sequence number of the
  `task_created` event it belongs to. It carries no index keys and no operation returns
  it.

A step that runs again replaces its task once the earlier one is answered or expired.
The task id encodes the case, the step and the `task_created` sequence number, so an id
issued for the earlier task no longer resolves.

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
`case_started` and does not execute. A test case on an approved revision executes like
any other case, including its accumulator writes.

### Infrastructure

The workflows stack adds:

* `WorkflowStepsFunction` (Python 3.12, on the base layer's x86_64), with its own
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
* `WorkflowExecutionEndedRule`, the EventBridge rule described above.
* the `Tasks` index on `CasesTable`, and a policy on the Workflow API function's role
  allowing `dynamodb:Query` on that index and `states:SendTaskSuccess`. ⚠️ The second has
  `Resource: "*"`: the Service Authorization Reference lists no resource type for
  `SendTaskSuccess`, so a statement naming the workflow state machines would never match
  and every answer would be denied. A task token is the capability, and the function
  sends only tokens it reads from this stack's case table, where this stack's step
  function wrote them.

State machines are created by the Workflow API at approval, not by CloudFormation, so
deleting the stack does not delete them.

## Assumptions and open items

| Id | Item | Status |
|---|---|---|
| A-26 | A document with `evaluate.language: jsonata` is valid DSL | Verified for documents; a runtime that cannot evaluate jq is not conformant, which is why the format is our own |
| A-29 | KIE cold start with SnapStart and warm latency are acceptable | Unmeasured. Measured in M1 on the deployed engine |
| — | The engine Lambda has no network access | Not yet. It runs outside a VPC, so it has the Lambda default egress. Its role grants only its own logs, and it reads no files and calls no service. A VPC without NAT is planned with the deployment hardening |
| — | `jsonata` expressions are checked for syntax at validation time | Not yet. They are checked for their `{% … %}` delimiters only. Syntax errors surface when Step Functions validates the state machine at approval |
| — | Step Functions evaluates the compiled JSONata as the offline tests assume | Unverified. The compiler's output is checked structurally and its data flow by an interpreter with a JSONata subset written for the tests; `nested/workflows/scripts/e2e_live.py` exercises a deployed stack and has not been run |
| — | The case context fits Step Functions' limits | A variable holds at most 256 KiB, and so does a task's input. The context is passed whole to every step; a context that grows past that fails the execution, which marks the case failed |
| — | A human task resumes its execution as the offline tests assume | Unverified. The compiled `.waitForTaskToken` state is checked structurally, and the task operations against moto and a stub `SendTaskSuccess`; `nested/workflows/scripts/e2e_task.py` exercises a deployed stack and has not been run. In particular, that a function error from the `.waitForTaskToken` invoke reaches the state's `Catch`, and that a retried invoke's new token replaces the first, are inferred from the Step Functions documentation |
| — | Workflow queues have members | No. Every Reviewer sees every workflow queue's tasks (see [Human tasks](#human-tasks)) |
| — | Deleting the stack removes the workflow state machines | No. They are created through the API at approval; delete `<StackName>-wf-*` state machines by hand |
