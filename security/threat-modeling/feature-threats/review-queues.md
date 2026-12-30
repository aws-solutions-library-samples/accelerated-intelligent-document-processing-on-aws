# HITL Review Queues and Inbox — Threat Analysis

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 1.9 |
| **Last Updated** | 2026-12-25 |
| **Applies to release** | v0.7.1 |
| **Feature** | HITL review queues (Production and Test Studio), routing rules and their DMN import, review outcomes (complete, reject, send back) and the Apply Review Changes step, reprocess start steps, Send to review, bulk Skip All Reviews and its jobs, the per-user Inbox, the review finalize execution, the durable document history (`listDocumentHistory`), the server-side field-edit save (`saveDocumentSectionEdits`), the routing condition check (`validateRoutingCondition`), review results and reroute, queue questionnaires (`saveReviewAnswers`, `getReviewResult`, `listDocumentReviewResults`, `getReviewQuestionnaire`), and workflow case items placed by a workflow's human-task step |
| **Classification** | Internal |

> **Why this surface has its own prefix.** Review queues bring their own UI API
> operations, a table (`HITLTable`), a per-user Inbox (`NotificationsTable`), a
> second Step Functions execution per reviewed document, a background job queue
> for bulk Skip All Reviews, and an outbound interface (`review/status.json` plus
> Output-bucket EventBridge notifications). They also let the `Annotator` group
> work **production** documents in the queues it is eligible for, beyond the test
> sets named in `allowedTestSets`. Each of those is an entry point or a principal
> capability the rest of the corpus does not describe, so they are modelled here
> rather than as further `AUTH.*` entries.

## 1. Feature Overview

When HITL is enabled in a document's configuration and the **Default** review
queue is enabled, a production document that raised confidence alerts is held for
review instead of completing. Each test set is also a Test Studio queue.

- **Queues** are system-wide definitions in `HITLTable` with an **Eligible
  Annotators** list (an empty list means no Annotator). Admins and Reviewers work
  every queue (`QueueDirectory.is_member`), and work is assigned only to
  Annotators: an assignee must be on the item's queue's Eligible Annotators list
  and have a configuration scope admitting the item's profile, and a user who is
  both an Annotator and a Reviewer is judged by that list too. Queue
  administration — create, update, delete, list, overview, list Annotators — is
  `Admin` only; `listAnnotators` given the selected items returns only the
  Annotators every one of them can be assigned to, judged as Assign judges an
  assignee (`idp_common/review_queues/annotators.py`).
- **Items** are claimed by an eligible Annotator or a Reviewer (or assigned to an
  Annotator by an Admin),
  edited as per-section drafts and, on a queue with a questionnaire, answered; and
  completed (accepted or rerouted), rejected, released, sent back or skipped, each
  with a reason from the queue's list for that result. An Admin can also take over, assign, unassign, move, or skip an item's
  review (Skip review), which completes the document with its machine output.
  Every ending records a review result with an optional free-text review note.
- **Finalize.** Completing, rejecting or skipping an item's review moves it to
  `FINALIZING` with a single-use finalize token, and the review-queues resolver
  sends the document to `DocumentQueue` itself. The queue processor validates the
  token's shape, names the execution from it, and the second (finalize) execution
  re-runs the state machine; `ProcessResults` matches the execution name to the
  item and applies the reviewer's drafts (complete), the machine output (skipped),
  or ends the document `REJECTED`. The first execution ended `HITL_IN_PROGRESS`.
- **Status object.** `<document>/review/status.json` in the Output bucket records
  `in_review`, then `complete`, `rejected` or `not_reviewed` (Skip review and Skip
  All Reviews), written last; deletion means withdrawn. The Output bucket sends
  every object event to the account's default EventBridge bus so external
  consumers can trigger on it; in the stack, only the workflows stack consumes
  them, when `EnableWorkflows=true`.
- **Workflow case items.** With Workflows enabled, a human-task step puts a case
  item (`CASE#<caseId>#<stepId>`) in a production queue. It shows the case's
  content parts (facts, line items, documents) and the queue's questionnaire, and
  Submit and Reject publish a result under `cases/<caseId>/<stepId>/review/` in the
  Output bucket that resumes the step; no document is processed. A case item has
  no profile. The workflows step function's role may write only `CASE#*` partitions
  of `HITLTable`, read queue definitions and questionnaires, and update `R#*`
  counters (WF.T05).
- **Inbox.** `idp_common.notifications` posts messages — assignments, released
  claims, take-overs, time-limit reminders, items waiting — addressed to users or
  to Cognito groups, expanded to per-recipient rows at post time with
  `ListUsersInGroup`. No API operation posts a message; the eight Inbox
  operations read, mark, delete and set preferences, each keyed on the caller's
  verified identity.
- **Send to review.** `sendToReview` (`Admin`, `Reviewer`) puts finished
  production documents into the Default queue by hand with a reason from a fixed
  list and an optional note, which reviewers see on the item
  (`idp_common/review_queues/send_to_review.py`). Each document is checked against
  the caller's profile scope by its own profile; a document that is not
  `COMPLETED`, is a Test Studio document, or is already in a review is refused as
  an in-band per-document outcome.
- **Bulk Skip All Reviews.** `bulkSkipAllReviews` (`Admin`, `Reviewer`) finishes
  many pending production reviews with their machine output, for a selection or
  for a profile and submitted-date range, with a required reason and a dry run.
  Up to `hitl.bulk_skip_sync_limit` documents run inline in
  `BulkReviewResolverFunction`; a larger request becomes a job on
  `BulkReviewJobQueue`, advanced one page at a time by `BulkReviewWorkerFunction`,
  one job at a time per stack, paced against `DocumentQueue`. **Resubmit for
  downstream processing** (on by default) re-runs Summarization, Evaluation and
  the post-processing hook. The job's requester is told in their Inbox when it
  ends. `getBulkReviewJob`, `listBulkReviewJobs`, `cancelBulkReviewJob` and
  `deleteBulkReviewJob` serve **Home › Jobs**; a Reviewer sees and changes only
  the jobs they requested, an Admin every job.
- **Sweepers.** `ReviewQueueSweeperFunction` (schedule) resends stalled finalize
  runs, abandons a Send-to-review item left `HOLDING`, and sends reminders;
  `TestRunSweeperFunction` (schedule) reconciles Test Studio run status.

The legacy HITL operations (`claimReview`, `releaseReview`,
`completeSectionReview`, `skipAllSectionsReview`, `saveSectionReviewEdits`) remain
for documents that are not queue-managed, and refuse a document a queue manages
(`QUEUE_MANAGED`). On a production document `completeSectionReview` also refuses a
review that has finished, and a non-Admin who does not own the review. The legacy
operations, `processChanges`, `getProcessChangesPlan` and `updateDocumentSections`
refuse a Reviewer a Test Studio run's document however it is marked (`TestSetId`,
`SubmissionSource` or its run's folder). `uploadDocument` and `processChanges`
refuse to overwrite a document's section results while it is in review.

## 2. Architecture

```mermaid
flowchart TD
    Ann[Annotator / Admin browser] -->|"POST /op/{field} (JWT)"| Disp[HTTP API dispatcher<br/>group floor, default deny]
    Disp --> RQ[ReviewQueuesResolverFunction]
    Disp --> TS[TestSetResolverFunction]
    Disp --> NR[NotificationsResolverFunction]
    Disp --> BR[BulkReviewResolverFunction<br/>Send to review, bulk skip]
    BR -->|"items, job rows"| HITL
    BR -->|"jobs above the inline limit"| BQ[BulkReviewJobQueue] --> BW[BulkReviewWorkerFunction]
    BW -->|"skip, resubmit"| DQ
    BR -->|"skip, resubmit"| DQ
    RQ -->|"items, drafts, history"| HITL[(HITLTable)]
    RQ -->|"draft bodies, status.json"| Out[(Output bucket<br/>EventBridge enabled)]
    RQ -->|"finalize message"| DQ[DocumentQueue]
    RQ -->|"owner mirror"| Track[(TrackingTable)]
    TS -->|"allowedTestSets on assignment"| Users[(UsersTable)]
    DQ --> QP[Queue processor] -->|"StartExecution, name from finalize token"| SFN[State machine<br/>finalize execution]
    SFN -->|"apply drafts / machine output / REJECTED"| Out
    WT[WorkflowTracker] -->|"status.json, Inbox posts"| Out
    WT --> Notif[(NotificationsTable)]
    NR -->|"caller's own partition only"| Notif
    Out -.->|"every object event"| Bus[Default EventBridge bus<br/>no in-stack consumer]
```

## 3. Threat Analysis

### HITL.T01: Queue Listings Show Items Outside the Caller's Profile Scope

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HITL.T01 |
| **Category** | STRIDE: Information Disclosure |
| **Description** | Queues are system-wide, so one queue holds items of several configuration profiles, and an Annotator's access to an item is bounded by two things: queue eligibility and profile scope (`allowedConfigVersions`). A queue reference carries no profile, so a check made at the queue level cannot apply profile scope; it has to be made against each item's own profile. A listing that applies only eligibility shows a scoped Annotator the items of every profile in the queues they work. A listed item carries the document's object key, its profile, the fields that raised confidence alerts with their scores, and the holder's email. |
| **Attack Vector** | An Annotator with `allowedConfigVersions` set, eligible for a queue that also holds other profiles' items, calls `listReviewQueueItems`, `getMyReviewQueues`, `listMyReviewWork` or `claimNextReviewItem`. |
| **Impact** | Disclosure of review-item metadata — document names, profile names, alert fields and scores, holder identity — across the profile boundary. Not document content, drafts or the work itself, which the per-item operations refuse. |
| **Likelihood** | Low |
| **Severity** | Medium |
| **Affected Components** | `review_queues_resolver`, `idp_common/review_queues/` (`service.py`, `directory.py`) |
| **Mitigations** | A workflow case item carries no profile, so it is shown to no caller scoped by `allowedConfigVersions`. Every per-item operation and every listing decides profile scope by the **item's own profile**: `ReviewQueueService._sees`, which uses `idp_common.config_scope.scope_allows` — the same comparison the rest of the API uses (AUTH.T07) — and so admits an item with no profile to no scoped caller. It applies to `listReviewQueueItems` (one queue or all of the caller's), `getMyReviewQueues`, `listMyReviewWork` and `claimNextReviewItem`; a listing that leaves items out still pages forward, and Claim next reads past them up to `CLAIM_NEXT_MAX_PAGES` pages of a queue. For a scoped caller, once the review-queue sweeper has indexed a queue, those reads start from `QueueProfileIndex` (keyed by queue and profile, `QueueProfilePK`), so they read only partitions of the caller's own profiles and the per-item check still runs on what they return; until the queue is indexed the bounded read above applies. The listings and Claim next also leave out the item of a Test Studio run's document for a caller without Test Studio, and the review-queue operations that name a document refuse such a document with the refusal an out-of-scope one gets. `QueueDirectory.in_scope`, which admits an empty profile, is used only for a queue reference, never for an item. `lib/idp_common_pkg/tests/unit/review_queues/test_listing_profile_scope.py` covers each listing for a scoped caller, an unscoped caller and an Admin. Admins and unscoped Annotators see every profile by design. **Page tokens.** Because scope is applied after the read, the last item read can be one the caller was not returned, so the listings' `nextToken`s are sealed (`idp_common.page_tokens`: KMS under the stack key, bound to the caller, the operation and the listing, one hour) and carry only a sort key or, for all queues, one merge frontier — never a document key; a token for another caller or listing, an altered, expired or pre-upgrade one is refused as `BAD_CURSOR`. `getMyReviewQueues` returns no token for its items. `TestPageTokensRevealNothing` in the same test file asserts that an out-of-scope item read last on a page appears in neither the raw nor the decoded token. |
| **Residual risk / recommendation** | A queue's counts (depth, unclaimed, oldest item) are filtered for a **scoped** caller item by item, in one projected pass per queue (`ReviewQueueService` in `idp_common/review_queues/service.py`), so they count only the items the caller's scope admits; Admins and callers whose scope is unrestricted get whole-queue counts, which match what they are shown. The static RBAC rule (`make api-test-static`) checks that a scope lookup is reachable from a `scope_filtered` operation, not that its result is applied to each returned item, so a regression of this class is caught by the unit tests above rather than by that gate. The behaviour has not been exercised against a live deployment. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/review_queues/test_listing_profile_scope.py`; `lib/idp_common_pkg/tests/unit/review_queues/test_scoped_read_profile_index.py`; `lib/idp_common_pkg/tests/unit/review_queues/test_test_run_documents_in_review.py`; `make api-test-static`; UNVERIFIED: the citations have not been matched to each listed mitigation |

### HITL.T02: Reviewer-Controlled Drafts Become the Document's Final Output

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HITL.T02 |
| **Category** | STRIDE: Tampering, Repudiation |
| **Description** | A queue's questionnaire answers, saved once as the item's result, reach every later pipeline hook, the post-processing Lambda, `review/status.json` and the SDK, CLI and MCP server; for a workflow case item, the answers and edited drafts resume the workflow step. Review exists to let a person change what the pipeline produced, so the threat is a holder who changes it wrongly — deliberately, or because their account is compromised. A draft is any JSON object up to 2,000,000 bytes and nesting depth 64; it is not validated against the class schema or restricted to the extracted values, and on completion the finalize execution copies each section's latest draft verbatim over that section's extraction result. The holder can also regroup pages, and the finalize run reprocesses with the new grouping. An Admin can complete or reject an item someone else holds, take one over, or **skip** a document's review (Skip review), which completes it with its unreviewed machine output. **Send to review** widens which documents can reach that path: an Admin or Reviewer can put any finished production document in their profile scope into the Default queue, not only one that raised confidence alerts, then claim and complete it like a routed item. Downstream consumers — the post-processing hooks, reporting, evaluation against a baseline, and any external reader of `status.json` — receive the result as reviewed. |
| **Attack Vector** | An eligible Annotator or a Reviewer claims an item and saves a draft that alters values or the section structure, then completes it; a Reviewer sends an already-finished document to review and then works it the same way; or an Admin skips a document's review to release machine output that should have been checked. |
| **Impact** | Falsified final extraction results presented as human-reviewed, reaching every downstream consumer of the document. |
| **Likelihood** | Low |
| **Severity** | High |
| **Affected Components** | `review_queues_resolver`, `bulk_review_resolver` (`sendToReview`), `idp_common/review_queues/` (`service.py`, `finalize.py`, `routing.py`, `regrouping.py`, `send_to_review.py`, `apply_review.py`), `process_changes_resolver`, `reprocess_document_resolver` (send-back), the state machine's `ProcessResults` steps and `ApplyReviewChangesFunction` |
| **Mitigations** | Only the holder can save, complete or reject: each write is a transactional `Put` conditioned on the item's version **and** on `Status = CLAIMED AND OwnerKey = <caller>` (with the lease unexpired), so a stale or concurrent writer is refused by DynamoDB rather than by a read-then-check. Supervisor operations (take over, assign, unassign, move, Skip review, force release) are `Admin` only at the dispatcher (Skip review there only: in the service it is Skip All Reviews, which also admits a Reviewer in scope), and the others again in the service, and a take-over tells the former holder in their Inbox. The finalize message body is built server-side from the tracking row, so no request argument reaches the workflow input; the finalize token is validated by shape and becomes the execution name, so a resent finalize does not start a second run. Answers are checked against the item's questionnaire version (required answers, types, conditions, at most 20 questions with text up to 2,000 characters), only the assigned signed-in person answers, and in a queue whose extracted data is View only or Hidden the service refuses corrections and regrouping; reading results over REST (`getReviewResult`, `listDocumentReviewResults`, `getReviewQuestionnaire`) is Admin-only. The item records its review activity, field edits and review result; `status.json` and the `document_reviews` reporting table record the reviewer and disposition. Legacy review operations and `uploadDocument` refuse a document a queue manages, so there is one write path while it is in review. `sendToReview` is `Admin` and `Reviewer` only at the dispatcher and in `bulk_review_resolver`; it checks each document against the caller's scope by the document's own profile (`review_skip.in_scope`, `scope_allows`), refuses a Test Studio document, one not `COMPLETED` and one already in a review, and makes the tracking row the commit point with a conditional update (`attribute_not_exists(TestSetId)`, finished, not in review), so a concurrent run or a second send cannot overwrite it. The item records `origin=manual` and a `sent_to_review` history entry naming the sender, the reason (from a fixed list) and the note. `processChanges` requires a caller who is not an Admin to hold the document's open review and to have the document's profile in scope, and refuses section and page changes to a document whose pinned revision routes it to Blueprint mode. |
| **Residual risk / recommendation** | **Reroute** completes a review with a reroute reason, and routing rules can test `review_result` and `review_reason` on the next run, so the reviewer's choice of reason is a routing input. The queue item's history lives in `HITLTable` and the document's History in the TrackingTable (HITL.T07), and several Lambda roles hold write grants on each, so it is an operational record rather than a tamper-evident one. A draft is not checked against the section's schema; validating it there would bound a draft to the fields the class declares and keep a malformed body out of the consumers that render it (UI.T01). Skip review is a supervisor decision with no second approver, recorded as a `skipped` review result; `status.json` says `not_reviewed`, so a consumer cannot read it as an approval. A Reviewer can both send a document to review and complete it, so one person can replace any finished in-scope document's output with a reviewed-looking result; the send and the completion are recorded on the item, but nothing requires a second person. **Outcomes added in v0.6.16.** A holder can now also **send back** a document for reprocessing (`sendBackReviewItem`, Admin, Reviewer and Annotator). The outcome takes no step argument — a send-back always starts at classification, the beginning in Blueprint mode — and is authorized like completion: the caller must hold the claim, or be an Admin on an open or claimed item, and the item's own profile must be in the caller's scope (`authorize_send_back`). The resolver then invokes the reprocess function directly with a server-built payload naming exactly that item's object key and recording the actor and review cycle as its origin; a request over REST cannot supply that origin. A completed review now runs the **Apply Review Changes** step, which writes the holder's draft corrections onto the section results after re-extracting any section whose pages were regrouped, so the draft-is-not-schema-validated residual above applies to that step too. When a regrouped section is extracted again, the step matches each list's rows by content rather than by position, reports a correction to a row it cannot find as not applied, and names under `positional_paths` any list it could only merge by position; the review record's `changed_paths` and the field-edit history use the same content-matching diff. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/review_queues/test_send_to_review.py`; `nested/api-resolvers/src/lambda/bulk_review_resolver/test_index.py`; `lib/idp_common_pkg/tests/unit/review_queues/test_send_back.py`; `lib/idp_common_pkg/tests/unit/review_queues/test_apply_review_changes.py`; `lib/idp_common_pkg/tests/unit/review_queues/test_apply_corrections_history.py`; UNVERIFIED: the citations cover Send to review and its resolver, send-back and the Apply Review Changes step; the conditional item writes, the server-built finalize message and the single write path are not matched to a test |

### HITL.T03: Review Metadata Reaches Readers Beyond the Queue's Audience

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HITL.T03 |
| **Category** | STRIDE: Information Disclosure |
| **Description** | Three channels carry review metadata further than a queue's eligible Annotators. **(1) Inbox announcements.** The "items waiting" message for a queue is addressed to the queue's member groups, which every queue definition returns as `Annotator`, `Reviewer` and `Admin` (`queue_defs.member_groups`), so it reaches every Annotator in the pool whether or not they are eligible for that queue; messages carry the queue and test-set ids, the profile name, the assigning user's email and the document's file name. **(2) `review/status.json` and the section `review` record.** They record the reviewer's email and every review result's free-text review note (the latest and the earlier ones of the document's current processing), which may hold personal data, and the questionnaire results of the document's current processing (answers being user input), and they sit under the document's prefix in the Output bucket, where the generic object reads serve the status object and the drafts to an Admin, Reviewer or Annotator whose scope covers the document; the section `review` record is part of the section result, which every role in the document's scope reads. **(3) Output-bucket EventBridge.** Every object event in the Output bucket — not only `status.json` — now goes to the account's default event bus, carrying object keys (document names) to any rule another workload in the account defines. The `document_reviews` reporting table also records reviewer identity, so it is queryable wherever Athena reporting is (AGT.T05). |
| **Attack Vector** | An Annotator reads announcements for queues they cannot work; a review-role caller with document read scope fetches a document's `status.json`, or any role in scope reads the section result's `review` record; a principal in the same account subscribes a rule to the default bus. |
| **Impact** | Disclosure of queue activity, profile names, document names and reviewer identities beyond the queue's audience; no document content. |
| **Likelihood** | Medium |
| **Severity** | Low |
| **Affected Components** | `idp_common/notifications/`, `idp_common/review_queues/` (`queue_defs.py`, `notify.py`, `status_object.py`), `NotificationsTable`, Output bucket notification configuration |
| **Mitigations** | The object-read operations serve a document's `review/` objects (the status object, saved drafts and their baseline copies) and a workflow case's review result only to Admin, Reviewer and Annotator (`document_scope.assert_not_review_artifact`; UI.T06). No API operation posts a message, so Inbox content comes only from platform code; a bulk Skip All Reviews job's completion notice goes to its requester only and carries counts, not document names. Reading, marking and deleting are keyed on the caller's verified identity and take no user argument, and the Inbox operations require an assigned group. A message's link must be an in-app route: the server refuses a scheme, a host or a protocol-relative form, and the UI repeats the check before rendering it as a hash route. Message bodies are rendered through `SafeMarkdown` (`rehype-sanitize`), not raw HTML, including a message the UI words from its catalog from the stored `messageKey` and `messageArgs` (`src/ui/src/components/inbox/server-messages.ts`, which falls back to the stored English text for an unknown key or arguments that do not fit it), and review notes are never put into a message, an EventBridge payload, S3 object metadata, a metric or a log line; listings (the document list, MCP `batch_status`) carry a review's result, reason and target but not its note. `NotificationsTable` is encrypted with the stack CMK, expires rows by TTL and has point-in-time recovery. EventBridge delivery from S3 carries object metadata, not object content. |
| **Residual risk / recommendation** | Address the waiting-work announcement to the queue's eligible Annotators rather than to the whole `Annotator` group. Message bodies interpolate the uploader's file name and are rendered as sanitized markdown. The sanitizer removes script, event handlers and `<style>`, loads an image only from the app's own origins or the deployment's buckets (any other image is shown as a link), and keeps a `style` attribute only for layout and typography properties with no URL-capable value (`safe-markdown-policy.ts`); it still admits external `http(s)` links, so a file name is rendered as markup — emphasis, a link — in another user's Inbox rather than as text. Rendering the interpolated name as plain text would remove that class. Whether every Output-bucket event needs to reach the default bus, rather than only the `status.json` key, is a deployment decision; a rule filtering on the key suffix bounds what a consumer receives but not what the bus carries. |
| **Evidence** | `src/ui/src/components/common/__tests__/SafeMarkdown.test.tsx::SafeMarkdown loads nothing from another origin`; `nested/api-resolvers/src/lambda/get_file_contents_resolver/test_review_data_scope.py::test_review_data_is_refused_to_a_role_that_does_not_review`; UNVERIFIED: the citations cover the renderer's resource loading and the review-data read rule; the Inbox's identity keying, the link check and the announcement recipients are not matched to a test |

### HITL.T04: Resolvers Serving Annotator Operations Hold Write Grants on Authorization and Workflow State

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HITL.T04 |
| **Category** | STRIDE: Elevation of Privilege |
| **Description** | The review resolvers are reachable by the `Annotator` and `Reviewer` groups and carry grants wider than any one of their operations needs. `TestSetResolverFunction`, which serves `claimTestSetDocument` and the test-set draft and save operations to Annotators, can now `PutItem` and `UpdateItem` on the **UsersTable** — the table `allowedTestSets` and `allowedConfigVersions` live in — because the Admin-only `assignTestSetDocuments` writes the assignee's `allowedTestSets`. It can also read the whole **ConfigurationTable** (`DynamoDBReadPolicy`), every profile's configuration including other tenants' class schemas, because `saveTestSetDocumentSection` and `saveTestSetDocumentSectionDraft` check saved labels against the class schema of the profile the labels were written under, and it can list a group's members in the user pool (`ListUsersInGroup`, the Inbox's group expansion). `ReviewQueuesResolverFunction` can `GetItem`, `PutItem`, `UpdateItem` and `Query` anywhere in the TrackingTable, read every object in the Output and Input buckets, write and delete the Output bucket's `*/review/*` keys (status objects, and the case results under `cases/` that resume a workflow step), write the Working bucket and `NotificationsTable`, list users and their groups in the user pool, and send to `DocumentQueue`, which starts a workflow execution. `BulkReviewResolverFunction`, which serves `sendToReview` and `bulkSkipAllReviews` to Reviewers, and `BulkReviewWorkerFunction`, which runs a Reviewer's job with its own role, can each read and write any `HITLTable` item, `UpdateItem` any tracking row, read every Output-bucket object and write its `*/review/*` keys, write the Working bucket, send to `DocumentQueue`, and write `NotificationsTable`; the worker also lists users and their groups in the stack's user pool, to re-read a requester's groups before each page (HITL.T05). `ReviewQueueSweeperFunction` and `TestRunSweeperFunction` can update any tracking row. |
| **Attack Vector** | A defect in one of those resolvers' Annotator- or Reviewer-callable paths — an argument used as a key without the per-object check, a missing branch guard — is steered by the caller into a write the operation was not meant to make, such as widening a user's scope, re-queueing a document, or finishing another profile's review. |
| **Impact** | A scope change on any user row, or a document re-run or status change, made with the resolver's role rather than the caller's authority. |
| **Likelihood** | Low |
| **Severity** | High |
| **Affected Components** | `TestSetResolverFunction`, `ReviewQueuesResolverFunction`, `BulkReviewResolverFunction`, `BulkReviewWorkerFunction`, `ReviewQueueSweeperFunction`, `TestRunSweeperFunction` (IAM policies in `template.yaml` and `nested/api-resolvers/template.yaml`) |
| **Mitigations** | The dispatcher's group floor admits `assignTestSetDocuments` to `Admin` only, and the resolver checks again; `updateTestSet`, which Authors may call, refuses its `claimLeaseMinutes` input (a Test Studio queue's time limit) from anyone but an Admin. Each function's Cognito grants are compared with the Cognito calls its code can reach, in both directions and scoped to the stack's user pool (`scripts/tests/test_cognito_grants.py`). The test-set resolver's label check loads a profile only within the writer's configuration scope: the set's own declared profile, otherwise a profile `allowedConfigVersions` admits, and the active profile only for an unrestricted writer; a scope it cannot resolve skips the check rather than loading a profile. Every grant is scoped to a named table, bucket, prefix or queue of this stack; the only `*` resources are `cloudwatch:PutMetricData` statements conditioned on the namespace. `states:StopExecution` on the queue processor and `states:DescribeExecution` on the sweeper are scoped to this stack's processing state machine. The finalize message is built server-side from the tracking row (HITL.T02). The bulk resolver takes the caller only from verified claims (`_caller_context`), its scope lookup fails closed, and it never reads a key, profile or job id it was given without the per-document or requester check of HITL.T05. Both the review queue and the bulk review resolvers build their caller with `review_queues.caller_scope.review_identity_from_claims`, which hands the scope lookup the email and sub **as issued**: the lookup's `EmailIndex` query matches the stored address exactly, so a lowercased address missed a mixed-case row with no `SUB#` pointer and read as unrestricted (AUTH.T07). Rule SCOPE7 in `scripts/tests/test_scope_lookup_fail_closed.py` fails on a case-changed identity reaching a lookup, and the resolvers' tests assert the value the lookup receives. `BulkReviewJobQueue` and its dead-letter queue are encrypted with the stack key, and their queue policies deny non-TLS access. |
| **Residual risk / recommendation** | IAM cannot express "this item" or "this user's own row", so a resolver's per-object correctness is the only bound on these writes (AUTH.T16). Moving the `allowedTestSets` write behind the user-management function, which already owns UsersTable writes, would take UsersTable write off a role Annotators reach. Since v0.6.16 `ReviewQueuesResolverFunction` also holds `lambda:InvokeFunction` on `ReprocessDocumentResolverFunction` (for send-back) and reads `config_revisions/*`. The invoke carries no caller identity, so the reprocess function treats it as a trusted, unscoped call; the only bound on which document it names is the review resolver's own item and scope check. That grant names the one function, and `scripts/tests/test_resolver_invoke_grants.py` fails if this role, or any other besides the REST dispatcher and the listed backend callers, can invoke any other API resolver (v0.7.0). An Annotator therefore reaches, through send-back, a reprocess capability their group is not granted directly (`reprocessDocument` is Admin and Author), bounded to the item they hold. The roles that seal page tokens hold `kms:Encrypt` on the stack key; `ListDocumentsGSIResolverFunction` and `FinetuningJobsResolverFunction` gained it only with the condition `kms:EncryptionContext:purpose = idp-page-token`. |
| **Evidence** | `nested/api-resolvers/src/lambda/bulk_review_resolver/test_index.py`; `nested/api-resolvers/src/lambda/review_queues_resolver/test_index.py`; `scripts/tests/test_scope_lookup_fail_closed.py`; `scripts/tests/test_resolver_invoke_grants.py::test_only_the_listed_roles_can_invoke_a_resolver`; `scripts/tests/test_cognito_grants.py`; UNVERIFIED: the citations cover the resolvers' group and caller checks, the claim passed to the scope lookup and which roles can invoke a resolver; no test asserts the table and bucket grants themselves |

### HITL.T05: Bulk Skip All Reviews Releases Unreviewed Output at Scale

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HITL.T05 |
| **Category** | STRIDE: Tampering, Repudiation, Denial of Service |
| **Description** | `bulkSkipAllReviews` finishes up to `MAX_JOB_DOCS` pending production reviews in one request, each completing with its unreviewed machine output, and by default resubmits each for Summarization, Evaluation and the post-processing hook. A by-profile request reaches every pending review of a profile in a submitted-date range without naming any document. So one Admin or Reviewer can release, in one action, the output review was meant to check across a whole profile, and downstream consumers receive it as finished. A large job runs in the background under the requester's recorded identity for as long as it takes, and only one job runs at a time per stack. |
| **Attack Vector** | A Reviewer, or a compromised Reviewer account, submits a by-profile bulk skip over a profile in their scope with resubmission on; or submits a series of large jobs that hold the per-stack job lock and keep `DocumentQueue` busy with resubmissions. |
| **Impact** | Many documents completed without the human check their configuration asked for, reaching every downstream consumer; delayed review work and processing for other users while a large job runs. |
| **Likelihood** | Low |
| **Severity** | High |
| **Affected Components** | `bulk_review_resolver`, `bulk_review_worker`, `idp_common/review_queues/` (`bulk_jobs.py`, `bulk_selection.py`, `review_skip.py`, `legacy_skip.py`, `notify.py`), `BulkReviewJobQueue`, `HITLTable` job rows |
| **Mitigations** | **Who.** `bulkSkipAllReviews`, the four job operations and `sendToReview` are `Admin` and `Reviewer` only, at the dispatcher and again in `bulk_review_resolver` (`_FIELD_GROUPS`) before any work, the same roles that may skip one review (`skipAllSectionsReview`). **What.** A by-profile request is refused unless the profile is in the caller's `allowedConfigVersions`, before any document is read (`_enforce_scope`, `assert_profile_in_scope`); a selection is classified per document (`review_skip.classify`): a document outside the caller's scope or unknown is `NOT_PERMITTED`, a Test Studio document is excluded, a queue item claimed by someone else or a legacy review owned by someone else is `HELD_BY_OTHER` for a non-Admin, and one still processing or already finalizing is left alone. The dry run uses the same classification, so its counts match the run. **While it runs.** A background step rebuilds the requester from the job row and intersects the scope recorded at submission with the requester's current scope, looked up by the recorded Cognito `sub` and the requester's address as issued, `RequesterIssuedEmail` (`BulkSkipService._caller_for`, the worker's `_scope_resolver`), never the lowercased display address; a by-profile job whose profile has left that scope fails as `scope_revoked`, a non-Admin job recorded without the issued address fails as `resubmit_required` before any document is touched, and a failed lookup fails the step rather than widening it. The requester's Cognito groups are read again before every page (`BulkSkipService._role_refusal`, the worker's `_role_resolver`): a job whose requester's account is gone or disabled, who no longer holds Admin or Reviewer, or who no longer holds Admin for a job submitted as one, stops as `role_revoked`, and a role that cannot be read defers the step, three failed reads in a row stopping it as `role_check_failed`. Retried pages neither skip nor count a document twice (conditional per-document result puts). **Accountability.** A reason from a fixed list is required, each document's skip goes through the queue's finalize path with the `skipped` disposition or the legacy skip, both recorded in review history, `BulkReviewOutcomes` counts every outcome, and the requester is told in their Inbox when the job ends. A Reviewer reads, cancels and deletes only the jobs they requested (`RequesterKey` from verified claims); another user's job reads as not found, and an active job cannot be deleted. **Volume.** One job runs at a time per stack (a lock row), the worker's event source mapping has a maximum concurrency of two, and a job advances one page per step, paced against `DocumentQueue` depth. |
| **Residual risk / recommendation** | A Reviewer can skip every pending review of any profile in their scope in one action with no second approver; the reason and the requester are recorded, but nothing prevents it. A background job reads the requester's groups again before each page, so a Reviewer removed from the group mid-job stops it at the next page, and a scope narrowed mid-job narrows it; the page that is running when the change is made still finishes (up to 25 documents), and an Admin can cancel any job. Because one job runs at a time per stack, a large job delays every other requester's job. |
| **Evidence** | `nested/api-resolvers/src/lambda/bulk_review_resolver/test_index.py`; `nested/api-resolvers/src/lambda/bulk_review_worker/test_index.py`; `lib/idp_common_pkg/tests/unit/review_queues/test_review_skip_eligibility.py`; `lib/idp_common_pkg/tests/unit/review_queues/test_bulk_jobs.py`; UNVERIFIED: the citations have not been matched to each listed mitigation, and the behaviour has not been exercised against a live deployment |

### HITL.T06: Routing Rules and Run Options Decide Which Documents a Person Reviews

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HITL.T06 |
| **Category** | STRIDE: Tampering, Elevation of Privilege |
| **Description** | Since v0.6.16 a profile's **routing table** decides whether a processed document is held for review and in which production queue. A rule tests extracted values, confidence-alert counts, missing required fields, failed extractions, the document's classes and policy-rule verdicts, and its outcome is a queue, *continue* (finish without review) or *reject*. New stacks turn Review Routing on (`hitl.enabled`) in the profiles they create. So the decision that a person checks a document is now configuration, evaluated over values the document's author influences, and it can be changed through three routes: the routing table, the profile's other settings that feed it (`hitl.enabled`, the confidence threshold, whether Assessment and Policy Rule Validation run), and a reprocess request that starts at a later step or skips the optional steps (Assessment, Policy Rule Validation, Summarization, Evaluation). A routing table can also be imported from DMN XML, which the server parses (`convertRoutingDmn`). |
| **Attack Vector** | An Author changes a profile so that fewer documents raise the signals routing reads — lowers the confidence threshold, disables Assessment, changes the classes or extraction settings — or reprocesses a document with Assessment and Policy Rule Validation skipped, so the new extraction carries no alerts for the built-in rules to act on. An Admin writes a rule whose *continue* outcome matches a value an uploader controls, so a crafted document finishes unreviewed. A caller submits a DMN document built to exhaust the parser. |
| **Impact** | Documents a deployment means to have checked by a person finish with their unreviewed machine output, reaching every downstream consumer as complete; a malformed DMN upload ties up a resolver. |
| **Likelihood** | Low |
| **Severity** | High |
| **Affected Components** | `idp_common/review_queues/` (`routing_step.py`, `routing.py`, `reasons.py`, `routing_dmn.py`), `idp_common/decision_tables/` (`dmn.py`, `sfeel.py`), `idp_common/run_plan/`, `configuration_resolver` (`_admin_settings_write_guard`, `convertRoutingDmn`, `testRoutingTable`), `reprocess_document_resolver`, `RoutingFunction` |
| **Mitigations** | **Who writes routing and the review gate.** Only an Admin can change a profile's `routing` and `hitl` sections, or its other Admin-only settings (`idp_common/config/admin_settings.py`: the malware-scan policy, the hook-only model policy, the pipeline hooks, value protection and every field naming a function a step invokes): the configuration resolver compares them before and after every save, restore, reset and Save as, and refuses a non-Admin's change (`_admin_settings_write_guard`). Queue creation, editing and deletion, `testRoutingTable` and `getReviewQueueReferences` are Admin-only. **How rules are evaluated.** Conditions are S-FEEL unary tests read by a hand-written parser with no `eval`, `exec` or expression interpreter, and a table is bounded (100 rules, 8 conditions, 256-byte cells). A table that cannot be evaluated sends the document to the Default queue rather than letting it continue, and the number of consecutive placements before a document continues is clamped to 1–10. **DMN.** Both the server operation and the CLI parse with `defusedxml` and `forbid_dtd=True` after a size check (512 KB on the server), so DTDs, entity declarations and external entities are refused; `convertRoutingDmn` saves nothing. **Reprocess options.** `reprocessDocument` and `getReprocessOptions` are Admin and Author only and check the target profile and each document's last profile against the caller's scope; the start step and skips are validated server-side (`RunPlan`), internal start points are refused for ordinary runs, and an invalid run plan on a queue message is ignored and the run starts from the beginning. Test Studio documents never enter a production queue. |
| **Residual risk / recommendation** | The routing table and the review switch (`hitl`) are Admin-only, but the settings that produce the table's inputs are not: an Author who may edit a profile can change its classes, its extraction and assessment settings and the steps it runs, which changes the values the built-in rules read, so the reprocess skip options give an Author nothing a profile edit does not, and both are recorded only as a configuration revision or a run origin. If review is a control a deployment relies on, treat profile edit rights as part of it, or restrict Author access to the profiles concerned. A rule's correctness is the Admin's responsibility, and its inputs are values extracted from the document, so a *continue* rule keyed on extracted content is a decision the uploader can influence by design (PM.T01, PM.T03). After the placement cap, a document that has been reviewed continues without further review. A document whose `submission-source` metadata names the Test Studio producer, or whose key lies under a Test Studio run's folder, is exempt from routing; setting that metadata needs direct write to the Input bucket, and an upload into a run's folder through the API is refused (UI.T02). |
| **Evidence** | `nested/api-resolvers/src/lambda/configuration_resolver/test_routing_guard.py`; `nested/api-resolvers/src/lambda/configuration_resolver/test_admin_settings_guard.py`; `lib/idp_common_pkg/tests/unit/decision_tables/test_dmn_io.py`; `lib/idp_common_pkg/tests/unit/decision_tables/test_sfeel.py`; `lib/idp_common_pkg/tests/unit/review_queues/test_routing_step.py`; `nested/api-resolvers/src/lambda/reprocess_document_resolver/test_results_shape.py`; UNVERIFIED: the citations cover the routing write guard, DMN parsing, rule evaluation and the reprocess resolver's results; the placement cap, the fail-to-Default behaviour and the run-plan validation are not matched to a test, and nothing has been exercised against a live deployment |

### HITL.T07: The Document History Keeps Review Notes and Edited Values for the Document's Retention

| Attribute | Value |
|-----------|-------|
| **Threat ID** | HITL.T07 |
| **Category** | STRIDE: Information Disclosure, Tampering, Repudiation |
| **Description** | Every document now has a server-written history in the TrackingTable (`doc#<key>` / `hist#…` items, `idp_common.document_history`): every review event of every cycle with its review result and free-text review note, every field edit with its value before and after, uploads, runs, reprocessing and page edits, each with the acting user's email. Entries survive Reprocess, Process Changes and re-upload and are kept for the tracking row's retention, so a note or a corrected value a later run replaced is still readable. `listDocumentHistory` returns them, notes included, to **any assigned group** whose scope covers the document, including Authors and Viewers, who cannot open a review item. Field edits outside a review queue are now saved by the server (`saveDocumentSectionEdits`, Admin and Author) instead of a browser upload, and `validateRoutingCondition` parses a caller-supplied condition. |
| **Attack Vector** | A Viewer in scope reads the review notes and the values before correction of a document; a writer Lambda's grant is used to write or overwrite history items; a client tries to write a history entry or forge an edit's author; a caller sends an oversized condition to the validator. |
| **Impact** | Review notes (which may hold personal data) and superseded values disclosed to every role in the document's scope; a misleading audit trail if entries could be forged; a resolver tied up by a large input. |
| **Likelihood** | Low |
| **Severity** | Medium |
| **Affected Components** | `idp_common/document_history/`, `document_versions_resolver` (`listDocumentHistory`), `process_changes_resolver` (`saveDocumentSectionEdits`), `configuration_resolver` (`validateRoutingCondition`), the history writers listed in `scripts/tests/test_document_history_wiring.py` |
| **Mitigations** | **Reads.** `listDocumentHistory` runs the same `require_document_scope` and hidden Test Studio run-document checks as `listDocumentVersions`, is `ANY_GROUP` (never `ANY`), and seals its page token to the operation, the caller and the document. One paginated query per page, no scan. **Writes.** No API operation writes an entry: the server writes them, the actor taken from verified claims or the workflow, so a client cannot add, change or delete one. Queue entries are written in the transaction that writes the queue's own history item; other writers use a conditional put on a deterministic key, so a retry does not duplicate an entry. Entries never carry the attributes the TrackingTable's indexes key on, the GSI backfill now skips non-row items, and every delete path removes them with the document. **The edit save.** `saveDocumentSectionEdits` checks document scope, refuses a document a queue manages or one still processing, rejects a stale base (sha256 of the loaded text) and writes with `If-Match`; the server builds the section's `_editHistory` and writes the section's stored review record rather than one sent with the save, so the browser no longer uploads section results for an edit; a change to a part of the section result outside its extracted values (`document_class`, `metadata`) is written and recorded with the keys it changed. `processChanges` accepts a page edit's text or confidence location only under that page's own location in the Output bucket and refuses any other before writing. **Notes.** A history write failure is logged without its details; notes never reach a log line, a metric, an event or an Inbox message. **Validate.** Admin only; the condition is capped at 4 KiB and the class lists at 1 MiB, it reads and writes nothing, and it uses the same parser as a save. |
| **Residual risk / recommendation** | Every role in a document's scope reads its review notes by design (a decision recorded in IDP-0015's requirement); a deployment that keeps sensitive content in notes should narrow profile scope rather than rely on the history being hidden. DynamoDB policies cannot restrict a sort-key prefix, so each writer's `PutItem` is table-wide; the history writers' correctness is the bound on what they write (as HITL.T04). The SDK's `document.get_history` reads with the operator's AWS credentials, which Cognito scope does not govern. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/lambdas/test_document_versions_resolver.py::TestDocumentHistory::test_history_scope_refused`; `lib/idp_common_pkg/tests/unit/lambdas/test_save_document_section_edits.py`; `lib/idp_common_pkg/tests/unit/document_history/test_store.py::TestStore::test_failed_write_logs_no_details`; `scripts/tests/test_document_history_wiring.py`; `nested/api-resolvers/src/lambda/configuration_resolver/test_validate_routing_condition.py`; UNVERIFIED: the citations cover scope refusal, the edit save's guards, the no-details failure log, the writers' grants and the validator's caps; nothing has been exercised against a live deployment |

## 4. Security Controls Summary

| Control | Implementation | Threats Mitigated |
|---------|---------------|-------------------|
| **Group floor and default deny** | Dispatcher `authz.py`; queue administration, supervisor operations and routing-table writes `Admin` only; item operations, including send-back, `Admin`, `Reviewer` and `Annotator`; Send to review and bulk Skip All Reviews `Admin` and `Reviewer` | HITL.T02, HITL.T04, HITL.T05, HITL.T06 |
| **Per-item profile scope** | `ReviewQueueService._sees` (`scope_allows` on the item's own profile) in every per-item operation, every listing and, for a scoped caller, every queue count, with scoped reads starting from `QueueProfileIndex`; assignees and the `listAnnotators` answer judged by the item's queue and profile; `review_skip.in_scope` on each document of a Send to review or bulk skip, and `assert_profile_in_scope` on a by-profile bulk request | HITL.T01, HITL.T05 |
| **Bulk job bounds** | Requester-only job reads and changes; scope re-checked at every background step and the requester's groups before every page (`role_revoked`); one job per stack; paced against `DocumentQueue` | HITL.T05 |
| **Conditional writes** | Version plus `Status`/`OwnerKey`/lease conditions on every item write | HITL.T02 |
| **Server-built finalize** | Message body from the tracking row; token validated by shape and used as the execution name | HITL.T02, HITL.T04 |
| **Single write path in review** | Legacy review operations, `uploadDocument` and `processChanges` refuse a document a queue manages | HITL.T02 |
| **Self-scoped Inbox** | Partition key from verified claims; no posting operation; in-app links only, checked server- and client-side; sanitized rendering | HITL.T03 |
| **Encryption and retention** | `HITLTable` and `NotificationsTable` on the stack CMK; Inbox TTL and per-user cap | HITL.T03 |
| **Bounded rule evaluation** | S-FEEL parser with no interpreter, table limits, fail to the Default queue, DMN parsed with `defusedxml` and DTDs forbidden | HITL.T06 |
| **Server-written document history** | Entries written only by platform code (queue entries in the queue's own transaction, others by conditional put); read through `listDocumentHistory` with document scope and the Test Studio rule; sealed page tokens; deleted with the document | HITL.T07 |
| **Server-side field-edit save** | `saveDocumentSectionEdits`: scope, queue-managed and in-flight refusals, sha256 stale check and `If-Match`; server-built `_editHistory` | HITL.T02, HITL.T07 |
| **Stack-scoped grants** | Named resources only; state-machine actions scoped to this stack's processing state machine | HITL.T04 |

## 5. Open Items

| Item | Threat | Status |
|------|--------|--------|
| Waiting-work announcements reach every Annotator, not the queue's eligible ones | HITL.T03 | **Open** |
| Drafts are not validated against the section schema | HITL.T02 | **Open** — recommendation |
| UsersTable write on a role Annotators reach | HITL.T04 | **Open** — recommendation |
| A Reviewer can bulk-skip a whole in-scope profile with no second approver | HITL.T05 | **Open** — recorded and attributable, not prevented |
| Review notes in the document history are readable by every role in the document's scope | HITL.T07 | **Accepted** — by design; narrow scope where notes are sensitive |
| An Author who may edit a profile can change the settings that feed routing (threshold, Assessment, classes), or reprocess skipping the steps that feed it; the routing table and the review switch are Admin-only | HITL.T06 | **Open** — by design; restrict profile edit rights where review is relied on |
