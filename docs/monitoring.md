---
title: "Monitoring and Logging"
description: "Monitoring and logging capabilities"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Monitoring and Logging

The GenAIIDP solution provides comprehensive monitoring through Amazon CloudWatch to give you visibility into the document processing pipeline.

## CloudWatch Dashboard

The solution automatically creates an integrated dashboard that displays:

### Latency Metrics

- **End-to-End Processing Time**: Total time from document upload to completion
- **Step Function Execution Duration**: Time spent in workflow orchestration
- **Lambda Function Latency**: Processing time per function (OCR, Classification, Extraction)
- **Queue Wait Time**: Time documents spend in processing queues
- **Model Inference Time**: Bedrock model response latencies

![Latency Metrics Dashboard](../images/Dashboard1.png)

### Throughput Metrics

- **Documents Processed per Hour**: Overall system throughput
- **Pages Processed per Minute**: OCR processing rate
- **Classification Requests per Second**: Page classification throughput
- **Extraction Completions per Hour**: Field extraction processing rate
- **Queue Message Rate**: SQS message processing velocity

![Throughput Metrics Dashboard](../images/Dashboard2.png)

### Malware Scanning (ingest gate)

Present on every deployment, and flat unless `MalwareScanning` is enabled — the
metrics are only emitted by the ingest gate. All are in the stack's own namespace
(`<StackName>`). No count is quoted here: the number is what went stale last
time, and `scripts/tests/test_malware_scanning_template.py` derives the set from
the gate's own `_put_metric` call sites and fails if any of them is missing from
the dashboard widget.

| Metric | Meaning |
|---|---|
| `MalwareScanHeld` | A document was parked at the gate awaiting a verdict |
| `MalwareScanVerdictApplied` | A verdict was acted on, whichever way it went |
| `MalwareScanClean` | Admitted after a clean GuardDuty scan |
| `MalwareScanThreatsFound` | A detection; the document was quarantined and never processed |
| `MalwareScanUnscannableBlocked` | Refused because no verdict was obtainable |
| `MalwareScanUnscannableAllowed` | Admitted *without* a verdict, under the configured policy — worth watching, because these documents were not scanned |
| `MalwareScanVerdictSuperseded` | The key was re-uploaded mid-scan, so the verdict described bytes no longer in the bucket and was discarded. Self-healing: the newer upload's own verdict decides |
| `MalwareScanVerdictBeforeIngest` | A verdict outran the upload event — for a new key, or for a new upload of an existing key — so the gate raised and Lambda's asynchronous retry re-delivers it (two retries, about one and two minutes later, then `QueueSenderDLQ`). A few are normal; a sustained rate means verdicts are beating EventBridge |
| `MalwareScanVerdictDuplicate` | GuardDuty re-delivered a verdict already applied. Expected — delivery is at-least-once — and harmless |
| `MalwareScanJobFinalizeFailed` | A refused `/Jobs` API document could not be marked terminal in its job, so that batch may hang |

The first two exist for the one failure the rest are blind to. Every other metric
is published when something is *decided*, so if GuardDuty never answers at all —
plan deleted, `GATE_ONLY` pointed at a plan that does not cover this bucket,
GuardDuty disabled in the Region — ingest halts while all of them read zero.
Comparing held against applied turns that into a value rather than an absence,
which is what `<stack>-malware-no-verdicts` alarms on.

See [malware-scanning.md](./malware-scanning.md) for what each outcome means and
what to do about it.

### Error Tracking

- **Workflow Failures**: Step Function execution failures with error categorization
- **Lambda Timeouts**: Function timeout events and duration analysis
- **Model Throttling**: Bedrock throttling events and retry patterns
- **Dead Letter Queue Messages**: Failed messages requiring manual intervention
- **Validation Errors**: Data validation failures and format issues

![Error Tracking Dashboard](../images/Dashboard3.png)

### Document Queue Backlog and Dead-Letter Queue Depth

Two widgets cover the SQS layer between upload and execution, which is where a
document can be lost or stuck without any Step Functions metric noticing:

- **Document Queue Backlog** — messages waiting, messages in flight, and the
  **age of the oldest message** on the right axis, with a horizontal annotation
  at `QueueStalledAgeThresholdSeconds`.
- **Dead-Letter Queue Depth** — the document, queue-sender, and workflow-tracker
  DLQs on one graph. Every line has its own alarm, and any non-zero value means a
  document that needs a human.

**Reading the backlog widget:** depth on its own is not a problem. The queue
processor gates on the workflow-concurrency counter and *refuses* a message by
letting its 30-second visibility timeout lapse, so a bulk upload legitimately
parks thousands of messages. Rising depth with a **flat** age line is a queue
draining under load. A **climbing** age line while the SQS throughput widget
shows nothing being deleted is a stall — see
[`DocumentQueueStalledAlarm`](#documentqueuestalledalarm--why-it-is-not-a-queue-depth-alarm).

### Workflow Concurrency Counter

The stack limits in-flight workflows with a DynamoDB counter: the queue processor
increments it before `StartExecution`, and the workflow tracker decrements it on
the execution's terminal event. If a decrement is ever lost, the counter drifts
**upward** and nothing puts it back — so once it reaches
`MaxConcurrentWorkflows`, documents stop starting **permanently**.

That failure is quiet. Every other signal looks *idle* rather than broken: no
errors, no failed executions, latency graphs simply stop. The usual first symptom
is a person noticing that nothing has processed for hours.

The counter can also drift the other way. Admission is gated on
`active_count < MaxConcurrentWorkflows`, so a counter driven **below zero** raises
the effective ceiling by exactly that much and nothing errors: documents process,
queues drain, every graph looks healthy, and the stack simply spends more on
Bedrock and Textract than it was configured to. Two guards in the tracker prevent
it: the decrement is refused when the counter is already at zero, and it carries a
`dec#<executionArn>` marker written in the same DynamoDB transaction, so a
redelivered terminal event cannot release a second slot. The markers expire via
the `ConcurrencyTable` TTL attribute (`ExpiresAfter`, seven days) rather than
accumulating one item per document forever.

Unlike the upward leak, a negative counter is **not** permanent even without
intervention: every admitted document increments it, and once it climbs to the
ceiling the floored decrements absorb the excess, so it converges back on its own.
The over-admission is therefore bounded to roughly one generation of documents
rather than lasting forever — which is why the guards and the repair below matter
for cost and for predictable capacity rather than for recoverability.

These metrics in the stack's own namespace (`<StackName>`) make all of this
visible, all on the **Workflow Concurrency Counter** widget:

- **`ConcurrencyCounterActive`** — the counter value, published on every document
  completion. Continuous, so there is a history to inspect after the fact. Its
  **Minimum** is plotted as well as its Average, because a single dip below zero
  is what matters and an average hides it.
- **`ConcurrencyCounterDrift`** — claimed slots minus executions actually
  running. Sampled only when an increment is *refused*, i.e. when drift is
  actually blocking work.
- **`ConcurrencyCounterUnderflow`** — a decrement that was refused because the
  counter was not above zero. Nothing else reports this: the counter and the
  document both end up correct, so without this metric a release of a slot that
  was never held is invisible. ⚠️ **Two functions publish it, so a search of one
  log group is not an answer.** The **workflow tracker** publishes it from the
  terminal-event decrement and logs `Concurrency counter was already 0`; the
  **queue processor** publishes it from a compensating hand-back — after a
  duplicate message, or a `StartExecution` that failed — and logs `Counter
  decrement refused`. Both are floored on the same condition, so both can trip
  it, and the alarm below does not distinguish them.
- **`ConcurrencyDecrementSuppressed`** — a terminal event whose slot had already
  been released, recognised by its `dec#<executionArn>` marker and skipped. This
  is the guard working, not a fault, so it has **no alarm**: EventBridge
  redelivery is expected (the rule allows three retries, and a tracker invocation
  that fails after the decrement lands is redelivered by design), and alarming on
  correct behaviour would be noise. It is worth watching as a series, because it
  is the only signal that terminal events are being redelivered at all — a rising
  count alongside `WorkflowTrackerDLQAlarm` or tracker errors says the tracker is
  failing *after* it releases the slot.
- **`ConcurrencyCounterUpdateFailed`** — a compensating hand-back that could not
  be written at all, because the `UpdateItem` **raised**. Distinct from
  `ConcurrencyCounterUnderflow`, which is the write DynamoDB *refused*: this one
  is the write that errored. The queue processor logs the exception and carries
  on by design — the execution exists, or the message is being retried. It does
  log, at ERROR with a traceback: grep the QueueProcessor log group for
  `Failed to decrement counter`. What issue #1358 lacked was not the log line but
  a **datapoint**, so nothing an operator was watching moved while the counter
  climbed. Each datapoint here is one leaked slot.

These alarms publish to `AlertsTopic`:

- **`ConcurrencyCounterDriftAlarm`** — sustained drift (> 0 for 15 minutes). This
  fires on the *symptom*, once slots are already being held wrongly.
- **`WorkflowTrackerDLQAlarm`** — any message in the Workflow Tracker
  dead-letter queue. This fires on the *cause*: the tracker owns the decrement,
  so an event it could not process is a slot that was never released, and it
  alarms on the first message rather than waiting for drift to accumulate.
- **`ConcurrencyCounterUnderflowAlarm`** — any refused decrement, from either
  publisher. The floor already prevented the damage, so this is a *correctness*
  signal: something released a slot it did not hold, and the reason is worth
  finding. Check **both** log groups for the two fragments above — a duplicate
  terminal event and a duplicate SQS message produce the same metric. One cause is
  benign and worth ruling out first: a downward reconciliation
  landing between a queue-processor increment and its hand-back makes that
  hand-back a double release, because the correction is computed from the
  executions actually running and so excludes the slot about to be handed back.
  Look for a `RECONCILED` line in the QueueProcessor logs immediately before. It
  needs the stack to be at its ceiling (reconciliation runs only on a refused
  increment), so it is rare, and nothing is wrong afterwards. ⚠️ **A missing
  counter item is the opposite of benign and reaches the same alarm.**
  `active_count > 0` is also false when the `workflow_counter` item or its
  `active_count` attribute does not exist, so the refusal looks identical. That
  state should be unreachable: `InitializeConcurrencyTableCustomResourceG2` writes
  the item at `0` on stack create, and a compensating hand-back always follows a
  *successful* increment, whose own `active_count < MaxConcurrentWorkflows`
  condition would already have refused against a missing attribute. So if you
  see it, the item was deleted or the initialiser never ran — check that the item
  exists before reading anything else here, because a stack in that state admits
  nothing at all.
- **`ConcurrencyDecrementFailedAlarm`** — any hand-back the counter write
  raised on. Fires on the first occurrence, because one lost hand-back is one
  leaked slot and the defect it exists for failed on *every* attempt rather than
  intermittently. Read the exception in the QueueProcessor logs: a
  `ValidationException` means the request is malformed and every hand-back is
  failing; a throttle or 5xx means retry pressure on the concurrency table.
- **`ConcurrencyCounterNegativeAlarm`** — the counter observed below zero. This
  should be unreachable now that the decrement is floored; if it fires, the
  counter is being written by something that bypasses the floor.

The queue processor also **self-heals**, in two different places for the two
different directions:

- **Downward correction** (the counter is too high) runs on a *refused* increment,
  reconciling against `ListExecutions` and writing conditionally on the value it
  sampled. It requires the same discrepancy in two samples at least five minutes
  apart, because lowering the counter wrongly over-admits work.
- **Upward repair** (the counter is negative) runs on the next *successful*
  increment — which is where it has to be, because a negative counter always
  satisfies `active_count < MaxConcurrentWorkflows` and so is never refused. The
  increment asks DynamoDB for the updated value, and a post-increment value of
  zero or below means it was negative before. The counter is then raised to the
  executions actually running plus the slot that increment just claimed (that
  execution does not exist yet, so `ListExecutions` cannot see it), conditionally
  on the value observed, and never to a value below zero. So a negative counter is
  corrected within one admitted document rather than needing the queue to be at
  its ceiling first.

**The one case none of this covers**, stated so a green dashboard is not
over-read: the same reconciliation race one unit higher. If the counter is at 2
rather than 1 when the hand-back lands, the write succeeds and leaves the counter
one *below* the truth, which over-admits by one slot. Nothing reports that —
`ConcurrencyCounterNegativeAlarm` needs a value below zero,
`ConcurrencyCounterDrift` is claimed-minus-running and alarms upward only, and
reconciliation itself never raises the counter except from a negative. Unlike the
tracker's decrement, a compensating hand-back carries no `dec#<executionArn>`
marker, so a repeat release cannot be recognised as a repeat; it is only *refused*
when the counter happens to be at zero already. The residual is bounded at one
slot per occurrence and self-corrects on the next completion that does decrement.

The repair publishes the pre-repair **negative** value — not the value the counter
reads after the increment — before it writes, so `ConcurrencyCounterNegativeAlarm`
still fires on a counter that healed itself. Without that a self-healed underflow
would leave no trace at all.

**Reading the widget:** the counter tracking a busy queue is normal. The counter
sitting at or near `MaxConcurrentWorkflows` while the SQS widget shows messages
in flight and the Step Functions widget shows nothing starting is the upward
leak. The counter minimum below the zero annotation, or any
`ConcurrencyCounterUnderflow` bar, is the downward one. A
`ConcurrencyDecrementSuppressed` bar on its own is the idempotency guard doing its
job.

### Stale Output Purge on Re-upload

OCR has a retry-safe recovery path: on a Step Functions retry the document is
reloaded with `pages={}`, so before re-OCRing it scans
`s3://<OutputBucket>/<key>/pages/` and reuses any page that already has all four
of its files (`rawText.json`, `result.json`, `textConfidence.json`, `image.*`).
That is what makes a throttled OCR retry cheap — and it is also why uploading a
**different** document under an **existing** filename used to produce the
previous document's extraction ([#719](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/719)).
Two paths now purge before processing: the queue sender removes `<key>/pages/`
and `<key>/summary/` on every upload event, and the **Reprocess** action removes
everything under `<key>/` except `<key>/runs/` (matching its "start over" intent).
`summary/` holds the previous document's summary and the full text that Chat with
Document caches there; summarization writes both again when it runs, so removing
them only matters for a run that does not summarize. Neither path removes the
outputs of another document stored beneath the key (an upload at
`<key>/summary/x.pdf`, for example).

This failure is quiet in the same way the concurrency leak is: if the purge only
partly succeeds, the document processes, reports success, and silently carries
text from the old document — recovery needs just **one** surviving complete page
to skip OCR for it. Processing deliberately continues on a purge failure (a
possibly-stale extraction beats a dropped upload or a refused reprocess), so the
signal has to come from a metric rather than the document's own status.

One metric in the stack's own namespace (`<StackName>`):

- **`StaleOutputPurgeFailed`** — published (value `1`) whenever a purge raises.
  Both the ingest path and the reprocess path publish it, with no dimensions and
  into the **root** stack's namespace, so one metric and one alarm cover both.
  Published only on failure, so no data means every purge succeeded.

One alarm publishes to `AlertsTopic`:

- **`StaleOutputPurgeFailedAlarm`** — any occurrence within 5 minutes. Unlike
  concurrency drift there is no self-healing path: the stale pages sit in S3
  until someone removes them, and every later upload of that key inherits the
  same wrong results — so this alarms on the **first** failure rather than on a
  sustained trend.

Two dashboard widgets are paired on the main dashboard: **Stale Output Purge
Failures** (the count across both paths) and **Stale Output Purge Failures —
affected keys** (a Logs Insights table over the Queue Sender log group).

**Recovering:** identify the affected keys, then delete
`s3://<OutputBucket>/<key>/pages/` and re-upload or reprocess the document.
The log widget covers the ingest path; for the reprocess path, query the
`ReprocessDocumentResolverFunction` log group (in the API-resolvers nested
stack) instead. The two paths log different messages:

| Path | Log group | Message |
|---|---|---|
| Upload / re-upload | `QueueSender` | `Failed to purge previous output data for <key>` |
| Reprocess action | `ReprocessDocumentResolverFunction` | `Failed to delete previous output data for <key>` |

The most common cause is a KMS or bucket-policy change that denies
`s3:DeleteObject` to the purging role — check that before assuming a transient
S3 error.

**Note:** because the purge runs on every upload, a re-upload of a
byte-identical file no longer reuses the prior OCR cache; it re-OCRs from
scratch.

### Configuration Prefix Mappings

A [config prefix mapping](configuration-profiles.md#prefix-mappings-assigning-a-profile-by-where-a-document-lands)
assigns a Configuration Profile to everything arriving under an S3 prefix. Because
that decision happens at ingest and is then invisible in the document's own result,
it is instrumented: five metrics in the stack's own namespace (`<StackName>`). All five have **more than one emitter** — the queue sender on upload ingest, and the reprocess resolver on a re-run that reads the mappings: one that names a profile, or one of a document with no recorded profile (a re-run that keeps the document's own profile reads no mapping and publishes none of them). Both publish into the same namespace with the same dimension schema, so one alarm covers both paths. `PrefixMappingLookupFailed` has a **third**, the upload resolver, for the reason below.

| Metric | Published when | Dimensions |
|---|---|---|
| `PrefixMappingApplied` | A mapping **matched** the object's key | `Prefix` |
| `PrefixMappingConflict` | A mapping and the upload's own metadata, or the profile a re-run names, disagreed, and one of them won | `Winner` (`prefix-mapping` or `metadata`) |
| `PrefixMappingRejected` | A "Refuse the conflict" mapping failed a document at ingest, or refused a re-run that names another profile | none |
| `PrefixMappingLookupFailed` | The mapping set could not be read | none |
| `PrefixMappingUnresolvable` | A prefix mapping, or an [attribute mapping](configuration-profiles.md), named a Configuration Profile that does not exist, and the document was refused. The logged reason says which kind | none |

All five publish only on the event, so no data means it has not happened.

[Attribute mappings](document-attributes.md) have two metrics of their own, each
published by the queue sender on upload ingest and by the reprocess resolver on a
re-run that reads the attribute mappings, with no dimensions. A re-run reads them
only for a document that has attributes and either names a profile or has no
recorded profile; one that keeps the document's own profile reads none and publishes
neither:

| Metric | Published when | Alarmed |
|---|---|---|
| `AttributeMappingApplied` | An attribute mapping's claim decided the document's profile: no prefix mapping matched, or the one that did defers to the producer | No |
| `AttributeMappingLookupFailed` | The attribute mappings could not be read for a document that has attributes. It fails open the same way: the document is routed as if no attribute mapping existed | `AttributeMappingLookupFailedAlarm`, on the first occurrence |

`AttributeMappingApplied` is narrower than `PrefixMappingApplied`. A claim that a prefix
mapping overrode, or agreed with, is not counted, and neither is one that refused the
document, so it counts documents whose profile an attribute mapping chose. The
upload resolver publishes `AttributeMappingLookupFailed` too, when it reads the
mappings to scope-check an upload. A document with no attributes never reads the
attribute mappings, so it publishes neither, and on a re-run `AttributeMappingApplied`
is published only for a document with no recorded profile, because a named profile
is the claim and attribute mappings do not decide against it. Both are graphed beside the prefix-mapping
metrics on the dashboard.

[Attribute lookup](document-attributes.md#looking-documents-up-by-attribute) has two failure metrics,
also published by both intake paths, also dimensionless, and both alarmed on the first
occurrence. Each fails open: the document is processed, and it is missing from
attribute lookups until a reprocess from the beginning or
`idp-cli attributes backfill-index` re-syncs it.

| Metric | Published when | Alarm | Log message |
|---|---|---|---|
| `AttributeIndexSettingsLookupFailed` | The stack's indexed attribute keys could not be read, so no lookup items were written for the document | `AttributeIndexSettingsLookupFailedAlarm` | `Could not read the indexed attribute keys` |
| `AttributeLookupSyncFailed` | The indexed keys were read, but the document's lookup items could not be written | `AttributeLookupSyncFailedAlarm` | `Could not sync the attribute lookup items of <key>` |

The log line names the document key and the error class, never an attribute value.
A stack with no indexed keys writes no lookup items and publishes neither metric.

⚠️ **Two of these do not mean quite what their names suggest, and both differences
matter when you build a graph on them.** `PrefixMappingApplied` is published whenever a
mapping *matched the key* — which includes the case where the conflict mode handed the
decision to the upload's own metadata. So it counts documents a mapping was consulted
for, not documents a mapping decided. For the latter, subtract `PrefixMappingConflict`
filtered to `Winner=metadata`. And `PrefixMappingConflict` is published only when the
document *proceeded*: a refusal returns before it, so a document refused by a "Refuse the
conflict" mapping publishes `PrefixMappingRejected` alone, and one refused because its
mapping names a missing profile publishes `PrefixMappingUnresolvable` alone. Summing
conflicts to count disagreements therefore undercounts by exactly the refusals.

**Three of the five are alarmed**, with different thresholds for different reasons.
`PrefixMappingLookupFailed` and `PrefixMappingUnresolvable` alarm on the **first**
occurrence. The first means documents are being processed with no mapping applied: they
succeed and report success, and the only per-document trace is a warning processing
issue (`config_prefix_mapping_lookup_failed`), which is why the metric is what an
operator is alerted by. The second means every document arriving at a mapped prefix is
being refused until the mapping or its profile is fixed. `PrefixMappingRejected` alarms on **volume**
instead, covered below.

`PrefixMappingLookupFailed` is quiet by construction, because resolution deliberately
**fails open**. Halting document ingest for a whole deployment when a *routing* table
cannot be read is worse than processing under the active profile, which is what every
one of those documents did before mappings existed. The cost of that choice is that
during such a window every "Refuse the conflict" mapping is bypassed, which is exactly
why the metric is alarmed rather than only logged. The most common cause is a KMS or
table-policy change denying `dynamodb:GetItem` on the `ConfigurationTable` to the queue
sender's role — check that before assuming a transient DynamoDB error.

⚠️ **One of this metric's three emitters is an authorization signal, not just an
availability one.** The upload resolver reads the mapping set to decide whether the
caller may write to the destination at all, and the queue sender reads it again seconds
later to assign the configuration. If the first read fails and the second succeeds, the
upload was scope-checked against a destination that looked *unmapped* — so it resolved
to the caller's own profile, in scope — and was then assigned the mapping's profile at
ingest, which can place a scope-restricted user's document under a profile outside their
scope. Nothing is wrong with the mapping and nothing fails; the document simply ends up
somewhere the check would have refused. A `PrefixMappingLookupFailed` whose log line
came from the upload resolver is therefore worth reviewing against the documents that
arrived in the same window, which the `ConfigSource` and `ConfigMappingPrefix` fields on
each tracking row make answerable.

The **other** direction of the same window is closed rather than monitored, and the
reason is worth knowing because it explains an upload refusal that looks unnecessary.
If the upload resolver's read succeeds and the queue sender's fails, the document is
assigned from its own upload metadata instead of from the mapping — so a profile the
caller *named* becomes the one that applies, even where a mapping would have overridden
it. A scope-restricted caller is therefore refused for naming a profile outside their
scope **even when a mapping was going to win**, which is why such an upload gets a 403
rather than silently having its choice overridden. Nothing is emitted for it, because
nothing degraded: the refusal is the control working.

`PrefixMappingUnresolvable` means a mapping names a Configuration **Profile** that does
not exist. The document is refused and recorded as Failed, with a reason naming the
mapping's prefix and the missing profile, and the log line names which mapping is stale.
`putConfigPrefixMapping` refuses a mapping naming something that does not exist, so this
is always a *later* deletion rather than a typo at creation.

⚠️ **It does not cover a missing revision**, and nothing else does either. The
existence check at ingest is on the profile; a revision the mapping *pins* is passed
through without being looked for. A mapping pinned to a revision that has since been
deleted, or whose stored body has passed its `DataRetentionInDays` expiry, therefore
publishes no metric at ingest — the document is stamped with that revision number and
then **fails** later, when the configuration is loaded, which at least means it is not
silently processed under something else. The pin protects a revision from history
pruning, not from an explicit `deleteConfigProfileRevision` (which refuses only a
profile's *current* revision) and not from body expiry, so both routes are reachable. If
your mappings pin revisions, audit them against the profile's revision history rather
than expecting this alarm to catch it.

`PrefixMappingRejected` is alarmed too, but it is not a fault signal: a refusing
mapping doing its job publishes it. Hence a threshold above zero — more than five
refusals in each of two consecutive five-minute periods — rather than the
first-occurrence thresholds above. Alarm on it to notice that a producer is
persistently submitting to a prefix it is not configured for, which is a wiring problem
at the producer rather than in this deployment. Each refused document appears in the
UI as **Failed** with the reason on it, so no investigation starts from the metric
alone.

### Tenant Isolation

With `TenantIsolationMode=Strict` (see [Multi-Tenant Isolation](multi-tenancy.md)), the
queue sender checks every incoming document against the tenant declarations and
publishes two metrics in the stack's namespace:

| Metric | Published when | Alarmed |
|---|---|---|
| `TenantBoundaryRejected` | A document was refused because its key and its resolved profile belong to different tenants, or it landed outside every tenant | No: this is the control working. A sustained count usually means an uploader is writing to the wrong prefix |
| `TenantIsolationLookupFailed` | The tenant declarations could not be read | Yes, `TenantIsolationLookupFailedAlarm`, on the first occurrence (strict stacks only) |

Unlike prefix mappings, the tenant check **fails closed**. When the declarations
cannot be read, the document is not processed; Lambda retries the event twice and
then sends it to the QueueSender dead-letter queue. The object remains in the Input
bucket, so once the cause is fixed (typically a KMS or policy change denying
`dynamodb:GetItem` on the ConfigurationTable) re-upload the object or redrive the
queue. A refused document appears in the document list as **Failed** with the reason.

### Review Routing

The Review Routing step (`RoutingFunction`) decides after policy rule validation
whether a document is held in a review queue (see
[Review Routing](review-routing.md)). It publishes these metrics in the stack's
namespace:

| Metric | Published when | What to do |
|---|---|---|
| `RoutingDecisions` (dimension `Decision`: `hold`, `continue`, `rejected`, `rerun`) | Every decision | The share of `hold` is the share of documents sent to review, and the share of `rerun` the share a routing rule runs again under another profile |
| `RoutingStaleReference` | A routing rule referred to something that could not be read for the document: a class the profile no longer has, a policy rule result when policy rule validation left no summary, a section result that could not be read | Check the routing rule against the profile's classes and Policy Schema; **Test on a document** on the Routing Rules tab names the reference |
| `RoutingPlacementLimit` | A reviewed document was sent to a queue again more times in a row than `routing.max_consecutive_placements` allows, and continued without another review | Add `reviewed = false` to the routing rule that keeps matching, or raise the limit |
| `RoutingRerunRefused` (published by the workflow tracker) | The run a routing rule's `run_from` outcome asked for could not be queued, because the profile it names changed after the Review Routing step checked it, or its overrides don't apply. The document ends as `FAILED`, with the reason on the document | Check the profile and the overrides the routing rule names, then reprocess the document |
| `RoutingRerunUnreadable` (published by the workflow tracker) | A run ended for a `run_from` outcome, and the workflow tracker could not read the request it left, so it queued nothing. The document ends as `FAILED` (`routing_rerun_unreadable`). The likely cause is a stack update in progress, with the pattern stack newer than the main stack | Finish the stack update, then reprocess the document |
| `JobFinalizeFailed` (published by the workflow tracker) | A /Jobs API file whose `run_from` run was not queued could not be finished, or the job it completed could not be handed to the job tracker for its results zip | Check the workflow tracker's log for `Could not finish job file`, which names the file |
| `RoutingReasonFallback` (dimension `Cause`: `no_reason`, `render_error`) | A document was given the generated reason: its routing rule has no reason of its own (`no_reason`), or that reason could not be filled in for the document (`render_error`) | `no_reason` is informational; write a reason on the routing rule to replace the generated text. For `render_error`, find the routing rule in the `event=routing_reason_render_failed` log line and check its placeholders |
| `RoutingEngineErrors` (dimensions `Engine`, `Code`) | A routing table names the `kie` engine and the engine could not answer one try. The table was tried again, or, after the last try, the document went to the Default queue (or continued after a review) at the Review Routing step and stopped at a hook point ([Engines](review-routing.md#engines)). One document whose engine was throttled can count several times | Read `Code` (see [Engines](review-routing.md#engines)). For `INVOKE_FAILED` or `ENGINE_ERROR`, check the DMN engine's Lambda errors and throttles alarms, and for `INVOKE_FAILED` also that the routing function may invoke the engine; for a refusal, test the table on a document |

Each decision is also one log line, `event=routing_decision decision=… reason=… rule=…
queue=… reason_source=…`, in `/<StackName>-PATTERNSTACK-<id>/lambda/RoutingFunction`.
The line is written at `INFO`, so a stack at the default `LogLevel` of `WARN` doesn't
write it (see [`LogLevel`](#loglevel--what-warn-turns-off)). At `WARN`, count
decisions with the `RoutingDecisions` metric, and read one document's decision as
`$.RoutingResult` in its Step Functions execution history. `reason` says why the step
decided as it did. A document that was not held because
routing rules are not evaluated is logged with one of:

| `reason` | Why no document is held |
|---|---|
| `hitl_off` | Review Routing is off in the document's configuration profile (`hitl.enabled`) |
| `default_queue_off` | The Default review queue is missing or disabled |
| `no_review_store` | The stack has no review queues (a headless deployment) |
| `test_studio` | The document belongs to a Test Studio run |

The other values are listed in
[Logs and metrics](review-routing.md#logs-and-metrics). `reason_source` is `admin` or
`fallback` for a held document, and the reason the reviewer reads is never logged:
it can hold extracted values. A routing table that cannot be evaluated is logged as
`event=routing_evaluation_failed` with the error, and the document goes to the
Default queue rather than past review. When the table's engine could not answer,
the line carries `cause=engine`, a `code`, `error_hash` in place of the engine's
message and `retry`, which says whether the step is retried first, and the
`RoutingEngineErrors` metric counts the try (see
[Engines](review-routing.md#engines)). A `run_from` outcome the step refuses is
logged apart from that, as `event=routing_rerun_refused` with the table, the rule,
the step and the profile. The first is an `ERROR` line and the second a `WARNING`
line, so a stack at `WARN` writes both.
A routing record whose run was not queued is logged by the workflow tracker as
`event=routing_rerun_not_run` with the reason.

The step that applies a completed review (`ApplyReviewChangesFunction`) logs to
`/<StackName>-PATTERNSTACK-<id>/lambda/ApplyReviewChangesFunction`. Both names come
from the nested pattern stack, so list on the `/<StackName>-PATTERNSTACK` prefix to
find them. Both functions are on the pattern dashboard's Lambda widgets with the
other processing functions.

### Confidence Assessment Degraded

Confidence assessment is an *enrichment* pass: extraction has already run,
written its results and been paid for by the time it starts. So when the
confidence model fails **deterministically** — most often
`ValidationException: Input is too long for requested model.`, which a retry
would send again unchanged — the Assessment Lambda keeps the extraction and
degrades that section instead of failing the document
([#901](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/901)).
The document completes, its extracted data is intact, and the gap is recorded as
an error-severity `assessment_failed_confidence_unavailable` processing issue on
the section.

A section can also reach the Assessment step with **nothing to assess** — no
extraction result written for it, no pages listed on it, an extraction result
whose `inference_result` is empty, or none of the pages it lists present in the
document. The confidence model is never called, so this
is not a confidence failure and the document completes for the same reason, but
the outcome for that section is identical: no confidence scores, and therefore no
coverage by confidence-based review. It is recorded as an error-severity
`assessment_skipped_confidence_unavailable` issue on the section
([#1006](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1006)).

**A section none of whose pages the document contains is skipped rather than
scored.** With no page text and no page image the confidence model has nothing to
judge the extracted values against, and a score produced in that state is a
number with no evidence behind it — indistinguishable in the UI, in HITL routing
and in the reporting lake from one read off the page. So the pass does not run for
it, and the section is reported as unscored like the other nothing-to-assess
cases. A section missing only *some* of its pages still gets confidence scores,
because partial evidence is not no evidence, and carries a warning-severity
`assessment_pages_missing` issue naming the absent pages; that case publishes no
metric, since the section is not coming back without confidence. Either way the
cause is upstream — check the Classification step's section boundaries and the OCR
step's page list.

A section whose confidence prompt asks for OCR confidence (`{OCR_TEXT_CONFIDENCE}`)
while some of its pages supplied none carries a warning-severity
`assessment_ocr_confidence_unavailable` issue naming those pages. It publishes no
metric either, because the section has scores, computed without one of their
inputs. Check that the OCR step's `textConfidence.json` exists under each named
page's output prefix, then reprocess from Assessment.

Not every empty result is a gap, though. Extraction records **why** its effective
schema was empty (`metadata.empty_schema_reason` in the section's `result.json`),
and two of the three causes report nothing here:

- **the class has no attributes to extract** — it is in configuration and declares
  none. An authoring choice; nothing was expected from the section;
- **classification determined no class**, so the section is labelled
  `unclassified` — a blank page, a page whose classification failed, or any page in
  a deployment with no document types configured. The [classification
  stage](./classification.md#pages-classification-could-not-classify) reports this
  one on the paths that scope note lists, at the severity it can judge and with a remedy that points at the right
  place. An error indicator and an alarm data point per blank page would make both
  this page's alarm and that indicator useless;
- **the section's named class is absent from the configuration in force** — renamed
  or deleted while documents were in flight, an old document reprocessed under a
  newer configuration, or a classifier prediction outside the configured vocabulary
  on a path that does not enforce one. That is a fault: the section's fields were
  never extracted. It **is** reported here, alongside an error-severity
  `extraction_class_not_configured` issue from the Extraction step.

⚠️ **That last case is not always rare, and which configuration you run decides
it.** With `enforceValidClasses` on (the default) — it lives in each
class-assigning call's `validation` block, at
`classification.combined.llm.validation.enforceValidClasses` and
`classification.split_then_classify.section_classification.llm.validation.enforceValidClasses`
— every call that
assigns a class — combined classification at page or packet granularity, and
split-then-classify section classification — re-prompts on an out-of-vocabulary prediction and then assigns
`fallback_class`, so it becomes the silent `unclassified` case above and the count
really is bounded by configuration edits. With `enforceValidClasses: false` the
model's invented class name is stored verbatim, and there the rate follows model
output rather than operator action. Small, cheap classification models are the most
prone to those predictions. On that path expect data points proportional to
throughput, and use `ConfidenceUnavailableThreshold` to set the volume at which it
is worth paging; better still, define the classes the model keeps reaching for, or
turn enforcement on. See
[Enforcing a Valid Class Vocabulary](./classification.md#enforcing-a-valid-class-vocabulary-validation--retry). The report itself is correct either way — the section holds no data — so the
parameter, not a carve-out, is the right lever.

The first two report nothing at all, exactly as an
[excluded class](./classification.md) does.

That is the right trade for one section, and it creates a monitoring gap for the
fleet ([#996](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/996)):
a **systemic** confidence failure no longer fails documents, so it no longer
lights `WorkflowErrorsAlarm` or any DLQ alarm. Without a metric it would be
visible only in the Sections panel, one document at a time. `ProcessingIssueCount`
does not help — it is a DynamoDB attribute on the tracking record, not a
CloudWatch metric.

One metric in the stack's own namespace (`<StackName>`):

- **`AssessmentConfidenceUnavailable`** — published (value `1`) by the unified
  pattern's `AssessmentFunction`, with no dimensions, each time a section ends up
  with **no confidence scores**, whichever of the two causes above put it there.
  It reaches the **root** stack's namespace because that function's
  `METRIC_NAMESPACE` is the `StackName` the parent passes down. The metric
  deliberately does not separate a failed confidence pass from a skipped one: the
  question it exists to answer is "are sections coming back without confidence?",
  and the answer is yes either way. The section's issue code is what tells the two
  apart once you open the document, and they point at different remedies — the
  confidence model for a failure, whatever produced the section for a skip.
  Nothing is published for a section the confidence pass was never going to score:
  one whose class is **excluded**, one whose class is in configuration with **no
  attributes to extract**, one that classification **could not classify at all**
  (which is what a blank page produces — the classification stage reports that
  instead), or any section at all when confidence assessment is switched off in
  configuration. All four are expected on healthy
  documents — a single blank page or cover sheet produces one — so counting
  them would breach the alarm's threshold on ordinary throughput. A section whose
  **named class is missing from the configuration** is not in that set and does
  publish, because the section was expected to hold data and holds none — on the
  default classification configuration that needs a configuration edit to happen at
  all, but on the two non-enforcing ones described above it follows model output, so
  tune `ConfidenceUnavailableThreshold` to your corpus there. **No data
  therefore means every section that should have been scored was scored** — give
  or take a confidence pass that failed transiently and succeeded on retry.

One alarm publishes to `AlertsTopic`:

- **`AssessmentConfidenceUnavailableAlarm`** — `ConfidenceUnavailableThreshold`
  (default `10`) or more degrades within 15 minutes. Unlike
  `StaleOutputPurgeFailedAlarm` this deliberately does **not** alarm on the first
  occurrence: a single degraded section is an expected, self-limiting outcome — one
  unusually large section against a small-context confidence model produces it with
  nothing misconfigured. A steady stream is what a systemic cause produces, because
  it degrades every section of every document. The default assumes no single
  document legitimately produces ten degrades; **raise the parameter if your
  documents split into many sections** that a small-context confidence model cannot
  fit, since one such document would otherwise fire it on its own. The
  unified-pattern dashboard draws the configured value as its annotation, so the
  graph and the trigger stay in step when you tune it.

**Diagnosing.** Start from the recorded issue's `code`, which says whether the
confidence pass failed or never ran, and its `root_cause`, which names the
underlying exception for a failure and what the section was missing for a skip.
The same line is logged at ERROR in the AssessmentFunction log group. Note
that group is `/<StackName>-PATTERNSTACK-<id>/lambda/AssessmentFunction`: the name
comes from `AWS::StackName` **inside the nested pattern template**, which is the
nested stack's CloudFormation-generated name, not the root stack's — so list on the
`/<StackName>-PATTERNSTACK` prefix rather than typing the path. A failure logs
"Deterministic (non-retryable) assessment failure"; a skip logs what the section
was missing. The causes worth checking first:

| Symptom in the recorded issue | Likely cause | Fix |
|---|---|---|
| `ValidationException: Input is too long for requested model.` | The confidence model's input limit is smaller than the sections being assessed | Lower `extraction.confidence.list_batch_size`, or configure a confidence model with a larger context window |
| `RequestImagePayloadTooLarge`, naming a byte budget | A confidence request's page images were over the size Amazon Bedrock accepts for one request, even after being re-encoded smaller. The limit is on bytes, not tokens | Lower `extraction.confidence.image.target_width` / `target_height`, or process smaller sections. A model with a larger context window does not help |
| `AccessDeniedException` on `bedrock:InvokeModel` | The configured confidence model is not granted, or model access was revoked | Grant the model in Bedrock console → Model access, and check the Lambda role |
| `ValidationException` naming the model id | The model id is not available in this region | Choose a model enabled in the deployment region |
| No exception at all, and the code is `assessment_skipped_confidence_unavailable` | The section reached assessment with nothing to assess: no extraction result, no pages, or an empty `inference_result` | Look at the stage that produced the section — Extraction for a missing or empty result, Classification for a section with no pages — not at the confidence model |
| The same code, with a `root_cause` naming a class that is "not in the configuration" | The section's class was renamed or deleted while documents were in flight, the document was reprocessed under a configuration that no longer defines its class, or the classifier predicted a class outside the vocabulary on a path that does not enforce one. No fields were extracted either — the section carries `extraction_class_not_configured` too | Add the class to the configuration, reclassify the document under the current one, or turn `enforceValidClasses` on. Not a confidence problem. If these arrive steadily, check which classification strategy and enforcement setting you are running before raising `ConfidenceUnavailableThreshold` |
| The same code, with a `root_cause` saying none of the section's pages are present in the document | The section lists page IDs the document does not contain, so there was no page text or image to assess against. Before this was detected the pass ran anyway and returned scores derived from nothing | Check the Classification step's section boundaries and the OCR step's page list. A warning-severity `assessment_pages_missing` (no metric) marks the partial case, where only some pages were absent |

**What is lost while it is firing:** the affected sections have no confidence
values, so they are not covered by confidence-based review — HITL confidence
routing and the UI threshold signals do not apply to them, and per-field scores
are absent in the UI. The extracted data itself is unaffected.

One dashboard widget on the **unified pattern** dashboard (not the main one):
**Confidence Assessment Degraded**, a 15-minute-period count with the alarm
threshold drawn as an annotation so the trend and the trigger are read together.

### Agent Transcript Write Failures

The analytics UI replays an agent conversation from `agent_messages` on the job
record, which is the **whole transcript held in one DynamoDB attribute**. Appending
a message therefore means reading the array, growing it by one and writing it back,
and every sub-agent in a turn does that against the *same* record — nothing caps how
many sub-agents a turn may use. Each append is conditional on a version attribute so
an overlapping writer is rejected rather than overwritten, and a rejected append is
rebuilt on a fresh read with jittered backoff. A message that still cannot be stored
after the retry budget is **dropped**.

Dropping it is the deliberate choice: the alternative is writing the transcript
unconditionally, which forces one message through at the cost of every message
written since the read. What matters operationally is that the drop is **visible**,
because the unguarded version of this append lost most of a transcript with every
individual write reporting success
([#1098](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1098)).

**Only the analytics agent records a transcript.** `AGENT_TABLE` is set on exactly two
functions — `AgentProcessorFunction`, which is this path, and
`AgentCoreMCPHandlerFunction`, which builds no agent — and a transcript logger also
needs the `job_id` and `user_id` that only the analytics entry point passes. Agent chat
stores no transcript, so neither metric below can come from it.

Two metrics in the stack's own namespace (`<StackName>`), both published with no
dimensions by `DynamoDBMessageLogger` in `idp_common.agents.common`, both from
`AgentProcessorFunction`, which sets `METRIC_NAMESPACE` to the root stack name and
whose `cloudwatch:PutMetricData` grant permits that namespace alongside
`IDPControlPlane`. They are separate because only one of them means the message is
gone:

- **`AgentTranscriptMessageDropped`** — value `1` per message the append gave up on:
  the conflict retries ran out, or the read kept failing. **The message is lost.** No
  data means nothing was dropped.
- **`AgentTranscriptDrainIncomplete`** — one datum per drain that did not finish,
  carrying the **number of messages** it left behind, so `Sum` counts messages. An
  agent's close waits two seconds for whatever is still queued; this is what the wait
  left. **The message is not necessarily lost** — the wait stops without cancelling,
  and Lambda resumes unfinished background work if that execution environment is
  thawed again. No data means every drain finished.

Two alarms publish to `AlertsTopic`:

- **`AgentTranscriptMessageDroppedAlarm`** — ten or more dropped messages within 15
  minutes. Like `AssessmentConfidenceUnavailableAlarm`, and unlike
  `StaleOutputPurgeFailedAlarm`, it deliberately does **not** fire on the first
  occurrence: one drop is a tolerated outcome of a bounded retry under a burst and
  costs a single transcript entry that nothing else depends on. A stream of them
  means transcripts are being recorded with gaps across the board.
- **`AgentTranscriptDrainIncompleteAlarm`** — ten or more messages left behind within
  15 minutes. Volume rather than first occurrence for a weaker reason than its sibling:
  a single incomplete drain usually costs nothing, because the write resumes on the
  next thaw. What is worth waking someone for is writes routinely outlasting the agents
  that queued them.

**Diagnosing.** The log line beside every emit names the job id and the message's
role and timestamp, at ERROR in `AgentProcessorFunction`'s log group. It does not name a
`sequence_number`, because that value is the message's position in the *stored*
transcript and a message that was never stored has none. That log group is not under a
`/aws/lambda/<StackName>-` prefix you can guess: the function declares no
`LogGroupName`, so it takes CloudFormation's generated name and lists on the
`<StackName>-` prefix with **no leading slash**. The three causes read differently:

| Log line | Cause | Fix |
|---|---|---|
| `Gave up appending message ... after N attempts` | Sustained contention: many sub-agents writing one job record | Expected under a wide fan-out; if it is steady, look at how many agents the requests select. Selecting every available agent is one click in the UI |
| `Could not read existing messages ... after N attempts` | The read itself kept failing — throughput on the agent table, or a transient service error | Check the agent table's throttling metrics. A read error that cannot succeed on retry (`AccessDeniedException`, `ValidationException`) is not retried and is logged once, so a single warning of that shape points at the grant or the request rather than at load |
| `Agent transcript write for job ... did not finish within Ns` | The agent closed and the bounded drain at its exit could not complete this write in time — a write deep in a retry ladder, or a burst queued behind one. This is the one that feeds `AgentTranscriptDrainIncomplete` | Check the agent table's latency and throttling metrics. Unlike the two above, the message may well have been persisted: see below |

**What is lost while either alarm is firing:** entries in the stored conversation
transcript, so a replayed conversation shows gaps. The agent's own answer to the user,
the job's outcome and every extracted result are unaffected — these metrics watch a
path whose failure the workflow reports as success.

**The two metrics do not license the same conclusion, which is why they are separate.**
`AgentTranscriptMessageDropped` means the message is gone: the append gave up.
`AgentTranscriptDrainIncomplete` means only that a write outlived the agent that queued
it. Stopping the wait does not cancel the write, and Lambda resumes unfinished
background work if that execution environment is thawed for another invocation, so the
message frequently is stored — just after the session that was reading the transcript
has moved on. It is lost only if the environment is reclaimed instead of reused, which
is the certain outcome for the last invocation before a scale-down. Folding the two
together would page whoever alarmed on a destroyed transcript every time an environment
froze and thawed.

The drain is what makes the third case bounded and visible at all. Transcript writes
are queued on a thread pool, and a Lambda invocation ends with the execution
environment being *frozen* rather than shut down, so nothing flushes that queue on its
own — an agent's context-manager exit waits for it, for two seconds, and reports what
it could not finish
([#1110](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1110)).

### Reporting Data Not Saved

The reporting step (`SaveReportingDataFunctionV2`) writes several data sets for each
document in one call: `metering`, `sections`, `evaluation_results`,
`rule_validation_results` and `document_reviews`. A writer can decline a data set,
because the file it would replace holds another document's rows, or fail to write it.
The call still answers the workflow 200, because the workflow tracker records an
execution's metering as reported only on a 200, so a failure there would leave
metering that was written unrecorded and let a redelivery count it twice. A data set
that was not saved is therefore reported on its own:

- **`ReportingDataNotSaved`**, in the stack's own namespace (`<StackName>`), with a
  `DataSet` dimension naming the data set, value `1` per data set not saved. No data
  means every data set was saved.
- An ERROR line in the function's log group, `Reporting data set '<data set>' was not
  saved for document '<document id>': status <code>, <reason>`. A 409 is a writer that
  declined, and the writer's own ERROR line just before it names the file it left in
  place; a 500 is a write that failed, including a section that could not be read
  or written while the document's other sections were saved.

No alarm watches this metric. While it has data, the named data sets are missing from
the reporting database for those documents: their rows do not appear in Athena, the
Analytics agent's answers or the rollups. Reprocessing a document writes them again.
See [Reporting Database](reporting-database.md#object-and-table-names).

## Log Groups

The solution creates centralized logging across all components:

- `/aws/stepfunctions/IDPWorkflow`: Step Function execution logs
- `/aws/lambda/QueueProcessor`: Document queue processing logs
- `/aws/lambda/OCRFunction`: OCR processing logs and errors
- `/aws/lambda/ClassificationFunction`: Classification processing logs
- `/aws/lambda/ExtractionFunction`: Extraction processing logs
- `/<StackName>-PATTERNSTACK-<id>/lambda/RoutingFunction`: Review Routing decisions, one line per document at `LogLevel` `INFO` or `DEBUG`
- `/<StackName>-PATTERNSTACK-<id>/lambda/ApplyReviewChangesFunction`: The step that applies a completed review
- `/aws/lambda/TrackingFunction`: Document tracking and status logs
- The REST API's access logs and the dispatcher Lambda's log group: Web UI API activity (the dispatcher is the single entry point for every UI query and mutation)

All logs include correlation IDs for tracing individual document processing journeys.

### `LogLevel` — what `WARN` turns off

The `LogLevel` stack parameter defaults to `WARN`. At `INFO` or `DEBUG` the
accelerator can write S3 presigned URLs, document contents and PII into
CloudWatch Logs, which is why [well-architected](./well-architected.md) has
recommended `WARN` or `ERROR` for production and why the default was changed from
`INFO` (AppSec finding #9). An **existing** stack keeps whatever value it was
deployed with — CloudFormation preserves the previous parameter value on update —
so this only affects new stacks and updates that re-specify the parameter.

The Bedrock client's logger follows the same level. The prompt itself (the system
prompt, the messages with the page's OCR text, and the tool configuration) is logged
only at `DEBUG`, so `INFO` shows each request's model, inference settings, duration
and token usage but not the document. When a model's output cannot be parsed, the
error line no longer carries a preview of that output; the preview is logged at
`DEBUG`. The same holds for the other places a model's output used to reach the logs
above `DEBUG`: the LLM comparator's reason, class discovery's responses, the
assessment and Z3 value-extraction errors, Z3's extracted values, the agents' message
and tool content, and the BDA human-review item.

Some functions also read a `BEDROCK_LOG_LEVEL` environment variable, which overrides
the Bedrock client's level for that function. A function reads it only if its
`index.py` names `BEDROCK_LOG_LEVEL`, so
`git grep -l BEDROCK_LOG_LEVEL -- '*/index.py'` lists them; any other function, such
as the evaluation function or the agent chat processor, follows `LOG_LEVEL` only. No
stack parameter sets the variable, so add it to the function's environment variables
in the Lambda console. A value set there lasts only until the next stack update,
which rewrites the function's environment from the template, so set it again after
an update.

What you may be used to seeing that is absent at `WARN` comes back only by setting
`LogLevel=INFO` (or `DEBUG`) and accepting the exposure above:

- **Per-stage progress lines.** The `INFO` messages many operators use to follow
  one document through OCR, classification, extraction and assessment. Errors and
  warnings are still logged, and document status is still visible in the Web UI
  and the tracking table.
- **Review Routing decisions.** The `event=routing_decision` line, one per
  decision at the Review Routing step. The `RoutingDecisions` metric counts them at
  any level, and a document's own decision is `$.RoutingResult` in its execution
  history. A refused `run_from` outcome and a table that cannot be evaluated are
  `WARNING` lines and are still written.
- **The Web UI REST API access log.** Access logging on the API Gateway stage is
  only configured when `LogLevel` is `INFO` or `DEBUG` (finding API-GW-006). It
  records request metadata only, never bodies, but it is the only trace of
  requests that fail *before* the dispatcher Lambda — authorizer 401/403s, WAF
  blocks, CORS and gateway responses. This is deliberately coupled to `LogLevel`
  rather than given its own parameter, so emitting request metadata stays one
  visible decision.
- **The dashboard widget "Count of Workflow Executions over latency threshold".**
  It is a Logs Insights query that parses the workflow tracker's `INFO` line
  `Publishing latency metrics - ... total: <n>ms`, so at `WARN` the widget is
  always empty. It is the only dashboard element with this dependency. The
  underlying data is still published as custom metrics
  (`QueueLatencyMilliseconds`, `WorkflowLatencyMilliseconds`,
  `TotalLatencyMilliseconds` in the stack's metric namespace), which drive the
  "Queue Latency" and "Workflow Latency" widgets next to it; `SlowExecutionsAlarm`
  reads Step Functions' own `ExecutionTime` metric. Neither the metrics nor the
  alarm depend on the log level, so nothing you would *alert* on is lost — only
  that one per-minute count.
- **Installed features are not affected — they still log at `INFO`.** Each
  installable feature (for example `pii-anonymizer`) is its own stack, launched
  with the `LogLevel` pinned in its `feature.yaml`, which is `INFO` for the six
  shipped features. The host's value is not forwarded. Change the feature stack's
  `LogLevel` parameter after install if you need it at `WARN`; newly scaffolded
  features default to `WARN`.
- **`idp-cli deploy --log-level` has no CLI default.** Omit it to get the template
  default on a new stack or to preserve the current value on an update. Passing
  `--log-level INFO` is honoured; it used to be silently treated as "unset".

### `ManageApiGatewayAccountSettings` — one deployment per Region owns the API Gateway logging role

API Gateway writes REST API stage logs (the access log and the `ERROR`-level
execution log above) through a CloudWatch role named in the API Gateway
**account settings**. That is one setting per AWS account and Region, not per
API, and API Gateway refuses to create a stage with access logging until it is
set. So at `LogLevel` `INFO` or `DEBUG` a deployment creates an IAM role with the
`AmazonAPIGatewayPushToCloudWatchLogs` managed policy and points the Region's
setting at it (`ApiGatewayCloudWatchRole` and `ApiGatewayAccount` in
`nested/api-resolvers/template.yaml`). At `WARN` or `ERROR` it creates neither and
the parameter has no effect.

Every deployment that does this points the setting at its **own** role, so two
deployments in one Region overwrite each other's setting. Logging keeps working,
because every role grants the same policy, but the Region's logging then depends
on whichever deployment wrote last, and a Terraform deployment reports the other
deployment's write as drift on every plan and sets it back on every apply.

The `ManageApiGatewayAccountSettings` parameter (default `true`) decides whether a
deployment manages the setting. With `true` it behaves as described above. With
`false` it creates neither the role nor the setting; its stage still has access
and execution logging configured, and it uses whatever role the Region already
has. Nothing else in the stack uses that role.

- **Let one deployment per Region manage it**, and deploy every other deployment
  in that Region with `ManageApiGatewayAccountSettings=false`. The default keeps
  an existing stack unchanged on update.
- **A `false` deployment needs the setting to exist already.** At `INFO` or
  `DEBUG`, if the Region has no API Gateway CloudWatch role set, creating its API
  stage fails with *CloudWatch Logs role ARN must be set in account settings to
  enable logging*. Deploy the managing deployment first, or set the role yourself
  (API Gateway console, **Settings**, or `aws apigateway update-account`).
- **Deleting the managing deployment leaves the setting working.** Both the role
  and the setting are retained on stack deletion (`DeletionPolicy: Retain`), and
  so on switching a stack from `true` to `false`, so the setting keeps naming the
  retained role and the remaining deployments keep logging. On Terraform the
  role's `AmazonAPIGatewayPushToCloudWatchLogs` attachment is retained with it,
  as CloudFormation keeps a retained role's policies. What breaks logging for
  everyone in the Region is deleting that retained role, or detaching its policy,
  while the setting still names it.
- **`idp-cli delete` and `idp-cli delete --terraform` decide what the retained
  role becomes.** Once the deployment is gone they read the Region's setting and
  act on this deployment's role only:

  | The setting names | What the delete does |
  |---|---|
  | this deployment's role | Keeps the role and says so: it is the Region's logging role. Hand the setting to another role before deleting it (below) |
  | another role that exists | Deletes this deployment's role, which nothing uses |
  | no role | Deletes this deployment's role, which nothing uses |
  | a role that no longer exists | Points the setting at this deployment's retained role, which repairs logging in the Region, and keeps it |
  | something it cannot read | Keeps the role and says what to check |

  A role someone has already deleted is not reported as retained. If the setting
  still names it, the delete says that logging in the Region is not working and
  how to point the setting at a working role; it does not change the setting.

  No case clears the setting or moves it off a role that exists, so a delete
  cannot stop logging for another deployment. The Seller Entitlement Service's
  test teardown, `feature-platform/seller-entitlement-service/tests/teardown_test_stack.sh`,
  makes the same decision for that stack's own retained role. A delete from the
  CloudFormation console runs none of this: the role and the setting are retained, and the role
  stays until you delete it once `aws apigateway get-account` names another.
- **To hand ownership to another deployment**, update that deployment to
  `ManageApiGatewayAccountSettings=true` (it creates its own role and points the
  setting at it), then update or delete the old owner. Only after the setting
  names the new owner's role is it safe to delete the old owner's retained role.
  Check which role the setting names with `aws apigateway get-account`.

The same parameter exists in the Terraform module as the variable
`manage_api_gateway_account_settings`; `idp-cli deploy` takes it as
`--parameters ManageApiGatewayAccountSettings=false`.

## X-Ray Tracing

`EnableXRayTracing` (default `true`) controls AWS X-Ray tracing. On `true` each
covered Lambda runs in `Active` mode and both state machines set
`TracingConfiguration.Enabled`; on `false` the Lambdas run in `PassThrough`, which
records nothing of their own and continues a trace only if a caller already sampled
the request, and the state machines stop tracing. X-Ray is billed per trace
recorded, so `false` is how you take that line of the bill to zero.

It covers both state machines and every traced Lambda in the three templates the
main stack deploys: `template.yaml`, `patterns/unified/template.yaml`, and the
nested `feature-platform/main-stack-extensions/template.yaml`, which receives the
parameter from the main stack the same way it receives `LogLevel` and
`LogRetentionDays`. `scripts/tests/test_xray_tracing.py` is what keeps that true —
it fails if any function in those templates hardcodes a mode, and if any function in
the nested one omits it.

⚠️ **The feature-platform resolvers are new to the traced set, and on the default
`true` they add X-Ray charges an existing deployment did not have.** Those are the
UI-facing resolvers and install hooks in the nested stack. They declared
`Tracing: Active` before, but they share one execution role that carried no
`xray:PutTraceSegments`, so no segment was ever written and nothing was billed —
tracing was on and inert. The role now carries the grant, so with
`EnableXRayTracing=true` they emit segments like every other traced function in the
deployment, and with `false` they emit nothing. If you upgrade and want the previous
X-Ray spend, set the parameter to `false`.

### Installed extensions trace unconditionally

An extension you install from the Extensions catalog — `pii-anonymizer`,
`idp-data-generator`, `confbench-testset`, `sample-feature`,
`sample-health-insurance-review`, or a stack scaffolded from `feature-template` — is
its own CloudFormation stack with its own parameters, launched by you rather than
created by the main stack. The install URL pre-fills only two host-derived values,
`MainStackName` and `FeatureBucket`, so **the main stack's `EnableXRayTracing` does
not reach it**, the same way its `LogLevel` does not (see above). Each of those
templates sets `Tracing: Active` for every function in its `Globals` block, so
setting `EnableXRayTracing=false` on the main stack leaves them tracing.

What that costs depends on the function's execution role, because SAM attaches the
X-Ray write policy only to a role it *generates*:

| Functions in the six extension templates | Traces recorded |
|---|---|
| Those with a SAM-generated execution role — the majority, and every one that serves requests | Yes — SAM attaches its X-Ray managed policy because `Tracing` is declared, so these emit segments and are billed |
| Those with an explicit `Role:` — each `UiDeployerFunction`, plus `idp-data-generator`'s `AgentCoreRuntimeManagerFunction` | No — their roles carry no `xray:PutTraceSegments`, so tracing is declared and produces nothing |

To see the split for the version you are running, rather than trusting a number
written down here, `scripts/tests/test_xray_tracing.py`'s `_traced_without_a_grant`
is the predicate: a function it reports has an explicit role that cannot write a
segment, and every other function in those templates emits.

The policy SAM picks depends on the partition: `AWSXrayWriteOnlyAccess` in `aws`,
and `AWSXRayDaemonWriteAccess` in China and GovCloud. Both grant
`xray:PutTraceSegments`, so the table above reads the same in every partition.

To stop the 13 from tracing today, delete the extension stack, or change
`Globals.Function.Tracing` in the extension's template to `PassThrough` and
republish it. There is no per-extension parameter yet, and adding one is the
obvious third option rather than an unavailable one: all six already declare a
`LogLevel` parameter with its own default that you set on that stack when you
install it, so an `EnableXRayTracing` beside it would follow a pattern these
templates already use. What it would not do is make the main stack's setting reach
them — the catalog install flow pre-fills only `MainStackName` and `FeatureBucket`
from the host — so it is a knob per stack, not one setting for the deployment.

`scripts/tests/test_xray_tracing.py` records these six templates exactly, in both
directions, so a seventh cannot join them silently and converting one forces its
entry to be removed.

## Mode-Specific Monitoring

The unified pattern stack creates one dashboard covering both processing modes, and
the `DashboardMerger` Lambda combines it with the main stack's dashboard. Both
branches are always deployed, so the widgets for both are always present — which of
them carries data depends on the `use_aws_blueprints` configuration flag the documents were
processed under. A mode you are not using reads as flat rather than as missing.

**Blueprint mode** (`use_aws_blueprints: true`) widgets cover the BDA API — *BDA API Request
Status*, *BDA API Request Retries*, *BDA Job Executions* — plus duration,
long-running-invocation and error widgets for *InvokeBDAFunction* and
*ProcessResults*. The branch's completion-handling function has no widget of its
own; its failures surface on the state machine and in its log group.

**Pipeline mode** (`use_aws_blueprints: false`, the default) widgets cover OCR throttling and
errors, the Bedrock token, request-status, retry and latency series, and duration,
long-running-invocation and error widgets per step for OCR, Classification,
Extraction, Assessment and Summarization.

Document and page throughput, Lambda concurrency throttles, Rule Validation and
*Confidence Assessment Degraded* sit outside that split and report the same way in
both modes. To see the widget list for the version you are running, open the
dashboard rather than trusting this summary.

## Alarms the Stack Creates

Every alarm publishes to one SNS topic, `AlertsTopic`. A standard deployment
subscribes the `AdminEmail` address to it at deploy time — but **that subscription
is not live until the address confirms it**, and one address is not an on-call
rota. A `--headless` deployment subscribes **nothing**, because the transform
removes the `AdminEmail` parameter along with the UI, so there setting up delivery
is a required step you perform yourself. Read
[Who receives the alerts](#who-receives-the-alerts) before assuming these alarms
will reach anyone, in either mode.

> ⚠️ **On stacks deployed before release 0.6.7 with the circuit breaker disabled
> (the default), no alarm notification was ever delivered.** `AlertsTopic` is
> always encrypted with the stack's customer-managed key, but the key policy
> statement granting CloudWatch permission to use it was conditional on
> `CircuitBreakerEnabled=true`. With the default `false`, every alarm action
> failed with *"CloudWatch Alarms does not have authorization to access the SNS
> topic encryption key"* — visible only in each alarm's **Actions** history, since
> the alarm itself still transitioned to `ALARM` in the console. The grant is now
> unconditional. If you upgrade a stack that has been alarming silently, expect
> notifications to start arriving; to confirm, check
> `aws cloudwatch describe-alarm-history --alarm-name <name> --history-item-type Action`
> before and after.

All of them set `TreatMissingData: notBreaching`, so an idle stack reads `OK`
rather than `INSUFFICIENT_DATA`. That is deliberate: for these signals "no
documents processed" genuinely means "no failures", and leaving alarms parked in
`INSUFFICIENT_DATA` makes a **broken** alarm indistinguishable from a quiet one
(see the `WorkflowErrorsAlarm` note below).

Most of them send no recovery notification — the majority set only
`AlarmActions`, so returning to `OK` is silent. The ones that *do* notify on
recovery are the DLQ-depth alarms plus the reporting-rollup, circuit-breaker and
malware-no-verdicts alarms, where "it is draining again" or "Bedrock is healthy
again" is itself the information an operator is waiting for. For a count-of-events
alarm there is no such moment: recovery just means the five-minute window moved
on.

| Alarm | Fires when | Topic | Tuned by |
|---|---|---|---|
| `WorkflowErrorsAlarm` | Failed Step Functions executions ≥ threshold in 5 min | `AlertsTopic` | `ErrorThreshold` (default `1`) |
| `SlowExecutionsAlarm` | Average execution time exceeds the threshold over 5 min | `AlertsTopic` | `ExecutionTimeThresholdMs` (default `300000`, i.e. 300 s) |
| `WorkflowTimeoutsAlarm` | Any execution ended `TIMED_OUT` by the execution-level bound in 5 min | `AlertsTopic` | Threshold is fixed (≥ 1); the bound itself is `WorkflowExecutionTimeoutSeconds` (default `21600`, i.e. 6 hours) |
| `ConcurrencyCounterDriftAlarm` | Concurrency drift > 0 sustained for 15 min | `AlertsTopic` | — |
| `ConcurrencyCounterUnderflowAlarm` | Any decrement refused because the counter was not above 0 — a slot released that was not held, either a terminal event processed twice (workflow tracker) or a compensating hand-back with nothing to hand back (queue processor) | `AlertsTopic` | — |
| `ConcurrencyDecrementFailedAlarm` | Any compensating hand-back whose counter write **raised** rather than being refused — logged at ERROR (`Failed to decrement counter`) and continued by design, so each occurrence is one leaked slot that until now moved no metric | `AlertsTopic` | — |
| `ConcurrencyCounterNegativeAlarm` | Concurrency counter observed below 0 in 5 min — the ceiling is being exceeded | `AlertsTopic` | — |
| `DocumentQueueDLQAlarm` | Any message in the document DLQ — a document that failed every retry | `AlertsTopic` | — |
| `QueueSenderDLQAlarm` | Any message in the queue-sender DLQ — an upload that was never enqueued, or a malware verdict that outran its upload event through every Lambda retry | `AlertsTopic` | — |
| `DocumentQueueStalledAlarm` | Oldest queued document older than the threshold **and** nothing left the queue, for 30 min | `AlertsTopic` | `QueueStalledAgeThresholdSeconds` (default `1800`, i.e. 30 min) |
| `QueueProcessorErrorsAlarm` | Any `QueueProcessor` invocation error in 5 min — for this function, a timeout or out-of-memory before its SQS batch finished | `AlertsTopic` | — |
| `WorkflowTrackerDLQAlarm` | Any message in the Workflow Tracker DLQ | `AlertsTopic` | — |
| `StaleOutputPurgeFailedAlarm` | Any output-purge failure within 5 min | `AlertsTopic` | — |
| `AssessmentConfidenceUnavailableAlarm` | `ConfidenceUnavailableThreshold` or more sections left with "no confidence scores" within 15 min, whether the confidence pass failed or never ran — something systemic, not a few awkward documents | `AlertsTopic` | `ConfidenceUnavailableThreshold` (default `10`) |
| `AgentTranscriptMessageDroppedAlarm` | Ten or more agent conversation messages dropped from the stored transcript within 15 min — sustained write contention on one job record, or reads that keep failing. These messages are gone | `AlertsTopic` | — |
| `AgentTranscriptDrainIncompleteAlarm` | Ten or more transcript writes left unfinished within 15 min when the agents that queued them closed. Distinct from the row above: these writes were not cancelled and often complete on the next thaw, so the transcript may be late rather than incomplete | `AlertsTopic` | — |
| `DataMartRollupDLQAlarm` | Any message in the reporting-rollup DLQ | `AlertsTopic` | — |
| `<stack>-malware-threats-found` | Amazon GuardDuty found malware in any uploaded document within 5 min. Created only when `MalwareScanning` is not `DISABLED` | `AlertsTopic` | Threshold is fixed at ≥ 1 — one infected upload is an incident |
| `<stack>-malware-unscannable-documents` | More than four documents refused for want of a scan verdict within 15 min. Created only when `MalwareScanning` is not `DISABLED` | `AlertsTopic` | Threshold is fixed at > 4 |
| `<stack>-malware-verdict-dlq-depth` | Any verdict EventBridge could not deliver after every retry. The document it describes is stuck with nothing having decided it is safe | `AlertsTopic` | Threshold is fixed at > 0 |
| `<stack>-malware-verdicts-unapplied` | More than four verdicts reached the gate and were not applied within 15 min — superseded, or outran their ingest event | `AlertsTopic` | Threshold is fixed at > 4 |
| `<stack>-malware-no-verdicts` | Documents held at the gate with **no** verdict applied for an hour: ingest has stopped. The only signal for GuardDuty not answering at all | `AlertsTopic` | Threshold is fixed at > 0 |
| `<stack>-malware-unapplied-refusal` | A refusing verdict arrived for a document that had already left the gate, so it was processed unscanned. The refusal is applied anyway rather than dismissed as a repeat delivery | `AlertsTopic` | Threshold is fixed at ≥ 1 — one occurrence is one document through the pipeline with nothing having decided it was safe |
| `<stack>-malware-job-finalize-failed` | A refused document belonged to a `/Jobs` batch and the gate could not mark it terminal, or could not hand the finished batch on to be zipped. The batch answers `IN_PROGRESS` indefinitely | `AlertsTopic` | Threshold is fixed at ≥ 1 — the gate swallows this error by design, so the metric is the only signal and one occurrence is one permanently stalled batch |
| `DmnEngineFunctionErrorsAlarm` | Any invocation error of the DMN engine function in 5 min: an unhandled exception, a timeout or out of memory. If retries did not help, the Review Routing step placed its document in the Default queue (or continued after a review), a routing table at a hook point failed its document, and a workflow step failed. In the DMN engine nested stack, which a headless stack does not have | `AlertsTopic` | — |
| `DmnEngineFunctionThrottlesAlarm` | Any throttled invocation of the DMN engine function in 5 min. In the DMN engine nested stack, which a headless stack does not have | `AlertsTopic` | — |
| `BedrockServiceOutageAlarm` | Combined Bedrock error count exceeds the circuit-breaker threshold | `CircuitBreakerTopic` | `CircuitBreakerFailureThreshold` and the `CircuitBreakerTrigger*` toggles |

`AlertsTopic` carries the display name **Workflow Alerts**.
`BedrockServiceOutageAlarm` is created only when the circuit breaker is enabled
and reports to its own topic, since it drives automated back-off rather than
human attention — the circuit-breaker manager Lambda that topic invokes then
publishes a readable notification to `AlertsTopic`, so a breaker trip still
reaches the same recipients.

### Who receives the alerts

A standard deployment creates an **email** subscription on `AlertsTopic` for the
address you passed as the `AdminEmail` parameter — the same address that receives
the temporary Cognito password. Before release 0.6.9 there was no subscription to
`AlertsTopic` — other topics in the solution had one, this one did not: the topic
ARN was emitted as the `SNSAlertsTopicARN` stack output and an
operator was tacitly expected to subscribe by hand, so a default deployment
raised alarms nobody saw ([issue #922](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/922)).

#### Headless deployments: you set up alert delivery

> ⚠️ **A `--headless` deployment creates no subscription on `AlertsTopic`, so
> alarm delivery is a required post-deployment step.** The headless transform
> removes the `AdminEmail` parameter along with the Web UI and Cognito resources,
> and a subscription cannot reference a parameter that does not exist, so the
> subscription is removed with it. The topic and every alarm are still created, and
> `SNSAlertsTopicARN` is still a stack output — what is missing is a recipient.

This is a deliberate decision rather than an oversight, and the reasoning is worth
stating because the alternative looks obviously better until you consider who
deploys this way. Headless is the API-only path: operators using it are automating,
and most of them attach a pager, a chat webhook or an existing operational topic
through their own infrastructure-as-code. An optional `AlertsEmail` parameter on the
variant whose design goal is fewer moving parts would be a parameter most of them
never set, while the ones who do want email are equally well served by one
`aws sns subscribe` call they already have to make for their other topics. What is
**not** acceptable is finding out by missing an alarm, which is why this is called
out here, in
[Headless Deployment](./headless-deployment.md#monitoring--operations) and in
[GovCloud Operations](./govcloud-operations.md#cloudwatch-alarms) rather than left
to be inferred from the template. Tracked and decided in
[issue #984](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/984).

Do it immediately after the stack completes:

```bash
TOPIC_ARN="$(aws cloudformation describe-stacks --stack-name <stack-name> \
    --query "Stacks[0].Outputs[?OutputKey=='SNSAlertsTopicARN'].OutputValue" \
    --output text)"

# Email or a distribution list — starts in PendingConfirmation, see below.
aws sns subscribe --topic-arn "$TOPIC_ARN" \
  --protocol email --notification-endpoint ops-alerts@example.com

# Or an endpoint with no confirmation step and no unsubscribe link in the payload,
# which is the better choice for an automated deployment.
aws sns subscribe --topic-arn "$TOPIC_ARN" \
  --protocol https --notification-endpoint https://example.com/hooks/idp-alerts
```

Then verify with the `list-subscriptions-by-topic` command below. Treat a topic
with zero subscriptions as a failed deployment step: every alarm will publish
successfully and notify nobody, and nothing in the stack, the console or the alarm
history will tell you.

#### You must confirm the subscription before anything is delivered

> ⚠️ **An SNS email subscription starts in `PendingConfirmation` and delivers
> nothing at all until the recipient clicks the confirmation link.** SNS sends a
> *"AWS Notification - Subscription Confirmation"* message to `AdminEmail` when
> the stack is created. Until someone opens it and follows the link, every alarm
> still publishes successfully and every notification is still dropped — which
> looks exactly like the pre-0.6.9 behaviour. A pending confirmation does **not**
> fail or delay the CloudFormation operation, so there is no deployment error to
> notice; the confirmation token is valid for about two days, after which you have
> to re-request one from the SNS console.

Check the status any time:

```bash
aws sns list-subscriptions-by-topic \
  --topic-arn "$(aws cloudformation describe-stacks --stack-name <stack-name> \
      --query "Stacks[0].Outputs[?OutputKey=='SNSAlertsTopicARN'].OutputValue" \
      --output text)" \
  --query 'Subscriptions[].{Protocol:Protocol,Endpoint:Endpoint,Arn:SubscriptionArn}' \
  --output table
```

A `SubscriptionArn` of the literal string `PendingConfirmation` means exactly
that — unconfirmed, delivering nothing. A real ARN means the endpoint is live.

#### Alert a team, not one person

One personal mailbox is a single point of failure for every alert in the
solution. The `AdminEmail` subscription is a floor, not a design: add the
recipients you actually want to the same topic. These are ordinary SNS
subscriptions and are independent of the stack, so adding them does not conflict
with a stack update, and removing the stack removes only the subscription it
created.

There is a second reason beyond the rota. **Every SNS email carries a one-click
unsubscribe link, so any recipient — or anyone the mail is forwarded to — can
remove the subscription without telling you, and nothing in the stack notices.**
Alarms then keep publishing successfully to a topic nobody receives, which is
indistinguishable from having no subscription at all. This is inherent to
`Protocol: email` rather than something this solution introduces, and it is the
strongest argument for the options below: a chat or `https` subscription has no
unsubscribe link in the payload, and a distribution list keeps the SNS endpoint
constant no matter who leaves it. If you rely on email, re-run the
`list-subscriptions-by-topic` check above periodically.

- **A distribution list or ticket queue** — subscribe a group address rather than
  an individual, so the rota changes without a stack update:

  ```bash
  aws sns subscribe --topic-arn <alerts-topic-arn> \
    --protocol email --endpoint idp-oncall@example.com
  ```

  Every email subscription needs its own confirmation click, including this one.

- **Chat** — [AWS Chatbot](https://docs.aws.amazon.com/chatbot/latest/adminguide/getting-started.html)
  subscribes the topic to a Slack channel or Amazon Chime/Microsoft Teams room and
  renders the alarm payload legibly. No confirmation step, and the channel history
  gives you an audit trail that a mailbox does not.

- **Paging** — PagerDuty, Opsgenie and similar accept an SNS `https` subscription
  endpoint, which is confirmed automatically by the receiving service. Use this if
  an alarm needs to wake someone; email will not.

- **An existing operational topic** — if you already centralise alarms, you do not
  have to use `AlertsTopic` as the fan-out point. Subscribe your own topic's
  ingest Lambda/queue to it, or point the alarms at your topic directly by
  editing `AlarmActions` in a template you deploy yourself. A subscriber in
  another account needs `sns:Subscribe` on the topic policy. It does **not** need
  any permission on the stack's KMS key: SNS server-side encryption protects the
  message at rest and SNS decrypts it itself before delivery, so the documented
  key-policy grants are for *publishers* and for the `sns.amazonaws.com` service
  principal, not for subscribers. The KMS requirement that does exist runs the
  other way — if you subscribe an **encrypted SQS queue**, that queue's key
  policy must allow `sns.amazonaws.com` to `kms:GenerateDataKey*` and
  `kms:Decrypt`, otherwise delivery fails silently from SNS's side.

  > ⚠️ Do not grant a foreign account `kms:Decrypt` on the stack's
  > `CustomerManagedEncryptionKey` in order to receive alerts. That one key also
  > encrypts the input, output, working and evaluation buckets, the DynamoDB
  > tables and the queues, so the grant would reach the entire processed-document
  > corpus — an enormous amount of access for an alarm email, and it is not
  > required.

#### `--headless` deployments still start with no subscribers

> ⚠️ A `--headless` deployment strips the `AdminEmail` parameter along with
> Cognito, so it collects no operator address and **creates no subscription at
> all**. It keeps `AlertsTopic` and all fifteen alarms, so a headless stack still has
> the original defect: every alarm publishes successfully and nobody is notified.
> Issue #922 is closed for the standard deployment and remains open for this one.

Subscribing at least one recipient to the `SNSAlertsTopicARN` output is therefore
a required post-deploy step for headless, not an optional improvement:

```bash
aws sns subscribe --topic-arn <alerts-topic-arn> \
  --protocol email --endpoint idp-oncall@example.com
```

Whether the headless variant should gain its own optional alerts-email parameter
is an open deployment-interface question rather than a defect in the transform.

### `WorkflowErrorsAlarm` — the primary failure signal

`ErrorThreshold` defaults to `1`, so this is an **alert on any failed
execution** rather than on a rate. That matches document processing, where each
failed execution is a document that did not get processed; a percentage
threshold would stay silent on a low-volume day when everything failed. Raise
`ErrorThreshold` if you routinely submit documents you expect to fail (malformed
uploads, for instance) and only want to hear about clusters.

Note that this counts *failed executions*. A document that fails in a way the
state machine catches and handles finishes as a **successful** execution, so it
does not appear here — use the **Processing Issues** column in the Web UI and the
Processing Report for those. `ExecutionsTimedOut` is a separate metric, covered by
`WorkflowTimeoutsAlarm` (below); `ExecutionsAborted` is not covered by any alarm.

> ⚠️ **Before release 0.6.7 this alarm never fired.** It was defined against
> `ExecutionsFailedCount`, which is not a metric Step Functions publishes, so it
> received no datapoints and stayed in `INSUFFICIENT_DATA` through real failures
> ([#746](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/746)).
> If you upgrade a stack that has been failing silently, expect notifications to
> start arriving immediately — that is the fix working, not a new problem.

### Pipeline hook failures — every stack, hooks or not

`WorkflowErrorsAlarm` also covers documents failed by the pipeline hooks
dispatcher, and this applies to a stack with no hooks registered too. When a hook
dispatch cannot complete, the workflow checks whether a hook at that point gates;
if that check also cannot run (the dispatcher function throttled, broken by a
deployment, or unable to read the configuration after its retries), the document
fails rather than continuing as though no gate existed, `postprocessing` included,
where the outputs are already written. Such executions fail with the error
`HookFailClosed`, or end in the `PreprocessingHookFailed` state at the first hook
point. To tell these apart from other failures, filter failed executions on that
error or state name; a burst of them across many documents points at the
dispatcher rather than at any document. See
[Optional: pipeline hooks](./feature-platform-developer-guide.md#optional-pipeline-hooks).

### `SlowExecutionsAlarm` — check the threshold against your documents

This compares the **average** execution time over 5 minutes against
`ExecutionTimeThresholdMs`. The 300-second default suits small documents; large
packets, agentic extraction, and summarization all routinely exceed it, so a
deployment that processes those should raise the parameter or the alarm will
report normal operation as a problem. Because it is an average, one slow document
in a busy 5-minute window will not trip it — this is a "the whole pipeline is
slow" signal, not a per-document one.

### Queue alarms

Both alarms above read the **state machine**, so neither can see a document that
never got an execution ([#761](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/761)):
a dead-lettered document emits no `ExecutionsFailed`, and a document still sitting
in the queue emits no `ExecutionTime`. Four alarms cover the queue layer.

#### `DocumentQueueDLQAlarm` and `QueueSenderDLQAlarm`

Both fire on the **first** message, with no threshold to tune, and both also
notify on recovery (`OKActions`) — DLQ depth does not decay on its own, so the
`OK` notification is how you know someone actually drained the queue.
`WorkflowTrackerDLQAlarm` now does the same, so all three DLQ lines on the
**Dead-Letter Queue Depth** widget behave alike.

| Alarm | What a message means | Recovery |
|---|---|---|
| `DocumentQueueDLQAlarm` | The document exhausted `DocumentQueue`'s redrive policy — `maxReceiveCount` 500 against a 60 s visibility timeout, roughly **8 hours** of retries — and never processed. | Read the messages for the object keys, find the cause in the QueueProcessor and state-machine logs, then redrive or re-upload. Redrive needs `kms:Decrypt` on the stack's CMK. |
| `QueueSenderDLQAlarm` | The upload event never reached the queue, so the document never entered the pipeline. With malware scanning on, the message can instead be a GuardDuty verdict that kept arriving before its upload was recorded; that document waits in `MALWARE_SCANNING`. | Read the messages for the S3 keys, check the QueueSender logs, then **re-upload**. See the note below on which state the document is left in — and note that SQS redrive does **not** apply to this queue. |

> **What a `QueueSenderDLQ` message means for the document, precisely.** The
> queue sender writes the tracking record *before* it enqueues
> (`src/lambda/queue_sender/index.py`), so where the invocation died decides what
> you see: a failed **enqueue** leaves a row wedged at `QUEUED` in the Web UI
> forever, while a failed **`create_document`** leaves no record at all. Look for
> the stuck `QUEUED` document first — that is the likelier case in a queue named
> for the sender. Recovery is re-upload either way: `QueueSenderDLQ` is a Lambda
> **async-invoke** DLQ, not the dead-letter queue of another SQS queue, so
> `StartMessageMoveTask` (the console's *Redrive* button) does not apply to it and
> is not offered. `DocumentQueueDLQ` *is* a true SQS DLQ, so redrive does work
> there.

#### `QueueProcessorErrorsAlarm` — a processor that cannot finish its batches

`QueueProcessor` catches every per-message error itself, so an invocation that
ends in a Lambda **error** is one that was killed from outside: it hit its
`Timeout` or ran out of memory before finishing its SQS batch. Nothing else
reports that. The messages it held are redelivered and eventually processed, so
every execution still succeeds, the DLQ stays empty and `DocumentQueueStalledAlarm`
sees a queue that is draining. Before release 0.6.9 this was how a saturated
queue silently multiplied its own work
([#904](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/904)):
the processor ran at the 128 MB default with 50-message batches and a 30 s
timeout, two thirds of its invocations under load timed out, and because Lambda
reports a batch outcome only when the function returns, each timeout handed the
whole batch back to SQS — including messages whose `StartExecution` had already
succeeded. Each redelivery then started another execution, because executions had
no name. One upload was started six times; 4,384 uploads produced 14,727
executions, all billed, with every alarm reading `OK`.

Two changes make a redelivery harmless now, whatever Lambda or SQS do: the
execution name is derived from the SQS message id (`<basename>-<message-id>`),
so a second start of the same message is refused by Step Functions and acked as a
no-op, and each message is deleted the moment its execution exists rather than at
the end of the batch. The processor also runs at 1024 MB with 10-message batches
and a 60 s timeout, so the timeouts themselves should be rare. When this alarm
does fire, compare the function's **Duration** and **Max Memory Used** against
its `Timeout` and `MemorySize`, and check **Throttles**: a processor that cannot
finish 10 messages in 60 s is undersized for the deployment's configuration (a
very large merged configuration is decompressed per message) or is being
throttled. To confirm redelivery rather than duplicate ingest for one document,
count receives of its message in the `QueueProcessor` log group — a single
`messageId` appearing more than once is a redelivery, and since 0.6.9 the same id
is the suffix of the execution name:

```
fields @timestamp, @requestId, @message
| filter @message like /Processing message/ and @message like /<object-key>/
| sort @timestamp asc
```

#### `DocumentQueueStalledAlarm` — why it is not a queue-depth alarm

"Not draining" cannot be alarmed on queue **depth**, because waiting is the
design: the queue processor refuses a message by letting its visibility timeout
lapse while workflow concurrency is saturated.

It cannot be alarmed on message **age** alone either, and that is less obvious.
Because a refused message is never deleted and re-sent,
`ApproximateAgeOfOldestMessage` measures time since the *original* send, so it
climbs monotonically for as long as concurrency stays saturated — a healthy stack
draining a large batch will pass any fixed age threshold.

So the alarm requires **both** conditions in one metric-math expression: the
oldest message is older than `QueueStalledAgeThresholdSeconds` **and** not a
single message was deleted in the period. Deep but draining stays `OK` at any
depth; a wedged consumer fires.

**Why the window is 30 minutes** (six 5-minute periods, where the other alarms
here use one to three). A message leaves `DocumentQueue` only when a workflow
slot frees up, so with concurrency saturated by long-running documents a
*healthy* stack can legitimately delete nothing for as long as its slowest
document takes. A shorter window would page on ordinary large-packet
processing — and an alarm that cries wolf gets muted, which costs more than the
detection latency. Thirty minutes of **zero** dequeues is where "slow" and
"stuck" stop being distinguishable from outside, and it deserves attention
either way: at that point it is either a wedge or a capacity shortfall.

**Expect roughly an hour of detection latency at the defaults**, not 30 minutes:
the age condition has to be met *first* (30 minutes at the default threshold) and
the 30-minute no-progress window then runs on top of it. Lower
`QueueStalledAgeThresholdSeconds` to shorten that, at the cost of firing during
saturation.

**A circuit-breaker pause trips this alarm too, by design.** A processor in the
`OPEN` state pushes a message's visibility out to
`CircuitBreakerRecoveryTimeoutSeconds` *without deleting it*, so age climbs and
deletions stay at zero — both conditions hold. That is not suppressed, because
muting the queue signal for the duration of a Bedrock outage would mute it
exactly when documents pile up. If `BedrockServiceOutageAlarm` is active on the
same topic, this alarm is reporting the same incident and clears on its own when
the breaker closes. Only relevant when the circuit breaker is enabled, which is
not the default.

**A failure to *read* the breaker's state trips it too, and looks nothing like the
pause above.** With `CircuitBreakerEnabled=true`, a transient fault on the state read
refuses admission, which holds messages without deleting them — so both conditions hold
again. The distinguishing signal is that this case emits **no Bedrock error metrics at
all**, so `BedrockServiceOutageAlarm` stays **clear** and the runbook's "if that alarm is
also active, it is the same incident" test does not apply. Check the
`CircuitBreakerCheckFailed` metric with dimension `Classification=TRANSIENT`; the cause is
the ConcurrencyTable, not the processor and not Bedrock. See
[Circuit breaker](circuit-breaker.md#when-the-state-cannot-be-read).

**One reporting caveat.** SQS stops publishing queue metrics for a queue that has
been inactive for about six hours. In the specific case where the consumer is
fully detached *and* no new documents arrive, `FILL(m1, 0)` then yields `0`, the
condition goes false, and the alarm returns to `OK` while the queue is still
stuck. It will have fired first, so the notification is not lost — but do not
read a later `OK` as "resolved" without checking the queue.

**Tuning.** Raise `QueueStalledAgeThresholdSeconds` (default `1800`) if bulk
uploads against a low `MaxConcurrentWorkflows` trip it and you consider that
normal. Because the alarm already requires zero throughput, the threshold is
"how long is too long to wait with no progress whatsoever", not a backlog limit.

**When it fires**, check in this order: the **Workflow Concurrency Counter**
widget (a counter pinned at `MaxConcurrentWorkflows` with nothing running is a
leaked slot — `ConcurrencyCounterDriftAlarm` covers that case), the
circuit-breaker state, whether the QueueProcessor event-source mapping is still
enabled, then QueueProcessor invocations, errors, and throttles. If executions
**are** running and each simply takes longer than 30 minutes, this is a capacity
signal rather than a fault: raise `MaxConcurrentWorkflows`, or raise the
threshold to accept it.

### `WorkflowExecutionTimeoutSeconds` — the execution-level bound

The state machine has a top-level `TimeoutSeconds`, sourced from the
`WorkflowExecutionTimeoutSeconds` parameter (default **21600**, 6 hours). It is the
backstop for anything the per-state guards do not cover — a `Map` branch that
stalls rather than errors, a retry policy whose cumulative backoff runs for hours,
a future state added without its own bound. Without it a Standard workflow's ceiling
is **one year**, during which the execution emits neither `ExecutionsFailed` (so
`WorkflowErrorsAlarm` cannot see it) nor `ExecutionTime` (so `SlowExecutionsAlarm`
cannot either), while holding a workflow-concurrency slot: a stack can lose capacity
with every alarm reading `OK`.

Tripping the bound ends the execution **`TIMED_OUT`**. That is a distinct Step
Functions metric, `ExecutionsTimedOut`, which `WorkflowTimeoutsAlarm` watches (any
occurrence in 5 minutes); the execution-status EventBridge rule already routes
`TIMED_OUT` to the workflow tracker, which releases the concurrency slot and marks the
document `FAILED` with `WorkflowStatus` `TIMED_OUT` (visible in the tracking table and
the Web UI), so a timeout is distinguishable from an ordinary failure. The dashboard's
**Workflow Executions** widget plots timed-out executions alongside failed ones. A
timed-out execution **discards its completed work** (OCR, extraction,
assessment, summarization already done), so the default errs generous.

**How the default was chosen** (measured 2026-09-11 on a production stack, 30 days,
2,253 executions): median execution 0.7 minutes, p90 4.6 minutes, longest
*successful* execution 37 minutes. Every execution longer than an hour — 117 of them —
was a `FAILED` run of 306–308 minutes: a single state's Lambda `Sandbox.Timedout` at
900 seconds retried eight times at 2.5× backoff. A benchmark stack's longest success
was 2.6 minutes. Six hours is therefore about ten times the longest observed success.

That particular storm can no longer happen: every Lambda task state now retries the
timeout codes at most once, so a deterministic timeout fails in about 30 minutes
rather than 5.1 hours (see
[Step Functions Retry Configuration](./configuration.md)). The measurement is kept
here because it is what sized the bound, and because the *transient* ladder is
unchanged — a state throttled through all eight attempts still spends about 2.8
hours in backoff alone.

Be precise about what the default does and does not bound. It does **not** shorten
a state that is still inside its own `Retry` budget: a full transient ladder fails
on its own inside the 6-hour bound, and cutting the bound to 3 hours or less
(`10800`) is a defensible choice for a stack whose largest documents finish well
under an hour. What the default does bound is everything the
per-state guards cannot: a `.waitForTaskToken` callback that never arrives once the
BDA bound is exceeded (see below), a state that hangs without erroring, and a storm
that compounds across two or more states (two consecutive transient ladders are
about 5.6 hours).
Not measured: multi-hundred-page packets under agentic table extraction, which are
the case most likely to approach the bound — if your `ExecutionTime` p99 for
*successful* runs is within a factor of two of the bound, raise it (up to one year,
`31536000`, which effectively disables it).

### `BDACallbackTimeoutSeconds` — why a hung BDA job needs its own bound

This one is a parameter rather than an alarm, but it belongs here because without
it **neither alarm above can see the failure it prevents.**

It must also stay **smaller than `WorkflowExecutionTimeoutSeconds`** (default 2 hours
against 6) to have any effect: if the BDA bound is the larger of the two, the
execution-level bound fires first and the document simply ends `TIMED_OUT`, instead of
the BDA step failing with a catchable `States.Timeout` that the pipeline can record.

In Blueprint mode (`use_aws_blueprints: true`) the `InvokeDataAutomationStep` step uses the Step
Functions `.waitForTaskToken` integration: it blocks until something outside the
state machine returns the token. The return path is
BDA job → EventBridge (`BDAEventRule`) → `BDACompletionFunction` → task token
read from S3 → `SendTaskSuccess`. Any hop can break — a stuck BDA job, a lost
token, a dropped EventBridge delivery, the completion handler erroring before it
responds.

Before release 0.6.7 that step had no `TimeoutSeconds`, so a broken callback left
the execution waiting **indefinitely**, and that is the worst possible shape for
monitoring:

- it never fails, so it emits no `ExecutionsFailed` → `WorkflowErrorsAlarm` is blind;
- it never completes, so it emits no `ExecutionTime` → `SlowExecutionsAlarm` is blind;
- it holds a **workflow-concurrency slot** and its tracking row the whole time.

A stack could therefore lose capacity with every alarm reading `OK`. The step is
now bounded by `BDACallbackTimeoutSeconds` (default **7200**, i.e. 2 hours), and
because the step catches `States.ALL` and routes to the fail state, tripping the
bound produces a genuinely **FAILED** execution — which emits `ExecutionsFailed`,
fires `WorkflowErrorsAlarm`, and lets the workflow tracker release the
concurrency slot and mark the document `FAILED`. A stuck document becomes an
ordinary, visible failure.

**Tuning.** The asymmetry favours a generous value: too high only delays
detection of a job that is already lost, whereas too low fails healthy work and
wastes the BDA spend already incurred. Raise it if you process very large packets
and see `States.Timeout` failures on documents that were progressing normally. A
timeout is deliberately **not** retried — re-invoking would start a second BDA
job, paying twice and risking double-processing, for a callback that may still be
in flight.

**What the failed step says.** When the bound trips, `InvokeDataAutomationStep`
catches `States.Timeout` and runs `DescribeDataAutomationTimeoutStep`, which asks
the job's service for its status and fails with `BlueprintJobTimedOut` naming the
job and what the service reports: still running, or failed with the service's own
error. That text is the step error in **Reports › Processing Flow** on the
document, where an empty `States.Timeout` used to be. It matters because a job can
outlast the bound by seconds: an Amazon Textract Insights job measured at 7,212
seconds reported `InternalServerError` after the 7,200-second default had already
failed the step, and a report arriving after the wait has ended is rejected. The
describe step reads the job's state at that moment, so the reason is kept either
way.

> **Pipeline mode is unaffected.** Those steps are direct Lambda invocations with
> their own function timeouts plus `Retry`/`Catch`, so they cannot hang: a failure
> propagates to `ExecutionsFailed` on its own.

## Setting Up Alerts

For who receives the **built-in** alarms — and the confirmation click that has to
happen before any of them are delivered — see
[Who receives the alerts](#who-receives-the-alerts).

Beyond the built-in alarms you can add your own for metrics specific to your
deployment:

1. **Error Rate Thresholds**: Alert when error rates exceed acceptable levels
2. **Processing Time Anomalies**: Detect unusual latency spikes
3. **Concurrency Limits**: Notify when approaching service limits
4. **Cost Controls**: Alert on unusual model usage patterns

Queue backlog and DLQ depth are already covered by the built-in alarms above, and
a plain "depth > N" alarm on `DocumentQueue` is specifically **not** worth adding
— see [`DocumentQueueStalledAlarm`](#documentqueuestalledalarm--why-it-is-not-a-queue-depth-alarm)
for why depth alone is not a fault signal in this architecture.

Example alarm configuration:

```yaml
ErrorRateAlarm:
  Type: AWS::CloudWatch::Alarm
  Properties:
    AlarmDescription: Alert when error rate exceeds 5%
    MetricName: DocumentProcessingErrors
    Namespace: AWS/Lambda
    Statistic: Sum
    Period: 300
    EvaluationPeriods: 1
    Threshold: 5
    ComparisonOperator: GreaterThanThreshold
    TreatMissingData: notBreaching
    AlarmActions:
      - !Ref AlertSNSTopic
```

## Log Insights Queries

The solution includes predefined CloudWatch Log Insights queries for common analysis tasks:

### Error Analysis

```
filter @message like /ERROR/ or @message like /Exception/
| parse @message "Error: *" as errorMessage
| stats count(*) as errorCount by errorMessage
| sort by errorCount desc
| limit 10
```

### Processing Time Analysis

```
filter @message like /Processing complete/
| parse @message "Processing complete in * ms" as processingTime
| stats avg(processingTime) as avgTime, min(processingTime) as minTime, max(processingTime) as maxTime by bin(30m)
| sort by avgTime desc
```

### Document Volume Tracking

```
filter @message like /Document received/
| stats count(*) as documentCount by bin(1h)
| sort by bin(1h) asc
```

## Metric Dimensions

Key metrics are available with these dimensions:

- **DocumentType**: Break down metrics by document class
- **ProcessingPattern**: Compare metrics across different patterns
- **PageCount**: Analyze performance based on document complexity
- **Region**: Track regional performance differences

## Performance Benchmarks

The dashboard includes performance benchmark comparisons:

- **Current vs. Historical Performance**: Compare current metrics against previous periods
- **Pattern Comparison**: Side-by-side comparison of different processing patterns
- **Model Performance**: Comparison of different Bedrock models for similar tasks

## Operational Monitoring

The solution provides operational metrics for infrastructure health:

- **Lambda Concurrency**: Track function concurrency usage
- **Throttling Events**: Monitor service limits and throttling
- **DynamoDB Capacity**: Track consumed read/write capacity units
- **S3 Request Rates**: Monitor bucket operation rates and latency
- **Step Functions Execution Metrics**: Track state transitions and execution counts

## Cost Monitoring

Monitor resource usage and costs:

- **Bedrock Model Tokens**: Track token usage by model and operation
- **Lambda Execution Time**: Monitor function duration and memory usage
- **S3 Storage**: Track storage growth over time
- **Data Transfer**: Monitor network costs between services

### `DocumentEstimatedCost` — the one cost signal the stack emits itself

`DocumentEstimatedCost`, and its companion `UnpricedMeteringRows`, are emitted
per completed document into the stack's own metric namespace, carrying the cost
already written to that document's metering rows. `Sum` over a period is spend in
that period, which is the shape a spend alarm wants; `Average` is cost per
document. Neither metric carries dimensions, for a reason worth reading before
adding one.

**It reports and does not enforce.** Nothing throttles, queues or stops
processing when spend rises, and the stack creates no spend alarm and no budget —
both are yours to set up. The dimension reasoning, how to scope a budget (which
is less obvious than it looks) and a method for choosing its amount are in
[Cost Considerations](cost-calculator.md#documentestimatedcost--a-cloudwatch-metric-you-can-alarm-on).

## Custom Dashboard Creation

You can create custom dashboards focused on specific aspects:

1. Open the CloudWatch console
2. Go to Dashboards and select "Create dashboard"
3. Add widgets using metrics from the "GenAIIDP" namespace
4. Organize widgets logically by processing stage or metric type

## Exporting Metrics

To export metrics for external analysis:

1. Use CloudWatch Metric Streams to send metrics to:
   - Amazon Kinesis Data Firehose
   - Third-party monitoring tools
   - Custom analytics solutions

2. Configure the stream with:
   - Metrics namespace filters
   - Output format (JSON or OpenTelemetry)
   - Destination configuration
