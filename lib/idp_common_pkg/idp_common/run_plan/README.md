Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Run plans (`idp_common.run_plan`)

A run plan says where a pipeline run starts and which steps it skips. Every run the
product starts carries one. A run with no plan starts at the first step, as every
run did before run plans existed, and that stays supported: the document queue's
URL is a stack output, so code outside the product can send to it.

| Module | Holds |
|---|---|
| `steps.py` | The declared list of steps a run can start at or skip, the aliases, and `resolve_start`. The display steps (`DISPLAY_STEPS`), `display_order` and `step_label`: one label for every step |
| `models.py` | `RunPlan`, `RunKind`, and `encode` / `decode` for the `RunPlan` message attribute |
| `asl.py` | `entry_for` and `to_execution_input`: the plan as the `runPlan` block of the execution input |
| `mode.py` | `resolve_processing_mode`: Pipeline mode or Blueprint mode for a pinned configuration |
| `restart.py` | `decide_restart`: where the run that follows a completed review, a send-back or saved edits starts, derived from the document. `layout_of`, `SEND_BACK_START` and the causes a section is extracted again for |
| `planned.py` | `planned_steps` and `planned_run`: every step of a run before it starts, each with a state. `describe_start`: what a start step clears, keeps and leaves out |
| `clearing.py` | `clear_for_start`, `clear_policy_rule_validation`, `clear_after_review`: remove what a run will produce again. `recount`: the document's alert and missing-field counts from its sections |
| `eligibility.py` | `check`: whether a document can run again from a step, with a refusal code when it cannot; `resolve_resume` |
| `sender.py` | `send_run`: the one sender of the document queue, and the `EventType` values a message carries |
| `reprocess.py` | `ReprocessService`: runs documents again, for Reprocess, send-back and restarting a failed run |
| `resolver_requests.py` | `reprocess_in_requests`: asks the reprocess resolver for many documents in requests of bounded size and joins the answers. Shared by the SDK and the MCP `reprocess` tool; pure |

Importing the package loads nothing; import the module you need. `steps.py` uses
the standard library only, and `models.py`, `asl.py`, `restart.py` and `planned.py`
add pydantic. None of the five imports `idp_common.review_queues`, so the queue
processor reads a plan, and a resolver lists the steps of a run, without loading the
review code. `clearing.py`, `eligibility.py`, `sender.py` and
`reprocess.py` are for the code that queues a run: they read the document model,
`clearing.py` deletes from S3, and `reprocess.py` reads the configuration.

## How a plan travels

```
sender                         builds a RunPlan, clears what the run will produce again,
   │                           and queues the document
   ▼  SQS message attribute "RunPlan" (compact JSON, at most 4,096 bytes)
queue processor                decodes it, resolves the processing mode, and writes
   │                           runPlan into the execution input
   ▼  $$.Execution.Input.runPlan
state machine                  CheckRunPlan jumps to runPlan.startAt; the skip choices
                               read the four skip flags
```

- The plan is a pure function of the message. It holds no timestamp and no random
  value, so a message that is sent again carries the same bytes.
- A message with no `RunPlan` attribute, or with one that does not decode, starts
  an unplanned run: the execution input has no `runPlan` key and the run starts at
  the first step.

## Steps

`steps.RUN_STEPS` is the one declaration of the steps a run can start at or skip.
The SDK's step values, the CLI's choices, the MCP tool's schema and the web UI's
step picker derive from it.

| id | Label | Required | Pipeline mode | Blueprint mode |
|---|---|---|---|---|
| `beginning` (alias `ocr`) | Beginning | yes | yes | yes |
| `classification` | Classification | yes | yes | alias of `beginning` |
| `extraction` | Extraction | yes | yes | alias of `beginning` |
| `assessment` | Assessment | no | yes | no |
| `policy_rule_validation` | Policy Rule Validation | no | yes | yes |
| `summarization` | Summarization | no | yes | yes |
| `evaluation` | Evaluation | no | yes | yes |

A run also does steps it can neither start at nor skip. `steps.DISPLAY_STEPS`
declares them, each with the run step it comes right before:

| id | Label | Comes before | Listed for |
|---|---|---|---|
| `apply_review_changes` | Apply Review Changes | `policy_rule_validation` | The run after a completed review only |
| `review_routing` | Review Routing | `summarization` | Every run |

- `display_order(mode, review_completed=False)` is the ids of the steps a run in a
  mode does, the display steps in their place. No start or skip choice offers a
  display step.
- `step_label(step_id)` is the one label of a run step or a display step. Every
  surface that names a step reads it, through the generated catalogues
  (`scripts/generate_run_step_catalog.py`) where the surface is not Python.

- A **required** step can be skipped only when its output exists, which is what
  starting after it means. An **optional** step can always be skipped: a plan's
  `skip` list holds optional step ids only.
- In Blueprint mode one call does OCR, classification and extraction, so `classification`
  and `extraction` mean `beginning` there. `assessment` does not exist in Blueprint mode.
- `resolve_start(start, mode)` applies the aliases and raises `UnknownStep` or
  `StepNotInMode`.
- `resume` means "the first step that has no output". It is resolved against a
  document before a plan is sent, so a sent plan never carries it.
- `apply_review_changes` and `rejected` are internal starts, used only by runs that
  follow a review. They are never offered to a user.
- Each step names, per mode, the state machine states that do its work
  (`RunStep.states`). A run that entered none of them skipped the step.

## The plan

```python
from idp_common.run_plan.models import RunKind, RunPlan, encode, decode

plan = RunPlan(kind=RunKind.REPROCESS, start="summarization", skip=["evaluation"])
attribute = encode(plan)     # '{"cycle_id":"","kind":"reprocess",...,"v":1}'
decode(attribute) == plan
```

| Field | Meaning |
|---|---|
| `v` | Format version, `1` |
| `kind` | Why the run was queued (`RunKind`) |
| `start` | A step id or alias, or an internal start |
| `skip` | Optional steps the run skips: sorted, unique |
| `sections` | The sections to extract again, when the run starts at `extraction` or `assessment` and not every section needs it. Empty means every section |
| `reviewed` | The document's last review was completed and this run does not extract or assess again |
| `cycle_id` | The review cycle the run follows; review kinds only |
| `overrides` | Settings a routing rule's `run_from` action changed for this run, by dotted key; `routing_rerun` only. At most `MAX_OVERRIDES` (20), with keys of the dotted form and values that are numbers, booleans or text of at most `MAX_OVERRIDE_TEXT_BYTES` (256). The allowlist is checked where they are written (`config.run_overrides`). Left out of the encoded plan while empty, so a plan without them encodes as before |

The model refuses combinations that cannot be meant:

| Kind | Start |
|---|---|
| `new_upload`, `legacy_review` | `beginning` |
| `review_completed` | `apply_review_changes`, or `extraction` when sections are extracted again first |
| `review_rejected` | `rejected` |
| `review_skipped` | `policy_rule_validation` |
| `routing_rerun` | `classification`, `extraction`, `assessment` or `policy_rule_validation` (`ROUTING_RERUN_STARTS`) |
| `reprocess`, `saved_edits`, `sent_back`, `restart_failed` | Any step or alias |

`reviewed` can be true only for a start that does not extract or assess again
(`apply_review_changes`, `policy_rule_validation`, `summarization`, `evaluation`),
so a `review_completed` plan that starts at `extraction` carries `reviewed` false.

`encode` sorts the keys and raises `RunPlanError` when the result is larger than
`MAX_RUN_PLAN_BYTES`. `decode` raises `RunPlanError` for anything that is not a
plan this code reads, including an unknown key or version.

## The execution input

`to_execution_input(plan, mode=..., policy_rule_validation_enabled=...)` returns
the `runPlan` block. Every key is always present:

```json
{ "v": 1, "kind": "reprocess", "startStep": "summarization", "startAt": "policy_rule_validation",
  "skipAssessment": false, "skipPolicyRuleValidation": true, "skipSummarization": false, "skipEvaluation": false,
  "policyRuleValidationEnabled": true, "sections": [], "reviewed": false, "mode": "pipeline", "cycleId": "" }
```

- `startStep` is the logical step after aliases. `startAt` is the entry id the
  state machine jumps to.
- `sections` is filled only for the entry `pipeline.extraction_sections`.

| Start | Entry id (`startAt`) | Forced skips |
|---|---|---|
| `beginning`, `ocr` | `beginning` | |
| `classification` | `pipeline.classification` (Pipeline); `beginning` (BDA) | |
| `extraction` | `pipeline.extraction`, or `pipeline.extraction_sections` with `sections` (Pipeline); `beginning` (BDA) | |
| `assessment` | `pipeline.assessment` (Pipeline) | |
| `policy_rule_validation` | `policy_rule_validation` | |
| `summarization` | `policy_rule_validation` | policy rule validation |
| `evaluation` | `policy_rule_validation` | policy rule validation, summarization |
| `apply_review_changes` | `apply_review_changes` | |
| `rejected` | `rejected` | |

Summarization and evaluation enter at policy rule validation with that stage
skipped, so the routing step still runs. A reprocess from a late step withdraws an
open review, and without routing the document would never be reviewed again.

A `review_completed` plan that starts at `extraction` enters like any extraction
start. After the Pipeline assembly the state machine's `CheckReviewToApply` reads
`runPlan.kind` and sends that run through `SelectAssembledDocument` to
`ApplyReviewChangesStep`, so the review is applied to the new results before policy
rule validation. Every other run goes from the assembly to policy rule validation.

A start that does not exist in the mode the run takes enters at `beginning`, and
`entry_for(...).fell_back` is true. The mode is resolved when the run starts,
after the plan was built, and it can differ: a BDA profile with no BDA project
linked runs in Pipeline mode.

**Who reads the block.** The state machine's `CheckRunPlan` and skip Choices read
`startAt` and the `skip…` flags. The routing and apply-review handlers and the
assessment handler receive the whole execution input. The pipeline-hooks dispatcher
receives it too, and passes three of its values on to every hook Lambda as
top-level event fields: `runKind` (`kind`, or `unplanned` with no plan), `startStep`
(or `beginning`) and `reviewed` (or `false`). See the
[hooks README](../hooks/README.md#when-a-hook-fires-and-which-run-it-is-in). The web
UI's Processing Flow viewer reads `mode`, `startStep` and the `skip…` flags to show
the steps a run left out as Skipped.

## Where a run starts

A person chooses the start of a reprocess. Every other start is derived, in one
place per kind:

| Run | The start comes from |
|---|---|
| New upload, legacy review | Fixed by the kind (`models._FIXED_START`) |
| Rejected review, removed or skipped review | Fixed by the kind |
| Reprocess, restart of a failed run | The caller's `start`, checked by `eligibility.check`; `resume` is resolved against the document by `eligibility.resolve_resume` |
| Completed review | `restart.decide_restart(kind=REVIEW_COMPLETED)`, called by `ReviewQueueService.complete`, stored on the review item and read back by `FinalizeSender.plan_for` |
| Send-back | `restart.SEND_BACK_START`, forced in `ReprocessService.reprocess` |
| Process Changes (saved edits) | `restart.decide_restart(kind=SAVED_EDITS)`, called by the process changes resolver's `_run_plan_for` |

`decide_restart(document, *, kind, mode, baseline_layout=None, class_reset=False)`
returns a `RestartDecision`: `start`, the `sections` to extract again and the
`causes` by section id.

| Kind | The document | Start |
|---|---|---|
| `sent_back` | Any | `classification`; `beginning` in Blueprint mode |
| `review_completed` | None, or Blueprint mode | `apply_review_changes` |
| `review_completed` | A processed section was added, has other pages or has no result | `extraction`, for those sections |
| `review_completed` | Otherwise | `apply_review_changes` |
| `saved_edits` | A page's class was reset (`class_reset`) | `classification` |
| `saved_edits` | A processed section has no result | `extraction`, for those sections |
| `saved_edits` | Otherwise | `policy_rule_validation` |

- A **processed** section is one that is not excluded.
- `baseline_layout` is what `layout_of(document)` returned when the document was
  placed for review: section id to a 16-character digest of the section's page ids,
  the same in whatever order the pages come. A section is `added` when its id is not
  in the baseline and has `pages_changed` when its digest differs. With no baseline,
  or an empty one, only a missing result (`no_result`) sends a section to extraction.
- `layout_of` includes excluded sections and returns an empty layout for a document
  with more than `MAX_LAYOUT_SECTIONS` sections. That cap bounds what is stored on
  the review item; the comparison itself reads every processed section.
- After saved edits, sections are named only when some section keeps its result.
  When none has one, the start is a plain `extraction`.
- Any other kind raises `ValueError`, and so does `saved_edits` with no document.

The callers add what the decision cannot know. `ReviewQueueService` resolves the
mode from the review item and starts at `apply_review_changes` when it is not known
(see the [review queues README](../review_queues/README.md#completing-a-review)).
The process changes resolver checks the start against the edited document and
starts at `beginning` when the document is not ready for it. `ReprocessService`
sends a document back to `beginning` when it lacks what classification reads.

## Planned steps

`planned.py` says what a run will do before it starts. The dialog that finishes a
review, the Process Changes confirmation and the CLI's reprocess description all
read it, so they agree with each other and with the run.

```python
from idp_common.config.feature_flags import step_enabled
from idp_common.run_plan.models import RunKind
from idp_common.run_plan.planned import planned_run

run = planned_run(
    "extraction", "pipeline",
    kind=RunKind.REVIEW_COMPLETED,
    enabled=step_enabled(config),
    sections=["2", "4"], causes={"2": "pages_changed", "4": "added"},
)
run.start_step                              # "extraction"
[(s.id, s.state) for s in run.steps]        # every step of the mode, in display order
run.model_dump(by_alias=True)               # the API shape: startStep, steps, sections
```

`planned_steps(start, mode, *, kind, skip=(), enabled={}, has_sections=False)`
returns one `PlannedStep` (`id`, `label`, `state`) for every step of
`display_order(mode, review_completed=kind == REVIEW_COMPLETED)`:

| The step | State |
|---|---|
| Comes before where the run enters | `skipped` (and `before_start`: its output is kept and read) |
| Named in `skip`, or skipped by the entry of the start | `skipped` |
| `enabled` holds `False` for its id | `not_enabled`: the run reaches the step, and the configuration has it switched off |
| Otherwise | `run` |

- The list is read off `asl.entry_for(start, mode, has_sections)`, the entry the
  state machine takes, not off the logical start. A `summarization` or `evaluation`
  start enters at policy rule validation with that stage skipped, so Review Routing
  is listed as `run` for it. A test compares the list with each entry's forced skips.
- `enabled` is the answer of `feature_flags.step_enabled(config)`: the rule each
  optional step itself reads (`assessment`, `policy_rule_validation`,
  `review_routing`, `summarization`, `evaluation`). A step it does not name is
  enabled.
- A rejected review's run does no step, so every step is `skipped`.
- A start of `apply_review_changes` for a run that does not follow a completed
  review raises `RunPlanError`.

`planned_run(start, mode, *, kind, skip=(), enabled={}, sections=(), causes={})`
returns a `PlannedRun`: `mode`, `start_step` (after aliases), `steps`, and
`sections`, each a `PlannedSection` with `section_id` and `cause`. Sections are
listed only for the entry that extracts named sections; any other run extracts
every section or none. A section with no cause given is listed as `no_result`. The
models serialise with camelCase aliases, which is the shape `getReviewCompletionPlan`
and `getProcessChangesPlan` return.

`describe_start(start, mode, *, skip=())` returns a `StartDescription` of output
names: `cleared` (the start step and every later step the run does), `kept` (the
steps before the start) and `left_out` (a later step named in `skip`). It is
`planned_steps` for a `reprocess`, limited to the steps a run can start at. The
first step's output is named `OCR` in Pipeline mode and `Bedrock Data Automation
results` in Blueprint mode. `idp-cli reprocess` prints it for both modes before it asks
for confirmation.

## Clearing

A planned run must not find the output of an earlier run and skip a step on it. So
the code that queues a run first clears the output of the start step and of every
later step. The skip checks in the Lambdas stay, for a run with no plan.

`clear_for_start(document, start, *, sections=(), s3=None, output_bucket=None,
keep_objects=False, before_delete=None)` clears the document object and deletes the
matching objects from S3. `before_delete` is called with each section result's URI
just before the result is deleted; `ReprocessService` and the `processChanges`
resolver pass one that copies the result's pre-history field edits into the
document history (`document_history.carry_section_edits`):

| Start | Cleared |
|---|---|
| `beginning` | Pages and sections, on the document only. The caller purges the output prefix |
| `classification` | Page classes with their confidence, reasons, candidates and boundaries; the sections, and their results in S3 |
| `extraction` | Per target section: the extraction result and its object in S3, the attributes, the alerts, the alert total, the missing fields |
| `assessment` | Per target section: the alerts, the alert total, the missing fields |
| `policy_rule_validation` | The result, and the document's own objects under `<input key>/rule_validation/` (below) |
| `summarization` | The summary |
| `evaluation` | The evaluation |

- Each row also clears every row below it.
- `sections` names the target sections of an `extraction` or `assessment` start.
  Empty means every section. The document's alert and missing-field counts are
  recomputed from the sections that keep theirs.
- It returns the names of the tracking-row attributes that hold what was cleared
  (`ROW_SECTIONS`, `ROW_POLICY_RULE_VALIDATION`, `ROW_SUMMARY`, `ROW_EVALUATION`).
  `update_document` sets attributes and never removes one, so the caller removes
  these from the row; a row that kept them would make `resume` choose a later step
  than the document needs.
- A failed delete is logged and not raised. A missing object is not an error.
- The policy rule validation files are deleted with
  `document_versions.delete_current_output_objects` and the document's
  `input_bucket`, so the objects of a document stored beneath
  `<input key>/rule_validation/` are kept, and no run manifest is deleted. With no
  `input_bucket` on the document nothing is deleted and a warning is logged; the
  stage reads only the section outputs of its own run, so a file left behind is not
  consolidated. The caller's role needs `s3:ListBucket` on the input bucket.
- With `keep_objects=True` nothing is deleted in S3: the section results and the
  policy rule validation files stay, and the fields are cleared exactly as without
  it. The finalize sender uses it for a completed review that starts at extraction,
  because the stages write over their own outputs and the role that sends that
  message may delete only under the document's `review/` folder.
- `recount(document)` sets the document's alert and missing-field counts from its
  sections. Each section counts the larger of its stored list and its true total
  (`confidence_alert_total`, `missing_required_total`), which the tracking-row
  reader restores for a section whose stored list was capped. The apply-review
  step calls it too.

`clear_policy_rule_validation(document, *, s3=None, output_bucket=None)` clears
only that stage: the field, and the files. Process Changes calls it.

`clear_after_review(document)` clears fields only: the policy rule validation
result, the summary and the evaluation. The run that follows a review starts after
extraction and writes over its own files.

`requeue_for_later_start(document, start, *, sections, document_service, s3,
input_bucket, output_bucket, version, revision, source, mapping_prefix,
before_delete=None)` is the whole write of a later start on a tracked document:
`clear_for_start`, status `QUEUED` with no start, completion or execution, the
profile and revision the run is pinned to, no review results of the last
processing, the row written and what was cleared removed from it. The earlier
outputs and the document's metering stay. `ReprocessService` and
`RoutingRerunSender` both call it.

## Eligibility

`check(request, context)` answers whether one document can be queued, and never
writes. `ReprocessRequest` holds the document key, the start, the skip list, the
profile and revision to run under, and the kind. `EligibilityContext` holds the
readers: `load_document`, `mode_for(profile, revision)`, `published_revision` and
`has_preprocessing_hook`.

The answer is an `Eligibility`: `ok`, a refusal `code` and `message`, the `start`
after aliases and `resume`, the `sections` to extract again, the `mode`, and the
document as loaded. Check a whole selection before queueing any of it.

| Code | Refused when |
|---|---|
| `MALWARE_GATE` | The status is one the malware gate refuses (`MALWARE_REFUSED_STATUSES`), the scan is still running, the document was aborted while held at the gate (`aborted_before_malware_verdict`: `ABORTED` with the `malware_aborted_before_verdict` marker, whatever verdict arrived later, or with a `malware_scan_version_id` and no `malware_scan_time`), or the status cannot be read |
| `RUN_IN_PROGRESS` | The kind is `reprocess`, `sent_back`, `restart_failed` or `saved_edits`, and the status is in `IN_PROGRESS_STATUSES` |
| `NOT_FAILED` | The start is `resume` and the status is not `FAILED` |
| `UNKNOWN_STEP` | The start or a skip value is not in the step list, or the start is an internal one |
| `STEP_NOT_IN_MODE` | The step does not exist in the document's mode and has no alias there |
| `OUTPUT_MISSING` | The start needs the output of an earlier required step that the document lacks |
| `OTHER_PROFILE_BEGINNING_ONLY` | Another profile is asked for, the start is not `beginning`, and that profile's configuration cannot be read |
| `REVISION_HAS_PREPROCESSING_HOOK` | Another revision or another profile is asked for, the start is not `beginning`, and that configuration has an enabled preprocessing hook |
| `REVISION_CHANGES_MODE` | As above, and that configuration processes in the other mode |

- The checks run in the table's order, and the first that refuses is the answer.
- `MALWARE_GATE` applies to every kind and fails closed: a run does not go back
  through the ingest gate, so a status that cannot be read refuses.
- What a start needs: `classification` needs every page's text and image;
  `extraction` and `assessment` need a class on every page (Pipeline mode) and at
  least one section; `assessment` and every later step need the extraction result
  of every section that is not excluded.
- The profile and revision rules apply to the `reprocess` and `routing_rerun`
  kinds (`KINDS_THAT_CHOOSE_A_CONFIGURATION`). The other kinds keep the revision
  the document is pinned to. No revision named means the profile's published
  revision, and the rules read the configuration at that revision.

`resolve_resume(document, config, mode)` returns the first step that has no
output, and the sections to extract again:

1. `beginning`: there are no pages, or a page lacks its text or image.
2. `classification`: a page has no class, or there are no sections (Pipeline
   mode; `beginning` in Blueprint mode).
3. `extraction`, with the sections that have no result (Pipeline mode;
   `beginning` in Blueprint mode). When no section has a result, every section.
4. `assessment`: a section records a processing issue of the assessment stage
   (Pipeline mode).
5. `policy_rule_validation`: it is enabled for the configuration and the document
   has no result.
6. `summarization`: the document has no summary.
7. `evaluation`.

`reviewed_for(document, start)` is the plan's `reviewed` flag for a run a person
starts: the last review was completed and the run starts at policy rule validation
or later.

## Sending

`send_run` is the only code that puts a message on the document queue:

```python
from idp_common.run_plan.models import RunKind, RunPlan
from idp_common.run_plan.sender import EVENT_DOCUMENT_REPROCESSED, send_run

message_id = send_run(
    sqs_client, queue_url,
    document=document,
    plan=RunPlan(kind=RunKind.REPROCESS, start="summarization"),
    event_type=EVENT_DOCUMENT_REPROCESSED,
    working_bucket=working_bucket,   # optional
    prefix="reprocess",
)
```

- The message attributes are `EventType`, `ObjectKey` (the document's input key)
  and `RunPlan`. `extra_attributes` adds String attributes, such as a
  de-duplication token; it cannot replace one of the three.
- With a `working_bucket` the document is stored there and the body is a small
  reference to it (`Document.serialize_document`). Without one the body is the
  document's JSON. Give a working bucket whenever the document has pages and
  sections: a large document does not fit in a message.
- `event_type` is one of `EVENT_TYPES`: `DocumentQueued`, `DocumentReprocessed`,
  `ReviewFinalize`, `ReviewSkipResubmit`, `DocumentRunRequested`.
- The plan is encoded and the arguments are checked before anything is stored or
  sent. `send_run` raises `RunPlanError` for a plan over the size limit and for a
  plan whose start is still `resume`, and `ValueError` for an unknown event type
  or a reserved extra attribute.
- It does not clear anything. The caller clears first (see Clearing).
- `build_run_message(...)` takes the same arguments without the client and the
  queue, and returns the body and the attributes `send_run` sends. With a working
  bucket it stores the document, as `send_run` does.

**Who sends what:**

| Sender | Kind | Start | Event type | Clears |
|---|---|---|---|---|
| `queue_sender` (an upload, or one the malware gate admitted) | `new_upload` | `beginning` | `DocumentQueued` | The stale `pages/` output of a previous upload of the key |
| `ReprocessService` (Reprocess, send-back, restart of a failed run) | `reprocess`, `sent_back`, `restart_failed` | The chosen step; for a send-back `classification` (`SEND_BACK_START`), or `beginning` | `DocumentReprocessed` | See Reprocess |
| Process Changes (`process_changes_resolver`) | `saved_edits` | What `decide_restart` answers: `classification` when a page's class was reset; `extraction` for the sections with no result; otherwise `policy_rule_validation`. `beginning` when the document is not ready for that step | `DocumentRunRequested` | The results of the sections it changed and the policy rule validation result; from a `policy_rule_validation` start also the summary and the evaluation |
| Legacy review completion (`complete_section_review`) and the legacy bulk skip resubmit (`DocumentResubmitter`) | `legacy_review` | `beginning` | `DocumentRunRequested`, `ReviewSkipResubmit` | Nothing: each step's own check skips what exists |
| `FinalizeSender`, a completed review | `review_completed` | `apply_review_changes`, or `extraction` for the review item's `restart_sections` | `ReviewFinalize` | The policy rule validation result, the summary and the evaluation, on the queued document; for an extraction start also the fields of the sections it extracts again. Fields only (`keep_objects`) |
| `FinalizeSender`, a rejected review | `review_rejected` | `rejected` | `ReviewFinalize` | Nothing |
| `FinalizeSender`, a removed or skipped review | `review_skipped` | `policy_rule_validation` | `ReviewFinalize` | As a completed review |
| `RoutingRerunSender`, from the workflow tracker after a routing rule's `run_from` outcome | `routing_rerun` | The outcome's `start_at` | `DocumentRunRequested`, with a `ResubmitIdempotencyToken` from the run that asked | As a later-start reprocess (`requeue_for_later_start`) |

## Reprocess

`ReprocessService` runs documents again. The reprocess resolver builds one per
request; a send-back and a restart of a failed run go through the same service
with a `ReprocessOrigin`.

```python
from idp_common.run_plan.reprocess import ReprocessOrigin, ReprocessService

service = ReprocessService(
    document_service=document_service, sqs_client=sqs, queue_url=queue_url,
    s3=s3, input_bucket=input_bucket, output_bucket=output_bucket,
    working_bucket=working_bucket,
    config_manager_factory=lambda: manager,       # or one that returns None
    review_service_factory=lambda: review_queues,  # or None
    metrics=publish,                               # publish(name, dimensions)
)
outcomes = service.reprocess(["a.pdf", "b.pdf"], start="extraction", skip=["evaluation"])
```

`reprocess(object_keys, *, start="beginning", skip=(), version=None,
revision=None, allowed_versions=None, origin=None, revision_guard=None)` returns one
`ReprocessOutcome` per document. For a send-back (`origin.kind` is `sent_back`) the
`start` argument is not read: the run starts at `SEND_BACK_START`, and a document
that `eligibility.check` refuses there with `OUTPUT_MISSING` is checked again, and
queued, from `beginning`.

| `status` | Meaning | `reason` |
|---|---|---|
| `QUEUED` | The document was queued. `start_step` is the step the run starts at | |
| `REFUSED` | The document cannot run again as asked. Nothing was changed | An eligibility code, or `PROFILE_NOT_FOUND` when a reprocess from the beginning would keep the document on a profile that no longer exists, or names a profile that does not exist |
| `FAILED` | Storing or sending failed, or the document's file is not in the input bucket | The error's class name |

A refused or failed document does not stop the others. The service works in this
order:

1. **Scope.** With `allowed_versions`, the named profile and the profile of every
   document must be in scope, or the call raises `PermissionError`. A document
   whose profile cannot be read is out of scope.
2. **Check.** `eligibility.check` for every document.
3. **Configuration.** For every accepted document, the profile and revision the
   run is pinned to (below). A prefix mapping set to refuse a conflicting profile
   raises `ValueError`, and a mapped profile outside the caller's scope raises
   `PermissionError`. A reprocess from the beginning that names no profile keeps
   each document's own profile; when that profile no longer exists, only that
   document is refused (`PROFILE_NOT_FOUND`) and the others continue. One that
   names a profile with no stored configuration refuses every document it
   would assign that profile, with the same code, before anything is written. With
   `revision_guard` and a named `revision`, the guard is then called once with
   `(profile, revision)` for each profile the named revision would run on (a
   document's own, the named one, or the active profile for a document with none),
   and raises `PermissionError` to refuse the request. A revision a prefix or
   attribute mapping assigned is the mapping's and is not passed. The resolver passes
   a guard for a caller who is not an Admin
   (`ConfigurationManager.revision_run_refusal`). Steps 1 to 3
   finish for the whole request before anything is queued, so a call that raises
   has changed nothing.
4. **Queue**, per document: build the plan; check that the file is in the input
   bucket; read the tracking row's review record (`read_review_record`) when the
   row is recreated or the run supersedes a finished review; withdraw a live
   review; clear and write the tracking row; `send_run`.
   A send-back withdraws the review with a `sent_back` history entry (who sent it
   back, the start step and the note) and only for the review cycle the reviewer
   acted on: when that review has been replaced, the document is refused with
   `CYCLE_CHANGED` and nothing is changed. Any other failure to withdraw is logged
   and the run goes ahead, because the run's own routing replaces a leftover item.
   A withdrawal removes the review status from the tracking row. For a start at a
   later step the row and the run are written from the document read before the
   withdrawal, so the service drops that document's copy of the status: a run that
   is not held again ends without one.

| Start | Tracking row | Output in S3 | Message body |
|---|---|---|---|
| `beginning` | Recreated: no pages, no sections, status `QUEUED`. It keeps `submission_source` and `test_set_id`, so a Test Studio document stays one, its review history (`HITLReviewHistory`), and the caller-supplied attributes of the original intake (`Document.attributes`, #1851) with the warning that intake dropped some. When no row is left, the attributes are read from the input object by the intake rules (`document_attributes.read_object_attributes`) | Everything under `<key>/` is deleted, except `<key>/runs/` | The document's JSON |
| A later step | Kept and updated: status `QUEUED`, no start time, completion time or execution ARN. A routing rule's run still waiting to be queued is given up first (`release_hand_off`). The attributes `clear_for_start` names are removed | What `clear_for_start` deletes | A reference to the document in the working bucket, when the service has one |

**The configuration a run is pinned to:**

| Run | Profile | Revision |
|---|---|---|
| Reprocess from the beginning | In this order: the named profile, as the prefix mapping for the key allows it; the document's own profile, for every caller; for a document with no recorded profile, the profile a prefix or attribute mapping assigns; otherwise none, and the queue processor pins the active profile | The named revision, when the profile is the named one or the document's own; the mapping's revision with a mapped profile |
| Reprocess from a later step | The document's own, and prefix mappings are not consulted. Another profile can be named when eligibility allows it (same processing mode, no preprocessing hook); it is assigned as a start from the beginning that names it would be, and a mapping that assigns a different profile refuses the document (`OTHER_PROFILE_BEGINNING_ONLY`) | The named revision, else the profile's published revision, else the pinned one |
| Send-back, restart of a failed run | The document's own | The pinned one. `version` and `revision` are ignored |

The plan the service sends has the `kind` of the origin (`reprocess`,
`sent_back`, `restart_failed`), the resolved start, the skip list, and the
sections to extract again when `resume` chose them. `reviewed` is true for a
reprocess or a restart that starts at policy rule validation or later on a
document whose review was completed. A send-back never sets it: it asks for the
review again.

**A run that supersedes a finished review is recorded.** Reprocessing a document
whose review has finished is allowed, from every route, and when the run does not
leave the review standing (`reviewed` is false) the service adds an entry to the
document's review history, the tracking row's `HITLReviewHistory`. A finished
review is a legacy review completed or skipped, or a queue review that ended
complete or rejected (`review_queues.statuses.is_review_finished`). The entry is in
the shape of the legacy review's own entries, which the web UI's Review Activity
lists, with a `historyId`:

| Key | Holds |
|---|---|
| `action` | `superseded_by_reprocess` (`SUPERSEDED_BY_REPROCESS`) |
| `timestamp` | When the run was queued, ISO 8601 UTC |
| `user` | Who asked (`ReprocessOrigin.actor`); left out when not known |
| `requestedVia` | How the request arrived (`ReprocessOrigin.requested_via`): `api` (the REST API the web UI calls), `mcp` or `direct_invoke` (the SDK and the CLI) |
| `runKind` | The origin's kind (`ReprocessOrigin.kind`). In practice `reprocess`, `restart_failed` or `saved_edits`: a send-back acts on a review that is still live, which is not a finished one |
| `startStep` | The step the run starts at |
| `supersededStatus` | The review's `HITLStatus` |
| `supersededReviewBy`, `supersededCycleId`, `supersededQueue` | Who finished it and, for a queue review, its cycle and queue, when the row has them |

The reprocess resolver fills `actor` and `requested_via` for every request: the
verified identity on the REST route, the principal the MCP server acts for, or the
`requestedBy` argument of another direct invoke (the SDK sends the ARN of its AWS
principal). A run from the beginning recreates the tracking row with a whole-item
write, so the service passes the row's history, with the new entry at its end, to
`create_document(..., review_history=...)`: the history survives a reprocess from
the beginning whether or not it supersedes anything. A later start appends the
entry (`append_review_history`) before the row is written for the run. The record
is part of the run: when the review record cannot be read or the entry cannot be
written, the document is `FAILED` and nothing is queued, and the read comes before
the purge and the withdrawal so that such a failure changes nothing.

**The run is recorded in the document history.** After the run is queued, the
service records a `reprocessed` entry in the
[document history](../document_history/README.md), keyed on the run's message id
(`details`: `start`, `skip`, `kind`, and `version` and `sections` when set), and,
for a review the run superseded, a `superseded_by_reprocess` entry keyed on the
review-history entry's `historyId` and stamped with its time
(`superseded_history_entry`). Both are best-effort and never fail the run.

`superseded_review_entry(record, document, *, actor, requested_via, run_kind,
start)` builds the entry, and is the one builder of its shape. The service calls
it with its origin's fields. The `processChanges` resolver
(`nested/api-resolvers/src/lambda/process_changes_resolver`) calls it too, with
`run_kind` `saved_edits` and `requested_via` `api`, when an Admin saves edits to a
document whose review has finished. It records the entry whichever step the run
starts at, because the saved edits themselves change the reviewed result. It reads
the review record before it writes anything, and appends the entry before the run is
queued, so a failed append queues nothing.

`options(object_keys, *, version=None, revision=None, allowed_versions=None)`
reads only. For each document it returns `objectKey`, `mode`, `defaultStep`
(`beginning`) and `steps`: every step of the mode with `id`, `available`,
`skippable` and `reason`, the eligibility code that refuses the step.

Metrics the service publishes through `metrics`: `StaleOutputPurgeFailed` (the
output of a run from the beginning could not be deleted; the run is still
queued), and `PrefixMappingApplied` (with `Prefix`), `PrefixMappingConflict`
(with `Winner`), `PrefixMappingRejected`, `PrefixMappingUnresolvable`,
`PrefixMappingLookupFailed`, `AttributeMappingApplied`,
`AttributeMappingLookupFailed`, `AttributeIndexSettingsLookupFailed` and
`AttributeLookupSyncFailed`, with the meanings they have at upload. The last
is reported by `DocumentDynamoDBService.create_document` through its
`on_lookup_sync_failure` callback.

## The run a routing rule asks for

`routing_rerun.py` is the run plan half of a routing rule's `run_from` action
(see [Routing](../review_queues/README.md#routing-both-processing-modes)). The
Review Routing step answers `rerun`, the state machine ends the run with the
document `QUEUED` and the step's `rerun` block in the execution output, and the
workflow tracker queues the run that follows once it has written the old run's
tracking row.

- `rerun_check(document, manager)` returns `check(start_at, profile, overrides)`:
  the eligibility message, or `""` when the document can run again there. It runs
  `eligibility.check` with the kind `routing_rerun` against the document as it
  is, and refuses a start that resolves to the beginning in the document's mode.
  With no profile, or the document's own, the run keeps the revision the
  document is pinned to, which is the one checked. Overrides are checked with
  `config.run_overrides.override_problem`. The routing step asks it before it
  ends the run.
- The `rerun` block of the output (`RerunRequest`, built by `request_for`) holds
  only what queueing the next run needs: `start_at`, `profile` (`""` keeps the
  document's), `overrides` (left out while empty), `run_kind` (`routing_rerun`),
  `token` (`rerun_token(execution_arn)`) and `record`, the tracking-row attribute
  where the routing record is. It holds no value the routing rule read. The
  overrides are model ids and numbers, which are not personal data; the routing
  handler's log line lists their keys. A block with any other key is refused, and
  `rerun_of(output)` reads it as none. `describe()` names the start, the profile
  and the override keys for a message.
- The routing record (`RoutedBy`, with the values the routing rule read) goes onto
  the document's tracking row instead: `store_record(document_service, key, token,
  routed_by)` writes `RoutingRerun = {token, routed_by}` with one targeted update,
  and `read_record(document_service, key, token)` reads it back, consistently, as
  `{}` when there is none or it belongs to another request. The row is read with
  the document's own access rules, as `ReviewRoutedBy` is.
- `already_handed_off(document_service, key, execution_arn)` is true when the
  tracking row holds no routing record of this execution's request, or names
  another execution: a redelivered event whose request was handled, which the
  tracker answers by writing nothing. It is keyed on the token because the row
  keeps naming the old execution until the run that follows starts.
- `RoutingRerunSender.send(key, request, *, execution_arn, run_id, at_ms)` reads
  the row and the routing record consistently, checks again, the overrides
  included, clears and writes the row through `requeue_for_later_start`, and
  sends a `routing_rerun` plan that carries the overrides, with
  `rerun_token(execution_arn)` as the `ResubmitIdempotencyToken`, so the queue
  processor names the execution after the run that asked and a repeated send
  starts nothing new. With a profile, the row is written under it at its
  published revision (`config_source` `routing-rule`). Without one, the row keeps
  its profile, revision and source. The row's `ConfigOverrides` gets the
  overrides, or is removed when there are none. The row write sets only the
  attributes the sender owns (the status, the profile pins, the overrides, the
  pages and sections it cleared), and only while the row is not `ABORTED` and
  names no other execution
  (`update_document(only=..., unless_status=..., same_execution=...)`). It
  records `rerun_by_routing` in the document history, keyed on the token, with
  the start, the profiles (the new one only when it changes), the overrides (keys
  and values) and the routing record, then removes `RoutingRerun` from the row. A
  failed send keeps the record for the repeat. The document keeps its metering,
  which the queue processor carries into the run's baseline.
- The sender raises `RerunRefused` when the check fails (`OVERRIDES_REFUSED` for
  overrides, `PLAN_REFUSED` for a plan that cannot be encoded, else the
  eligibility code), `RerunAborted` when the row reads `ABORTED` or its write is
  refused for that, and `RerunSuperseded` when another run started on the row
  meanwhile. For the first two the routing record goes into the history entry
  `rerun_by_routing_not_run` first, with the overrides.
  After a refusal it also stays on the row: the workflow tracker fails the
  document and then calls `drop_record`, so an event delivered again after that
  write failed is still acted on.
- `release_hand_off(document_service, history_store, key)` gives up a request
  still waiting on the row, before a run a person asked for replaces it:
  `ReprocessService` calls it before a later start, and Process Changes before it
  queues its run (a start at the beginning recreates the row). The document was
  aborted after its run ended, and the event of that run can still arrive. With
  the record gone, `already_handed_off` is true for it. An aborted document's
  record goes into `rerun_by_routing_not_run` first. `requeue_for_later_start`
  does not remove the record, because the sender uses it too and keeps the record
  until it has sent.
- `abandon(document_service, history_store, key, execution_arn, *, reason,
  message, ...)` moves a request's routing record into `rerun_by_routing_not_run`,
  with `reason` (`aborted`, `unreadable`, a refusal's code, or the lower-case
  status of a run that did not succeed), and removes it from the row unless
  `keep_record` is set. `drop_record` removes only the record of the token it names. The workflow
  tracker calls `abandon` for an abort that refused its own completion write, a
  request it cannot read, and a run that did not succeed, which is where an
  execution that ended after its routing step stored a record is cleaned up.
- The queue processor puts the plan's overrides on the document it starts
  (`Document.config_overrides`), and `{}` on a document whose plan carries none,
  so an earlier run's overrides on the row reach no later run. The step Lambdas
  pass them to `get_config` (see
  [Run overrides](../config/README.md#run-overrides--run_overridespy)).
  `requeue_for_later_start(..., overrides=...)` writes them for a routing rerun and
  `{}` for a reprocess.
- An `override` outcome of a table at a hook point merges its settings over the
  document's `config_overrides` in the same run (see
  [Tables at hook points](../review_queues/README.md#tables-at-hook-points)). They
  last for that run: the run a later `run_from` asks for starts with the plan's
  overrides alone, set as above. When the run's overrides set
  `summarization.enabled` to `false`, the Review Routing step answers
  `skip_summarization: true`, and `CheckSummarizationSkipped` skips the step as it
  does for a plan's `skipSummarization`.

## The processing mode

`resolve_processing_mode(manager, version, revision)` returns a `ProcessingMode`:
`mode` (`pipeline` or `bda`), the BDA project ARN, the configuration at the pinned
revision, and `fell_back` (the profile asks for Blueprint mode and no project is
linked, so the run takes Pipeline mode). It never raises: a configuration that
cannot be read gives Pipeline mode with no configuration, and a WARNING.

A fallback is deliberate — a document sent to BDA with no project would fail —
and it is recorded on the document as well as logged. `record_mode_issue(issues,
mode, version)` returns the document's issue list with one document-level warning,
code `ISSUE_BDA_PROJECT_NOT_LINKED` (`routing_bda_project_not_linked`, built by
`bda_fallback_issue(version)`), when `mode.fell_back` is true, and without it
otherwise, so a resubmitted document never carries a stale or duplicated copy. The
queue processor calls it before it serializes the document into the workflow
input, so the pipeline steps carry the issue and the first whole-document write
that includes sections stores it on the tracking row. A run that fails before
classification produces no sections and so never stores it; the queue processor's
WARNING, which names the document and the profile, is the record then.

The fallback only works when the configuration has Pipeline-mode classification
prompts, which a profile stored in Blueprint mode does not (its defaults carry no
classification block). `blueprint_fallback_error(config, version)` returns a
`BlueprintProjectNotLinkedError` naming the profile, the `blueprint_service` and the
remedy when `use_aws_blueprints` is true and the classification service would find no
prompt for its page-reading call, and `None` otherwise. The OCR step raises it before
OCR runs and the classification step before the model is called, so such a document
fails with its cause rather than with the classification step's missing-prompt error.
`tests/unit/run_plan/test_blueprint_fallback.py` holds the predicate equal to the
classification service's own answer.

## Exceptions

`RunPlanError` is a `ValueError`. `UnknownStep` and `StepNotInMode` derive from it.
`reprocess.InputObjectMissing` is a `ValueError`: the document's file is not in
the input bucket, or cannot be read.
