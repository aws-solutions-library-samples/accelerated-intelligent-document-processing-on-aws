---
title: "Troubleshooting Guide"
description: "Troubleshooting and performance guides"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Troubleshooting Guide

This guide provides solutions for common issues and optimization techniques for the GenAIIDP solution.

## AI-Powered Error Analysis

For automated troubleshooting, use the **Error Analyzer** tool:

- **What it is**: AI-powered agent that automatically diagnoses document processing failures
- **When to use**: Document-specific failures, system-wide error patterns, performance issues
- **How to access**: Web UI → open the failed document → **Troubleshoot** in the document page's action bar (Admin, Author and Viewer roles); reopening it on the same document shows the last result, and **Run again** starts a new analysis
- **Documentation**: See [Error Analyzer](error-analyzer.md) for complete guide

**Quick Start**:

```
# Document-specific analysis
Query: "document: filename.pdf"

# System-wide analysis
Query: "Show recent processing errors"
```

The Error Analyzer automatically:

- Searches CloudWatch Logs across all Lambda functions
- Correlates errors with DynamoDB tracking data
- Identifies root causes with AI reasoning
- Provides actionable recommendations

For issues not covered by the Error Analyzer, use the manual troubleshooting steps below.

---

## Common Issues and Resolutions

### Document Processing Failures

| Issue                              | Resolution                                                                                                                           |
| ---------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| **Workflow execution fails**       | Check CloudWatch logs for specific error messages. Look in the Step Functions execution history to identify which step failed.       |
| **PDF document not processing**    | Verify the PDF is not password protected or encrypted. Ensure it's not corrupted by opening it in another application.               |
| **OCR fails on document**          | Check if the document is scanned at sufficient quality. Verify the document doesn't exceed size limits (typically 5MB for Textract). |
| **Classification returns "other"** | Review document class definitions. Consider adding more detailed class descriptions or adding few-shot examples.                     |
| **Extraction missing fields**      | Review attribute descriptions and prompt engineering. Check if fields are present but in an unusual format or location.              |

**The execution fails with `HookFailClosed`, or ends in `PreprocessingHookFailed`,
on a stack where you registered no hooks.** The pipeline hooks dispatcher runs at every
hook point on every stack. When it cannot complete and the workflow then cannot
confirm that no hook at that point gates the document (the dispatcher throttled,
broken by a deployment, or unable to read the configuration after its retries), the
document fails rather than continuing unchecked. Look at the failed hook state's
`TaskFailed` event in the execution history for the underlying error, and at the
dispatcher's log group (`/<StackName>/lambda/PipelineHooksDispatcherFunction`). Many
documents failing this way at once points at the dispatcher itself, not at the
documents. See [Pipeline hook failures](./monitoring.md#pipeline-hook-failures--every-stack-hooks-or-not).

**The execution fails with `ProcessSectionsFailed` or
`ValidatePolicyRulesBySectionFailed`.** A section of a document of more than 30
sections failed. A document that large runs its section loops as Distributed Maps,
each section a child execution, so the section's own error is recorded on that child
rather than on the document's execution. The web UI's flow view and the Error Analyzer
read the failed child and show its failing step and error. In the Step Functions
console:

1. Open the **Map Run** from the `ProcessSectionsDistributed` (or
   `ValidatePolicyRulesBySectionDistributed`) entry in the document's execution
   history.
2. Open the failed child execution from the Map Run's execution list. Its history
   holds the failing step and its error; the step names there carry the word `Child`
   (`ChildExtractionStep`, `PostChildExtractionHook`). A `HookFatalError` is a
   `postExtraction` hook with `onError: fail`; `ExtractionShardMapFailed` (raised at
   the `ChildExtractionShardMapFailed` state) is the shard case below.

**The execution fails with `ExtractionShardMapFailed` (or, before 0.6.10, a bare
`States.ExceedToleratedFailureThreshold`) and the document has zero rows extracted.**
For a document of more than 30 sections it is the section's child execution that fails,
with the same `ExtractionShardMapFailed` error at its `ChildExtractionShardMapFailed`
state, and the document fails with
`ProcessSectionsFailed` (above).
That comes from `ExtractionShardMap`, the Distributed Map that runs advanced (agentic)
extraction one shard per Lambda invocation. It tolerates no shard failures by design,
so it fails whenever any shard fails — including when its siblings succeeded. The
`ExtractionShardMapFailed` cause names the section and carries the Map's error output;
two further steps identify the shard and the reason:

1. Open the **Map Run** from the `ExtractionShardMap` entry in the execution history,
   or from `ChildExtractionShardMap` in the section's child execution history for a
   large document. A Distributed Map records each iteration's failure there, not on
   the execution that holds it, so this is where the failing shard's own error is.
2. If that shard reports `Sandbox.Timedout`, the invocation was killed at its
   900-second ceiling. Check its log for a `ReadTimeoutError` /
   `EventLoopException` followed by silence up to the timeout: that pattern is a
   stalled Bedrock request that consumed the rest of the invocation. A shard whose
   agent was still generating near the ceiling instead stops itself with
   `AgentDeadlineExceeded`, which Step Functions retries as `TransientError`; many of
   those on one shard mean its agent runs too long for one invocation, and fewer
   pages per shard (`extraction.agentic.max_pages_per_shard`) is the remedy.

Shards persist their results to S3 as they finish and the Map is retried once, so a
single transient shard failure re-runs only the incomplete shards and keeps the
completed ones. A stall long enough to consume the whole invocation defeats that,
because Step Functions classifies a Lambda timeout as deterministic and retries it
once at most. The per-invocation time budget that keeps a stall recoverable — the
Bedrock read timeout, the retry backoff allowance and the function timeout — is in
[configuration.md](configuration.md#sharded-extraction-the-shard-map-and-the-budget-inside-one-shard).
The load-sensitive case is a long-running configuration: advanced extraction with
**integrated** confidence does extraction and confidence scoring in one inference, so
its exposure to a stall is several times that of **separate** confidence over the same
document. `separate` confidence in advanced mode is not exempt for a different reason —
it runs a second, non-streamed Bedrock call inside the same shard invocation, which is
the largest single stall the invocation has to absorb.

### Confidence (Assessment) Failures

Confidence scoring runs as its own step after extraction. Two failure shapes have
distinct symptoms and distinct fixes.

**The confidence model truncates its response at every batch size, down to a single
row.** No batch size can fit that row, so shrinking cannot converge. The ladder now
stops as soon as a **single-row** call truncates and reports
`assessment_row_too_large` (error severity) on the section, naming the confidence
model, its output-token cap, the list field and class, and the offending row's
approximate serialized size. Look for that issue in the section's **Status** column
or **Processing Report** tab. Before this, the section reported the generic
`assessment_incomplete`, which points at `list_batch_size` — the one setting that
cannot help here.

The known trigger is a class marked `x-aws-idp-multi-instance: true` whose instance
carries a long inner list — a 100-row bank statement, for example. The wrapper makes
the *instance* array the outer list, so one row of that list is a whole
instance. The batch sizer counts that row by every confidence leaf it emits, inner
rows included (its log line reports `leaves/row=`), so the first pass is sized for
it — but no batch is smaller than one instance, so ⚠️ **an instance whose own
confidence output exceeds the model's cap still cannot be fully assessed on that
model** ([#894](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/894));
what it gets is an actionable message naming the real cause.

⚠️ If your symptom is instead **the document stuck in `ASSESSING` with the Assessment
Lambda hitting its 900-second limit and `Sandbox.Timedout` retried three times**,
the guard above is not what addresses it. **Every dispatch in the confidence pass
consults the remaining invocation time (#1488):** per batch in the sequential loop,
before the cache-warming batch, and before each wave of the concurrent fan-out,
alongside the recovery ladder's own per-chunk check (#958). A dispatch the
remaining time cannot hold is refused rather than started, so a 1,200-row list —
roughly 48 model calls at the shipped 25-row ceiling — now stops at the last batch
that fits instead of running into the wall. That matters because **a Lambda killed
on the wall clock raises no Python exception**, so the degrade path that exists for
a failed confidence pass never ran and Step Functions discarded a document whose
extraction had already succeeded and been persisted.

When a stop leaves rows unscored the section reports `assessment_incomplete`
(error) with the time budget named in its message, and the unscored rows carry a
per-row reason naming the time budget too — **not**
`assessment_deadline_reached`, which is reserved for the case where recovery was
cut short and every row ended up scored anyway. `deadline_reached` is also set in
`metadata.assessment_batch_split_stats`, whose `batch_count` there counts the
batches that were dispatched. Only a trailing suffix of batches is ever skipped,
never one in the middle. The remedies the message names are more Assessment
function time, a higher `extraction.agentic.max_concurrent_batches` so the same
rows cost fewer waves, or smaller sections; *lowering*
`extraction.confidence.list_batch_size` makes a stop **more** likely, because it
buys smaller calls by making more of them.

Two things that will still produce this symptom. **An out-of-memory kill is
equally exception-free** — read the kill reason in the function's log
(`Runtime.OutOfMemory`) rather than assuming the wall clock. Each concurrent batch
of the confidence pass carries every page image of the section, and measured
offline each one in flight costs about three times its serialised request, so
memory grows with `extraction.agentic.max_concurrent_batches`; lowering that setting
is the remedy for a section with many large page images. A throttled or timed-out
retry no longer keeps a copy of the request it replaces (#1678), and neither does a
timed-out retry of the agentic extraction call (#1706). Before that,
measured offline on a 17-page section with the default ten batches, peak memory went
from about 1.0 GB with no retries to 3.1 GB with six throttled attempts per call or
two timed-out ones, and to 7.1 GB with six timed-out ones, past the Assessment
function's 4,096 MB. And the multi-instance
shape #894 reports is a different route: each outer row is a whole instance, so the
pass makes *few* big calls rather than many small ones, which is not the shape
#1488 bounds, and one instance whose output exceeds the cap cannot be split. For
that class, either point it at a large-output-cap confidence model
(`extraction.confidence.escalation_model`, or the per-class
`x-aws-idp-confidence-escalation-model`), or restructure so the long list is its own
class rather than a field inside a multi-instance instance; attach your Assessment
Lambda log (the per-call timings and `stopReason` lines) to #894.

**`ValidationException: Input is too long for requested model.` from the Assessment
step.** This is deterministic — retrying sends the identical oversized request — and
it used to fail the whole document, discarding extraction that had already completed
and been paid for. The step now **degrades** instead: the extracted data is
returned, the document succeeds, and the missing confidence is recorded as an
error-severity `assessment_failed_confidence_unavailable` issue on the section.
Because that section has no confidence values, HITL confidence routing and the UI
threshold signals do not apply to it — the processing issue is the signal. Find it in
the **Status** column of the Sections panel and in the section's Processing Report
tab, whose Confidence stage then reads *no confidence scores*. Writing it into the
report is best effort; if that write fails, the Status column still has it. A reply Amazon
Bedrock's content filter withheld degrades the section the same way, and the issue's
message says so; so does a reply Bedrock ended with the stop reason
`content_filtered` or `guardrail_intervened` instead of raising an error. Transient
failures (throttling, read timeouts) are unaffected and still retry. To get
confidence back, reduce the confidence request's size: `geometry.mode: ocr_only`,
a lower `extraction.confidence.list_batch_size`, or Advanced (agentic) extraction,
which shards the confidence pass. Automatically re-batching an oversized confidence
input so the pass succeeds rather than degrades remains open as part of
[#901](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/901).

**The Assessment step runs out of time on a large section.** The confidence pass for
a section with a very long list can take longer than the Assessment function's
900 s. The document still succeeds with its extraction. When the pass stopped
dispatching in time, the scores it made are kept and the unscored rows are reported
as `assessment_incomplete`. When it could not finish at all, the section gets
`assessment_failed_confidence_unavailable` with a root cause of `AssessmentTimedOut`
and no confidence scores, and the step is not retried, because a retry would take
as long. To get confidence back, use a faster confidence model, raise
`extraction.agentic.max_concurrent_batches` so more confidence batches run at once,
or split the section. The confidence-model usage of a pass that did not finish is not
included in the document's cost figures.

**The same issue with a decision model.** With `extraction.confidence.method:
decision_model`, `assessment_failed_confidence_unavailable` records a call the
decision model refused or could not answer. A refusal is not retried, and the
issue's root cause names the refused pages. The decision model reads one page per
request in every input mode, and a page's text is cut to fit
`extraction.confidence.decision_model.max_input_tokens` (text past the cut is never
read). A refusal for length means that estimate fell short on that page: lower
`max_input_tokens`, or set `input` to `images`. A root cause that begins **Not sent**
means the opposite: the question and image filled the limit and left no room for
the page's text, so raise `max_input_tokens` or shorten the field descriptions. A
root cause from `DecisionModelUnavailable` means the call did not complete: check
the function ARN, the invoke permission and the function's logs. See
[Decision models](./decision-models.md#text-longer-than-the-window).

**`assessment_skipped_confidence_unavailable` on a section.** The sibling of the
issue above, and it means something different: the confidence model was never
called, because the section carried nothing to assess — no extraction result was
written for it, it lists no page IDs, its extraction result has an empty
`inference_result`, or none of the pages it lists are present in the document. The
consequence for the section is the same (no confidence
values, so no HITL confidence routing and no UI threshold signals), but the
confidence model and its context window are not the place to look. The issue's
`root_cause` names what was missing and which stage to check: **Extraction** for a
missing or empty result, **Classification** for a section with no pages or with
pages the document does not contain, and **configuration** for a section whose
class the configuration no longer defines. Unlike the
issue above it is written to the section record only, so look in the **Status**
column of the Sections panel rather than the Processing Report tab.

Two cases deliberately report **nothing**, because they are ordinary outcomes and
an indicator that appears on most documents is one nobody reads: a class in
configuration that declares **no attributes to extract**, and a section
classification could not classify at all. Extraction skips the model for both and
flags its stub `skipped_due_to_empty_attributes`, recording which in
`metadata.empty_schema_reason`. The second covers a blank page, a page whose
classification failed, and a deployment with no document types configured — the
**classification** stage reports those instead (`classification_failed`,
`classification_page_no_content`, `classification_invalid_class_fallback`), which is
where the remedy is.

**`extraction_class_not_configured` on a section.** The section's class does not
exist in the configuration the document was processed under, so there was no schema
to extract against and the section holds no data. Three causes: a class renamed or
deleted while documents were in flight; an old document reprocessed under a
configuration that no longer defines its class; or the classifier returned a class
outside the configured vocabulary with `enforceValidClasses: false`, which
stores the model's class verbatim. That setting lives inside the `validation`
block of each call that assigns a class —
`classification.combined.llm.validation.enforceValidClasses` and
`classification.split_then_classify.section_classification.llm.validation.enforceValidClasses`
— and there is no `classification.enforceValidClasses`. With enforcement on (the
default), page and packet granularity and split-then-classify section classification all
re-prompt and then assign `fallback_class` instead. Add the class to the configuration, reclassify the document
under the current one, or turn enforcement on. The same section also carries
`assessment_skipped_confidence_unavailable`, because it has no confidence scores
either — so with enforcement off these arrive at a rate set by model output rather
than by configuration edits, and
[`ConfidenceUnavailableThreshold`](./monitoring.md#confidence-assessment-degraded)
is what you tune if the alarm is too sensitive for your corpus.

**`assessment_pages_missing` on a section (warning).** Some of the section's pages
are absent from the document, so confidence for values appearing on them was
assessed without their page text or image. The section does have confidence scores
— they are just less reliable for those values — so this publishes no metric. The
extracted values are unchanged. Check the Classification step's section boundaries
and the OCR step's page list; when *every* page is absent the section is skipped
outright and reported as unscored instead.

**`assessment_ocr_confidence_unavailable` on a section (warning).** The confidence
prompt asks for OCR confidence (`{OCR_TEXT_CONFIDENCE}`), and for the pages named
in the issue no `textConfidence.json` could be read (the Assessment function cannot
regenerate it from the raw OCR output, because it does not install the OCR step's
dependencies), so their values were scored without OCR confidence and the scores may be
higher than the evidence supports. The extracted values are unchanged, and the
issue does not by itself send the document to review, so check those values before
relying on their confidence. Confirm the OCR step's `textConfidence.json` exists
under the page's output prefix, then reprocess from Assessment.

**`classification_failed`, `classification_page_no_content` or
`classification_invalid_class_fallback` on a section.** Classification could not
produce a usable class for one or more of the section's pages, so those pages have
no extraction schema and nothing was extracted from them. Under
`sectionSplitting: disabled`, or when the document's name matched a class's name
regex, such a page is usually given its section's class and extracted with the
section instead, and the issue's message then names that class. The codes and their
remedies are tabulated in
[Classification](./classification.md#pages-classification-could-not-classify).
Briefly: `classification_failed` is an error worth investigating. On a stack
deployed from this repository it comes from three cases, and its root cause says
which: a page's text or image could not be read, or a page artifact is missing (the
document also fails); a split-then-classify section classification call failed (the
document also fails); or Amazon Bedrock's content filter withheld the
classification model's reply for a page or a split-then-classify section, in which
case that page or section is `unclassified` and the rest of the document completes.
Any other Bedrock failure on the page-level path propagates and fails the document
instead. Otherwise it comes from the classification service's SageMaker path, which
runs only when a library caller constructs `ClassificationService` with
`backend="sagemaker"` and an endpoint name against an endpoint you host yourself;
the remedy is then about that endpoint — check its health, the model access and the
quota, alongside the ClassificationFunction log group. `classification_page_no_content` is a
warning meaning the page had **neither** usable OCR text **nor** a loadable page
image; a blank page normally still has an image, so this points at missing page
artifacts rather than at an empty page, and the OCR step is the place to look.
`classification_invalid_class_fallback` is a warning meaning the model's prediction
was outside the configured vocabulary and was coerced to `fallback_class` —
that is where a page the classifier cannot place ends up, so it is the one of the
three you are most likely to see. All three are recorded at combined page
granularity, and split-then-classify records `classification_failed` and
`classification_invalid_class_fallback` for a section; packet granularity with the
combined strategy still re-prompts and assigns `fallback_class`, but records no issue
for it.

**Some rows scored, most not, and nothing complained.** Sections whose scored rows
fall materially short of the extracted rows now emit
`assessment_coverage_incomplete` — a warning at 5% of rows unscored or more, or at
10 or more unscored rows in absolute terms, whichever comes first (a proportion alone
leaves a silent band that grows with the document: 39 rows at 800, 159 at 3,200), an
error at 25% or more **and** at least 10 unscored rows (a proportion alone would make
one unscored row in a four-row list an error) — carrying the expected/scored/unscored
counts and a per-field breakdown.

The extracted values themselves are unaffected, and **which of the two warning rungs
spoke decides how to read it.** The message says which. One that opens *"Only N of M
extracted list row(s) (X%) carry a confidence score"* is the 5% fraction, and means
"do not trust this section's confidence surface as a whole". One that opens with the
**unscored row count** — *"N of M extracted list row(s) carry no confidence score …
that is only X% of the section"* — is the absolute rung on a shortfall under 5%: the
section's confidence surface is still broadly intact, and what needs attention is
those N rows specifically, so read the per-field breakdown and check them
individually rather than discounting the section. A message opening *"None of the M"*
is the error case, where the section has no confidence surface at all. It is
suppressed when the self-healing ladder already reported an error for the same
section (`assessment_incomplete`, `assessment_row_too_large`,
`assessment_schema_mismatch`), because that issue describes the same unscored rows
with a cause attached.

Two things to know before treating this as a data problem. A row counts as unscored
when **any** confidence value inside it is missing, so one unfilled cell marks the
whole row — and because 5% of a short list is less than one row, a single such row
fires the warning on any section totalling 20 list rows or fewer. On a long table
the rung means what it says; on a short one, read the per-field breakdown and the
`unscored_rows` count before concluding anything. The counts you need are in the
issue's `details`: `expected_rows`, `scored_rows`, `unscored_rows`,
`unscored_rows_by_field`, and the two rounded ratios `scored_fraction` /
`unscored_fraction`. The ratios are for reading; the rung itself is decided on the
exact integer division, so a `details` value of `0.05` is not by itself proof the
warning threshold was met.

**A field shows a value with no confidence and no bounding box.** The confidence
model can return well-formed JSON that simply omits some of the fields it was asked
about — a small model answering about a ten-field form may come back carrying only
the first three keys. This is not a truncation, so none of the batch-splitting
machinery above applies and nothing in the response looks wrong. Because one
per-field object carries confidence, threshold and geometry together, all three go
missing at once: the value is extracted and correct, but it has no score, so no
threshold can be breached, no confidence alert is raised, it never reaches HITL
review, and the viewer cannot draw a box for it.

The pipeline now re-asks for exactly those fields with a second, narrower call, and
whatever that does not recover is reported as `assessment_fields_unscored` — a
**warning** naming the fields, or an **error** when no populated field in the
section carries a score at all. `details` gives `unscored_fields`,
`populated_fields` and `scored_fields`, and the recovery itself is visible in the
section's `assessment_batch_split_stats` as `scalar_retry_calls`,
`fields_recovered_by_retry` and `unrecoverable_fields`.

Two things worth knowing. Fields whose extracted value is empty are **not**
counted — they need no confidence, so a sparsely-populated form does not report a
shortfall for them. And this issue is deliberately *not* suppressed by a
`assessment_incomplete` on the same section: that one is about unscored list
**rows**, these are different values, so seeing both is two findings rather than one
counted twice. If `unrecoverable_fields` is persistently non-zero, the durable fix
is a stronger confidence model — `assessment.model` — since the cause is a model
answering short rather than a budget it ran out of.

### Web UI Access Issues

| Issue                                | Resolution                                                                                                            |
| ------------------------------------ | --------------------------------------------------------------------------------------------------------------------- |
| **Cannot login to Web UI**           | Verify Cognito user status and permissions in AWS Console. Check email for temporary credentials if first-time login. |
| **Web UI loads but shows errors**    | Check browser console for specific error messages. Verify API endpoints are accessible.                               |
| **Cannot see document history**      | Check the dispatcher Lambda's CloudWatch Logs for the failing operation. A 403 means a resolver group check rejected your role (see [rbac.md](./rbac.md)); a 401 means the Cognito token was rejected.  |
| **Configuration changes not saving** | Check browser console for validation errors. Verify that the configuration Lambda function has correct permissions.   |

### Model and Service Issues

| Issue                         | Resolution                                                                                                                                  |
| ----------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| **Bedrock model throttling**  | Check CloudWatch metrics for throttling events. Consider increasing MaxConcurrentWorkflows parameter or requesting service quota increases. |
| **SageMaker endpoint errors** | Verify endpoint status in SageMaker console. Check endpoint logs for specific error messages.                                               |
| **Slow document processing**  | Monitor CloudWatch metrics to identify bottlenecks. Consider optimizing model selection or increasing concurrency limits.                   |

### Infrastructure Issues

| Issue                          | Resolution                                                                                                            |
| ------------------------------ | --------------------------------------------------------------------------------------------------------------------- |
| **Lambda function timeouts**   | Increase function timeout or memory allocation. Consider breaking processing into smaller chunks.                     |
| **DynamoDB capacity exceeded** | Check CloudWatch metrics for throttling. Consider increasing provisioned capacity or switching to on-demand capacity. |
| **DynamoDB config upload fails: "Item size has exceeded the maximum allowed size"** | This error occurred in versions prior to the compression fix when configurations had ~45+ document classes, exceeding DynamoDB's 400KB item limit. **Solution**: Upgrade to the latest version, which gzip-compresses configuration data (supporting 3,000+ classes). Existing configs auto-migrate on next write. See [GitHub Issue #200](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/200). |
| **Test Studio "Run Test" fails: "An error occurred (ValidationException) when calling the PutItem operation: Item size has exceeded the maximum allowed size"** | In versions before the fix, the test runner copied the selected configuration profile inline onto the run's DynamoDB record, uncompressed. The Configuration page accepted profiles past ~390KB of JSON (it compresses them), so a large profile saved fine and then failed every test run at submit. **Solution**: Upgrade to a version where runs store the captured configuration compressed. On an affected version, reduce the profile below ~390KB of JSON (fewer classes, shorter prompts or attribute descriptions, or split classes across profiles); export the profile from the Configuration page to check its size. |
| **S3 permission errors**       | Verify bucket policies and IAM role permissions. Check for cross-account access issues.                               |
| **Stack update fails with `iam:UpdateAssumeRolePolicy` AccessDenied on `CognitoAuthorizedRole`, then wedges in `UPDATE_ROLLBACK_FAILED`** | Affects upgrades from before v0.6.2 to v0.6.2–v0.6.4 when deploying with a CloudFormation service role (or permissions boundary) that lacks `iam:UpdateAssumeRolePolicy`. The rollback needs the same permission, so the stack cannot self-recover. **Recover:** `aws cloudformation continue-update-rollback --stack-name <StackName> --resources-to-skip <StackName>-CognitoAuthorizedRole`, then upgrade to a release that includes the fix (the GovCloud principals are now gated on the partition, so commercial deployments no longer change this trust policy). If you use your own service role, also grant `iam:UpdateAssumeRolePolicy` — see [iam-roles/cloudformation-management/README.md](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/iam-roles/cloudformation-management/README.md) and [GitHub Issue #632](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/632). |

### Agent Processing Issues

| Issue                                     | Resolution                                                                                                                                                                       |
| ----------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Agent query shows "processing failed"** | Check CloudWatch logs for the Agent Processing Lambda function (`{StackName}-AgentProcessorFunction-*`). Look for specific error messages, timeout issues, or permission errors. |
| **External MCP agent not appearing**      | Verify the External MCP Agents secret is properly configured with valid JSON array format. Check CloudWatch logs for agent registration errors.                                  |
| **Agent responses are incomplete**        | Check CloudWatch logs for token limits, model throttling, or timeout issues in the Agent Processing function.                                                                    |

## Performance Considerations

### Resource Sizing

Optimize performance through proper resource sizing:

- **Lambda Memory**: Scale based on document complexity
  - OCR Function: 1024-2048 MB recommended
  - Classification/Extraction: 512-1024 MB for text-only, 1024-2048 MB for image-based processing
- **Timeouts**: Configure appropriate timeouts
  - Step Functions: 5-15 minutes for standard documents
  - Lambda functions: 1-3 minutes for individual processing steps
  - SQS visibility timeout: 5-6x Lambda function timeout

- **Concurrency Settings**
  - Set `MaxConcurrentWorkflows` parameter based on expected volume
  - Consider Lambda reserved concurrency for critical functions
  - Monitor and adjust based on actual usage patterns

### Performance Optimization Tips

1. **Document Size and Quality**
   - Optimize input document size (600-1200 DPI recommended for scans)
   - Reduce file size when possible without losing quality
   - Consider preprocessing large documents to split them

2. **Model Selection**
   - Balance accuracy vs. speed based on use case requirements
   - Test different models with representative documents
   - Consider smaller models for simple documents, larger models for complex extraction

3. **Batch Processing**
   - For high volumes, stagger document uploads
   - Use the load simulation scripts to test capacity
   - Monitor queue depth and processing latency

## Review Management

### Dead Letter Queue (DLQ) Processing

If messages end up in a Dead Letter Queue:

1. Review the messages in the DLQ using the AWS Console
2. Check CloudWatch Logs for corresponding errors
3. Fix the underlying issue (permission, configuration, etc.)
4. Use the AWS SDK or Console to move messages back to the main queue:

```python
import boto3

sqs = boto3.client('sqs')

# Get messages from DLQ
response = sqs.receive_message(
    QueueUrl='dlq-url',
    MaxNumberOfMessages=10,
    VisibilityTimeout=30
)

# Move to main queue
for message in response.get('Messages', []):
    sqs.send_message(
        QueueUrl='main-queue-url',
        MessageBody=message['Body']
    )

    # Delete from DLQ
    sqs.delete_message(
        QueueUrl='dlq-url',
        ReceiptHandle=message['ReceiptHandle']
    )
```

### Stopping Runaway Workflows

If too many workflows are running and need to be stopped:

1. Use the provided script to stop workflows:

```bash
./scripts/stop_workflows.sh <stack-name> <pattern-name>
```

2. Purge the SQS queue if needed:
   - Navigate to SQS in the AWS Console
   - Select the queue
   - Choose "Purge" from the Actions menu

### Documents Processed More Than Once

**Symptom:** a document uploaded once shows several entries in the Web UI's
**Version History** that differ only in the execution that produced them, all
with the same queued time, and `AWS/States ExecutionsStarted` for the workflow is
higher than the number of documents you uploaded. Every extra execution was
billed for Bedrock, Textract and Lambda.

**Cause (fixed in 0.6.9,
[#904](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/904)):**
under a saturated queue the `QueueProcessor` Lambda timed out mid-batch. Lambda
then reported nothing to SQS, so the whole batch was redelivered — including
messages whose workflow had already started — and each redelivery started a new,
randomly named execution. Since 0.6.9 the execution is named after the SQS
message (`<basename>-<message-id>`), so a redelivered message is refused by Step
Functions and acked without a second execution, and each message is deleted as
soon as its execution exists. `QueueProcessorErrorsAlarm` now reports the
timeouts themselves; see [Monitoring](monitoring.md#queueprocessorerrorsalarm--a-processor-that-cannot-finish-its-batches).

**To confirm it on a stack you have not yet upgraded**, pick one affected
document and count how often its SQS message was received:

```
fields @timestamp, @requestId, @message
| filter @message like /Processing message/ and @message like /<object-key>/
| sort @timestamp asc
```

One `messageId` appearing many times is redelivery, not duplicate ingest. Check
the same log group for invocations ending in `Status: timeout`. Upgrading is the
fix; if you cannot yet, raising the function's `MemorySize` and lowering the
event source mapping's `BatchSize` reduce how often a batch fails to finish.

## Security Issues

### WAF Blocking Access

If the WAF is blocking legitimate access:

1. Check the `WAFAllowedIPv4Ranges` parameter value
2. Update with correct CIDR blocks for allowed IP ranges
3. Remember Lambda functions have automatic access regardless of WAF settings

### Authentication Issues

For Cognito authentication problems:

1. Verify user exists in Cognito User Pool
2. Check user attributes (email verified, status)
3. Reset user password if needed
4. Review identity pool configuration
5. Check browser console for specific authentication errors

## Model-Specific Troubleshooting

### Bedrock

- **Throttling**: Request quota increases or reduce concurrency
- **Content Filtering**: Review guardrail configuration if content is being filtered unexpectedly
- **Prompt Issues**: Test prompts directly in Bedrock console or notebook
- **Region Availability**: Verify model availability in your region

### SageMaker

- **Endpoint Cold Start**: Consider using provisioned concurrency
- **GPU Utilization**: Monitor utilization and adjust instance type if needed
- **Memory Errors**: Check inference logs for out-of-memory errors
- **Model Loading Errors**: Verify model artifacts are correct

## Advanced Troubleshooting

### End-to-End Tracing

Use X-Ray tracing for advanced diagnostics:

1. Deploy with `EnableXRayTracing=true` (the default). It controls the Lambda
   functions and both state machines together; set it to `false` to turn tracing
   off across the stack.
2. View service map in X-Ray console
3. Analyze trace details for latency and error hotspots

The document-processing Lambdas annotate their segments with `document_id` and
`processing_stage`, so a filter expression like
`annotation.document_id = "<id>"` narrows the console to one document.

### Log Correlation

Trace document processing across systems:

1. Extract correlation ID from log entries
2. Search across log groups using CloudWatch Insights:

```
fields @timestamp, @message
| filter @message like "correlation-id-here"
| sort @timestamp asc
```

### Performance Testing

Test system capacity and identify bottlenecks:

1. Use load testing scripts in `./scripts/` directory
2. Start with low document rates and increase gradually
3. Monitor CloudWatch metrics for saturation points
4. Identify bottlenecks and optimize configuration

## Build and Deployment Issues

### Publishing Script Failures

| Issue                               | Resolution                                                                                               |
| ----------------------------------- | -------------------------------------------------------------------------------------------------------- |
| **Generic "Failed to build" error** | Use `--verbose` flag to see detailed error messages: `idp-cli publish --source-dir . --region <region> --verbose` |
| **Python version mismatch**         | Ensure Python 3.12 or 3.13 is installed and available in PATH. Check with `python3 --version`            |
| **SAM build fails**                 | Verify SAM CLI is installed and up to date. The publish uses SAM to build and package the templates; the container images are built with Docker buildx, not by SAM |
| **A tool is missing**               | Run `make check-build-tools`: it reports the publish build toolchain (Docker with buildx and the `idp-publish` builder, Node.js and npm, uv) with the install command for your host; the AWS CLI and SAM CLI are checked by the publish itself |
| **Missing dependencies**            | Install required packages: `pip install boto3 typer rich botocore`                                       |
| **Permission errors**               | Verify AWS credentials are configured and have necessary S3/CloudFormation permissions                   |

### Common Build Error Messages

**Docker Not Running:**

```
Docker is installed but its daemon is not reachable
```

**Resolution:** Start the Docker daemon (Docker Desktop or the Docker service) before running the publish. The publish also stops, naming the missing piece, when the buildx plugin is absent or the `idp-publish` builder cannot be created.

**AWS Credentials Not Found:**

```
Error: Unable to locate credentials
```

**Resolution:** Configure AWS credentials using `aws configure` or set environment variables.

### Verbose Mode Usage

For detailed debugging information, always use the `--verbose` flag when troubleshooting build issues:

```bash
# Standard usage
idp-cli publish --source-dir . --region us-east-1

# Verbose mode for troubleshooting
idp-cli publish --source-dir . --region us-east-1 --verbose
```

Verbose mode provides:

- Exact SAM build commands being executed
- Complete stdout/stderr from failed operations
- Python environment and dependency information
- Detailed error traces and stack traces

### Container-Based Lambda Deployment Issues

Every Lambda function of the solution is an arm64 container image, except the image
bootstrap's own `ImageBootstrapFunction`, which is inline code. `idp-cli publish`
builds every image on the publishing machine and uploads them to the artifacts bucket;
the stack deployment builds nothing. At deployment the `ImageBootstrap` custom resource
copies the release's images into the stack's own ECR repository (`ImageRepository`)
before any function is created, and each function pins its image by digest. Publishing
checks that a local Docker daemon, buildx and the `idp-publish` docker-container builder
are present, and stops if they are not; the two images whose build steps need native
arm64 may be built in an AWS CodeBuild build in the publishing account, whose failure
stops the publish naming the build id (see
[Deployment](./deployment.md#images-whose-build-runs-arm64-code-the-remote-arm64-builder)).
How the images travel is described in
[Container-Based Lambda Deployment](./deployment.md#container-based-lambda-deployment).

| Issue | Resolution |
|-------|------------|
| **Lambda package exceeds 250MB limit** | Every function is image-packaged, so the limit is the 10 GB image size. A new function should be an image as well (`PackageType: Image` with `Metadata.IdpImage`) rather than trimmed to fit a ZIP. |
| **An image fails to build during `idp-cli publish`** | Re-run with `--verbose` to see the failing build step. For the two images built in AWS CodeBuild, the publish prints the build id, the failed phase and the log group and stream; see [the remote arm64 builder](./deployment.md#images-whose-build-runs-arm64-code-the-remote-arm64-builder), or leave those images out with `IDP_SKIP_DOCKERFILE_IMAGES=1` |
| **Stack create or update fails at `ImageBootstrapPreflight`** | The preflight refuses, with a message saying why: a new stack name longer than 25 characters; another stack (for example an installed extension of an earlier release) importing an export this release changes, which it names (update the extensions first, see [Deployment](./deployment.md#a-stack-with-extensions-installed-update-the-extensions-first)); an `ExternalImageRepositoryUri` naming the previous release's pattern-stack repository; or a stack on v0.6.13 or earlier, whose `TrackingTable` lacks more than one of the indexes the template declares, which DynamoDB cannot add in one update (update to v0.6.16 first, see [the migration page](./migration-v0618-to-v070.md#from-v0613-or-earlier-two-updates)) |
| **Stack create or update fails or times out at `ImageBootstrap`** | Read the bootstrap's log group (`ImageBootstrapLogGroup` in the stack's resources). A template from a publish made with `--ecr-repository` and deployed without `ExternalImageRepositoryUri` has no image blobs to copy; with that parameter set, the bootstrap names any image missing from your repository. A KMS-encrypted artifacts bucket needs `ArtifactsBucketKmsKeyArn`. In a VPC the bootstrap needs S3, `ecr.api`, `cloudformation` and `lambda` endpoints, and `kms` with `CustomerManagedKmsKeyArn` set, or a NAT route, before the stack is created; see [Endpoints the stack needs before it is created](./deployment-private-network.md#endpoints-the-stack-needs-before-it-is-created) |
| **An upgrade from 0.6.x is refused or rolls back** | Run `idp-cli upgrade check --stack-name <StackName> --template-url <new template URL>`, which names every reason an update would be refused, and see [Upgrading from a release whose functions were zip files](./deployment.md#upgrading-from-a-release-whose-functions-were-zip-files). If a rollback could not remove the upgrade shim from every function, run `idp-cli upgrade restore-shims --stack-name <StackName>` |
| **Stack on a release before 0.7: update fails on `DockerBuildRun`, then wedges in `UPDATE_ROLLBACK_FAILED`** | Releases before 0.7 built their images in CodeBuild during the stack operation, in the pattern stack's and the multi-doc-discovery stack's `DockerBuildProject`, started by a `DockerBuildRun` resource. The image build did not finish in time, usually because CodeBuild was slow to start builds, and the rollback's build failed the same way. From the release that fixed [#1824](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1824), a rollback reuses the previous version's images while they are still in ECR instead of rebuilding them. That protects a rollback *to* a release carrying the fix; the rollback runs the previous release's handler. **Recover:** `aws cloudformation continue-update-rollback --stack-name <StackName>`. If it fails again on the same resource, skip it: `--resources-to-skip <PatternNestedStackName>.DockerBuildRun <MultiDocNestedStackName>.DockerBuildRun`, naming each nested stack by its **logical** id in the parent (`PATTERNSTACK`, `MULTIDOCDISCOVERYSTACK`) and listing only the resources that failed. Skipping leaves the previous version's functions pointing at the images built when it was deployed, so it is safe while those images are still in the stack's ECR repository; check with `aws ecr describe-images` if the update's own build may have completed, since each repository keeps only its most recent images. Then retry the update. The build's own log is in the CodeBuild project named `<PatternNestedStackName>-docker-build` |
| **Docker daemon not running** | `idp-cli publish` stops with "Docker is installed but its daemon is not reachable". Start Docker Desktop or the Docker service. `make check-build-tools` reports Docker, buildx, the builder, Node, npm and uv, with the install command for your host |

### Upgrading a v0.6.x stack

The two entries below apply to stacks on a v0.6 release that are updated to a later
v0.6 release. v0.7.0 checks for the first before it changes anything and removes the
resource the second is about, so updating to v0.7.0 the way
[v0.6.18 → v0.7.0 Migration](./migration-v0618-to-v070.md) describes avoids both.

#### Update from v0.6.13 or earlier fails on the tracking table's indexes

The stack's `TrackingTable` gained the `TypeDateIndexV2` global secondary index in
v0.6.14 and the `AttributeLookupIndex` index in v0.6.17. DynamoDB creates or deletes at
most one global secondary index of a table in one update, so an update from v0.6.13 or
earlier straight to v0.6.17 or v0.6.18 asks for two and fails at `TrackingTable` with
`Cannot perform more than one GSI creation or deletion in a single update`. The v0.6.17
and v0.6.18 templates do not check for this before the update starts, so the failure
comes partway through the update and CloudFormation rolls the stack back. If the
rollback itself fails on another resource, the stack is left in
`UPDATE_ROLLBACK_FAILED`.

To recover and upgrade:

1. If the stack is in `UPDATE_ROLLBACK_FAILED`, read the stack events of the root stack
   and of its nested stacks to find the resource whose rollback failed, fix that cause,
   and run `aws cloudformation continue-update-rollback --stack-name <StackName>`.
   [Pattern functions cannot pull their image after a v0.6.x update](#pattern-functions-cannot-pull-their-image-after-a-v06x-update)
   below and the `DockerBuildRun` entry under
   [Container-Based Lambda Deployment Issues](#container-based-lambda-deployment-issues)
   describe two causes and how to clear them. Continue once the stack is
   `UPDATE_ROLLBACK_COMPLETE`.
2. Check the table's indexes:

   ```bash
   aws cloudformation describe-stack-resource --stack-name <StackName> \
     --logical-resource-id TrackingTable \
     --query StackResourceDetail.PhysicalResourceId --output text
   aws dynamodb describe-table --table-name <TrackingTableName> \
     --query 'Table.GlobalSecondaryIndexes[].[IndexName,IndexStatus]' --output table
   ```

   A stack on v0.6.13 or earlier should list neither `TypeDateIndexV2` nor
   `AttributeLookupIndex`. If the table has an index its release does not declare, the
   next update fails when CloudFormation tries to create that index; the
   [v0.6.14 release notes](../CHANGELOG.md#0614)
   describe deleting `TypeDateIndexV2` by hand in that case.
3. Update the stack to v0.6.16 with its published template,
   `https://s3.<region>.amazonaws.com/aws-ml-blog-<region>/artifacts/genai-idp/idp-main_0.6.16.yaml`
   (in `ca-central-1`, the bucket is `aws-bigdata-blog-replica-ca-central-1`). That
   update adds `TypeDateIndexV2` only.
4. Wait until the table and every index are `ACTIVE`, using the `describe-table`
   command above. CloudFormation reports the update complete before DynamoDB has
   finished building the new index from the table's existing items, which takes longer
   on a larger table, and DynamoDB does not create a second index on a table while one
   is still being created.
5. Update the stack to the release you want. v0.7.0 is the recommended target; see
   [From v0.6.13 or earlier: two updates](./migration-v0618-to-v070.md#from-v0613-or-earlier-two-updates).

#### Pattern functions cannot pull their image after a v0.6.x update

In every v0.6 release the pattern stack (the `PATTERNSTACK` nested stack) creates its
own ECR repository, the `ECRRepository` resource, and its processing functions (OCR,
classification, extraction, assessment, summarization and the others) are container
images pulled from it. That resource declares no repository policy
(`RepositoryPolicyText`), so no template grants the Lambda service permission to pull
from it, and any repository-policy statement that does is one CloudFormation does not
maintain. (The functions' execution roles do carry ECR pull actions, through the
pattern stack's `LambdaECRAccessPolicy`; this entry is about the repository policy.)

The error can appear on any update of a v0.6 stack, because every v0.6 update changes
the image the pattern functions point at, and it has been reported with
`Lambda does not have permission to access the provided code artifact` and, for the
same kind of repository, with `The function does not have permission to access the
specified image`. The rollback can fail the same way, which leaves the stack in
`UPDATE_ROLLBACK_FAILED`. Those same words have been reported for two different causes,
and the recovery differs. The second cause may also appear as `Source image ... does
not exist`:

- **The repository grants no pull.** The repository has no policy statement that lets
  the Lambda service read from it. See
  [No pull permission on the repository](#no-pull-permission-on-the-repository).
- **The images are gone.** The images the functions are being pointed at are no longer
  in the repository, so there is nothing to pull whatever the policy says. A rollback
  of an update from v0.6.14 or earlier to v0.6.15 or later is the known case. See
  [The previous release's images have expired](#the-previous-releases-images-have-expired).

To tell them apart, find the repository and the function the event names, and compare
what the function points at with what the repository holds:

```bash
aws cloudformation describe-stack-resource --stack-name <StackName> \
  --logical-resource-id PATTERNSTACK \
  --query StackResourceDetail.PhysicalResourceId --output text
aws cloudformation describe-stack-resource --stack-name <PatternStackId> \
  --logical-resource-id ECRRepository \
  --query StackResourceDetail.PhysicalResourceId --output text
aws cloudformation describe-stack-resource --stack-name <PatternStackId> \
  --logical-resource-id <FunctionLogicalId> \
  --query StackResourceDetail.PhysicalResourceId --output text
aws lambda get-function --function-name <FunctionName> \
  --query 'Code.[ImageUri,ResolvedImageUri]' --output text
aws ecr describe-images --repository-name <RepositoryName> \
  --query 'sort_by(imageDetails,&imagePushedAt)[].[imagePushedAt,imageDigest,join(`","`,imageTags||`[]`)]' \
  --output text
```

The first command prints the pattern stack's id, the second the repository's name, the
third the function's name (`<FunctionLogicalId>` is the resource the stack event names,
for example `ProcessResultsFunction`), and the fourth the image the function is
configured with: a tag, `<RepositoryUri>:<image>-<ImageVersion>`, and the digest
Lambda resolved it to. The last command lists every image in the repository, oldest
first, with its digest and tags. Every v0.6 pattern-stack image is tagged
`<image>-<ImageVersion>`, where `<ImageVersion>` is a content hash that one release
shares across all of its images, so the listing shows which releases' images are
present. During a failed rollback the function may still be configured with the newer
release's image, so its own tag is not the one that is missing: the rollback is
pointing it back at the previous release's. If every tag in the listing carries the
newer release's `<ImageVersion>`, or the function's resolved digest is not in the
listing, the images are gone; step 2 of
[The previous release's images have expired](#the-previous-releases-images-have-expired)
shows how to read the previous release's `<ImageVersion>` and confirm it. If the
images are all there, the repository policy is the cause.

##### No pull permission on the repository

The templates do not show why the repository stops granting the pull. The recovery is
to give the repository the statement the v0.7.0 root stack's `ImageRepository`
declares in its template (and the multi-document discovery stack's repository from
v0.6.10).

1. Find the pattern stack's repository, and read its current policy:

   ```bash
   aws cloudformation describe-stack-resource --stack-name <StackName> \
     --logical-resource-id PATTERNSTACK \
     --query StackResourceDetail.PhysicalResourceId --output text
   aws cloudformation describe-stack-resource --stack-name <PatternStackId> \
     --logical-resource-id ECRRepository \
     --query StackResourceDetail.PhysicalResourceId --output text
   aws ecr get-repository-policy --repository-name <RepositoryName> \
     --query policyText --output text
   ```

   The first command prints the nested stack's id, the second the repository's name,
   and the third the repository policy as JSON. `get-repository-policy` fails with
   `RepositoryPolicyNotFoundException` when the repository has no policy. If the policy
   it prints already allows the `lambda.amazonaws.com` service `ecr:BatchGetImage` and
   `ecr:GetDownloadUrlForLayer` for your account's functions, the repository policy is
   not the cause and adding the statement changes nothing. See
   [The previous release's images have expired](#the-previous-releases-images-have-expired)
   instead, and the `DockerBuildRun` entry under
   [Container-Based Lambda Deployment Issues](#container-based-lambda-deployment-issues).
2. Write the pull policy to a file, `pull-policy.json`, with your partition (`aws`, or
   `aws-us-gov` in GovCloud), Region and account id in the ARN:

   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {
         "Sid": "LambdaECRImageRetrieval",
         "Effect": "Allow",
         "Principal": {
           "Service": "lambda.amazonaws.com"
         },
         "Action": [
           "ecr:BatchGetImage",
           "ecr:GetDownloadUrlForLayer"
         ],
         "Condition": {
           "StringLike": {
             "aws:sourceArn": "arn:<partition>:lambda:<region>:<account-id>:function:*"
           }
         }
       }
     ]
   }
   ```

   It lets the Lambda service read images from the repository only on behalf of Lambda
   functions in your account and Region. `set-repository-policy` replaces the whole
   policy, so if step 1 printed a policy, add this statement to that policy's
   `Statement` list instead of replacing it, and do not add it twice if a statement
   for the Lambda service is already there. Then apply it:

   ```bash
   aws ecr set-repository-policy --repository-name <RepositoryName> \
     --policy-text file://pull-policy.json
   ```

3. If the stack is in `UPDATE_ROLLBACK_FAILED`, continue the rollback on the **root**
   stack:

   ```bash
   aws cloudformation continue-update-rollback --stack-name <StackName>
   ```

   If a pattern-stack resource fails its rollback again, you can skip it, naming the
   nested stack by its logical id in the parent and listing only the resources whose
   rollback failed:

   ```bash
   aws cloudformation continue-update-rollback --stack-name <StackName> \
     --resources-to-skip PATTERNSTACK.<ResourceLogicalId>
   ```

   ⚠️ CloudFormation marks a skipped resource `UPDATE_COMPLETE` without rolling it
   back, so the resource stays as the failed update left it while the stack records the
   previous release. A later update can fail on that mismatch, and AWS warns that the
   stack can become unrecoverable if the two are not made consistent first. Skip only
   what the restored policy did not clear, and check each skipped function with
   `aws lambda get-function --function-name <FunctionName> --query 'Configuration.[State,LastUpdateStatus,LastUpdateStatusReason]'`
   before the next update.
4. Once the stack is `UPDATE_ROLLBACK_COMPLETE`, run `aws ecr get-repository-policy`
   again to confirm the statement is still there, since the template does not keep it,
   and then retry the update. A rollback of the retry pulls from this repository too,
   so check the policy before every update while the stack is on v0.6.

##### The previous release's images have expired

Every v0.6 release builds the pattern images during any stack update that changes
their `ImageVersion`, which every update to another release does. The pattern stack's
`DockerBuildRun` resource starts its `DockerBuildProject` CodeBuild project, whose
buildspec builds and pushes one image per pattern function. In every v0.6 release that
is 15 images, each tagged `<image>-<ImageVersion>`.
The repository's lifecycle rule expires the oldest images beyond a count, and ECR counts
by push time. The count is 15 in v0.6.14 and earlier and 30 from v0.6.15. A rule that
keeps 15 therefore keeps only the most recent release's images.

On an update from v0.6.14 or earlier to v0.6.15 or later, CloudFormation raises the
rule to 30 before the new build runs, because the build project refers to the
repository. Both releases' images are therefore kept during the update. A rollback writes
the previous release's rule back, which keeps 15. The 15 most recently pushed images are
then the newer release's, so the previous release's images, the ones the rolled-back
functions point to, become eligible to expire. ECR applies lifecycle rules
asynchronously, so whether they are gone before the rollback reaches the functions
depends on timing. Between two releases that both keep 15, the forward update's own
build pushes the previous release's images out in the same way.

The templates also show that a rollback to v0.6.14 or earlier tries to rebuild those
images. The previous release's `DockerBuildRun` handler starts a build, and every
pattern function depends on `DockerBuildRun`. Reusing the images already in the
repository instead of rebuilding them
([#1824](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1824))
needs a `RepositoryName` property that only v0.6.15 and later pass. A rollback whose
rebuild ran to completion would therefore have pushed the images again. A stack left
with none of them is one whose rollback did not run that build or did not finish it,
for example because `DockerBuildRun` was skipped with `--resources-to-skip`. Which of
those happened to a particular stack shows in its rollback events.

To recover:

1. Raise the rule to keep 30 images, the rule v0.6.15 and later declare. Write it to a
   file, `lifecycle-30.json`:

   ```json
   {
     "rules": [
       {
         "rulePriority": 1,
         "description": "Keep last 30 images",
         "selection": {
           "tagStatus": "any",
           "countType": "imageCountMoreThan",
           "countNumber": 30
         },
         "action": { "type": "expire" }
       }
     ]
   }
   ```

   Then apply it:

   ```bash
   aws ecr put-lifecycle-policy --repository-name <RepositoryName> \
     --lifecycle-policy-text file://lifecycle-30.json
   ```

   This brings nothing back. It stops ECR from expiring the images the next step
   builds, or the newer release's, while the rollback finishes.
2. Find the previous release's source zip and `IMAGE_VERSION` in the project's build
   history:

   ```bash
   aws cloudformation describe-stack-resource --stack-name <PatternStackId> \
     --logical-resource-id DockerBuildProject \
     --query StackResourceDetail.PhysicalResourceId --output text
   aws codebuild list-builds-for-project --project-name <DockerBuildProjectName> \
     --sort-order DESCENDING --query 'ids[:20]' --output text
   aws codebuild batch-get-builds --ids <BuildId> <BuildId> \
     --query 'builds[].[id,startTime,buildStatus,source.location,environment.environmentVariables[?name==`"IMAGE_VERSION"`].value|[0]]' \
     --output text
   ```

   The project is named `<PatternStackName>-docker-build`. `batch-get-builds` takes the
   ids the second command printed and prints, for each build, its id, start time,
   status, source zip and `IMAGE_VERSION`. The most recent builds belong to the failed
   update. If the rollback ran a rebuild of its own, that one is listed too, carrying
   the previous release's values whatever its status. The previous release's values
   are the `IMAGE_VERSION` that differs from the newer release's, with the source
   location next to it, which ends in `<version>/unified-source-<IMAGE_VERSION>.zip`.
   If twenty builds do not reach back that far, raise the number in the query. If the
   history no longer has them, the previous release's published main template carries
   the same two values as the `SourceZipfile` and `ImageVersion` parameters it passes
   to `PATTERNSTACK`. The source location is then
   `arn:<partition>:s3:::<ArtifactBucket>/<ArtifactPrefix>/<SourceZipfile>`, with the
   `ArtifactBucket` and `ArtifactPrefix` values from the same place. Confirm that the
   image is missing:

   ```bash
   aws ecr describe-images --repository-name <RepositoryName> \
     --image-ids imageTag=processresults-function-<PreviousImageVersion>
   ```

   `ImageNotFoundException` means it is gone.
3. Rebuild the previous release's images with the same project, for this one build:

   ```bash
   aws codebuild start-build --project-name <DockerBuildProjectName> \
     --source-location-override <PreviousSourceLocation> \
     --environment-variables-override name=IMAGE_VERSION,value=<PreviousImageVersion>,type=PLAINTEXT \
     --query build.id --output text
   aws codebuild batch-get-builds --ids <NewBuildId> \
     --query 'builds[0].[buildStatus,currentPhase]' --output text
   ```

   Pass `<PreviousSourceLocation>` exactly as step 2 printed it. Repeat the second
   command until it prints `SUCCEEDED`; the build takes about ten minutes. If it prints
   `FAILED`, `FAULT`, `STOPPED` or `TIMED_OUT` instead, read the build's log in the
   CodeBuild console before going further. The other
   environment variables (`ECR_URI`, `AWS_REGION`, `LAMBDA_ARCHITECTURE`) come from the
   project. If the failed update also changed the `LambdaArchitecture` parameter, add
   `name=LAMBDA_ARCHITECTURE,value=<PreviousValue>,type=PLAINTEXT` to the override.
   The project's role can read the source of only the release whose version prefix it
   was last deployed with. A build that fails in its `DOWNLOAD_SOURCE` phase with
   `AccessDenied` means the rollback has not yet restored that role. In that case it
   has not reached `DockerBuildRun` either, so run step 5 first. Continuing the
   rollback restores the role and runs the previous release's own rebuild. If it
   then stops on a function again, return to step 2. The rebuilt images
   carry the previous release's tags and are built from its source, but they are new
   images with new digests. Run the `describe-images` command from step 2 again to
   confirm the tags are back.
4. Where a function needs it, point it at the rebuilt image. This applies only to
   functions the previous release declares. A function the failed update created,
   such as `RoutingFunction` or `ApplyReviewChangesFunction` in an update from v0.6.15
   or earlier to v0.6.16, has no previous image, and the rollback deletes it. Among
   the others, it applies to a function whose
   `aws lambda get-function --function-name <FunctionName> --query 'Configuration.[State,LastUpdateStatus]'`
   shows `Failed`, or which is configured with an image that is no longer in the
   repository:

   ```bash
   aws lambda update-function-code --function-name <FunctionName> \
     --image-uri <RepositoryUri>:<image>-<PreviousImageVersion>
   aws lambda wait function-updated --function-name <FunctionName>
   ```

   `<RepositoryUri>` is the part of the `ImageUri` that `get-function` printed before
   the `:`. `<image>` is the function's tag after it, without its `-<ImageVersion>`
   suffix, for example `processresults-function`. The rollback sets each function to this image itself.
   Doing it first leaves no function on a missing image if the rollback stops again.
   Whether the rollback needs it is not verified.
5. Continue the rollback on the **root** stack:

   ```bash
   aws cloudformation continue-update-rollback --stack-name <StackName>
   ```

   With the images back, skipping a `PATTERNSTACK.DockerBuildRun` that fails again is
   safe, as the `DockerBuildRun` entry under
   [Container-Based Lambda Deployment Issues](#container-based-lambda-deployment-issues)
   describes. Do not skip a function that failed: it would be marked rolled back
   while still on the newer release.
6. Once the stack is `UPDATE_ROLLBACK_COMPLETE`, check the lifecycle rule again:

   ```bash
   aws ecr get-lifecycle-policy --repository-name <RepositoryName> \
     --query lifecyclePolicyText --output text
   ```

   If the rollback restored the repository after step 1, the rule is back at 15. The
   15 most recently pushed images are then the rebuilt ones, which is what the restored
   functions need. Set it to 30 again anyway, so that a second rebuild, whose
   overwritten tags leave untagged images that still count, does not push the images
   in use out. Raising it does not protect a retry of the update: the retry's template
   sets 30 itself, and its rollback writes 15 back. Keep the build id and
   `IMAGE_VERSION` from step 2, so that you can repeat this recovery quickly if needed.

The way out is v0.7.0, which is described below. An update from v0.6.14 or later can go
to v0.7.0 directly. From v0.6.13 or earlier, the path goes through v0.6.16 first (see
[Update from v0.6.13 or earlier fails on the tracking table's indexes](#update-from-v0613-or-earlier-fails-on-the-tracking-tables-indexes)).
That intermediate update crosses v0.6.15 and is exposed to this, so record step 2's
values before starting it.

v0.7.0 removes this repository. On a stack that uses its own image repository, every
function then pulls from the root stack's `ImageRepository`, whose template declares
the statement above, so CloudFormation keeps the grant in place. A stack deployed with
`ExternalImageRepositoryUri` pulls from a repository you manage, which must grant the
same statement itself.

v0.7.0 also removes the expiry described above. Its functions pull each image by
digest. The root stack's `ImageBootstrap` copies them into `ImageRepository`, tagged
with their digests, during the update. Each time, it deletes only images that are in
neither the new release's set nor the previous release's set, so the previous
release's images are still there if the update rolls back. A rollback then keeps
both sets. That repository's lifecycle rule expires only untagged images. The update
from v0.6 to v0.7.0 pushes nothing into the v0.6 pattern repository, and
CloudFormation deletes that repository only after the update has succeeded. A
rollback of that update therefore finds the previous release's images where they
were. Updating to v0.7.0 is the recommended way out; from v0.6.13 or earlier it takes
two updates, described in
[From v0.6.13 or earlier: two updates](./migration-v0618-to-v070.md#from-v0613-or-earlier-two-updates).
