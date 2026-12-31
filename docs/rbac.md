---
title: "Role-Based Access Control (RBAC)"
description: "Server-side role enforcement at the API layer, UI controls, and configuration-profile scoping"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Role-Based Access Control (RBAC)

## Overview

The GenAI IDP Accelerator implements a comprehensive Role-Based Access Control system with **server-side enforcement** at the API layer, supplemented by UI-level navigation and action controls for a clean user experience. It also supports **configuration-profile scoping** to restrict non-admin users to specific [Configuration Profiles](configuration-profiles.md) (use cases).

> **Terminology.** A **Configuration Profile** is what earlier releases called a
> "config version"; a **revision** is an immutable snapshot of one profile's
> configuration. The stored field is still named
> `allowedConfigVersions` for compatibility, and it scopes **profiles**.


https://github.com/user-attachments/assets/a1e9ce1a-1b2e-4e98-a387-d2e48d7e557d



## Roles

Each role is a Cognito User Pool group (the `AWS::Cognito::UserPoolGroup` resources in `template.yaml`):

| Role | Cognito Group | Description |
|------|--------------|-------------|
| **Admin** | `Admin` | Full access to all operations including user management and pricing |
| **Author** | `Author` | Read + write access to documents, configuration, tests, discovery |
| **Reviewer** | `Reviewer` | HITL review operations + limited document visibility. A Reviewer-only console (Home: Inbox, Tasks, Queues; Deployment Info). Works every Production review queue (Home: Tasks, Queues), within their `allowedConfigVersions`: claims, saves, finishes and skips its items, as an Annotator does, with no Admin assignment needed. Works Production review queues only: Test Studio queues, labelling and test-set file reads are for Admins, Authors and Annotators |
| **Viewer** | `Viewer` | Read-only access to documents, configuration, agent chat |
| **Annotator** | `Annotator` | Works the review queues that list it in **Eligible Annotators**, Production and Test Studio, claiming their items or taking those an Admin assigns to it: production review items (save, skip, complete, send back, reject) and Test Studio documents (annotate, complete). A minimal console (Home: Inbox, Tasks, Queues; Deployment Info), with no Document List and no configuration pages. No test sets outside its `allowedTestSets`; its document reads are answered within its configuration-profile scope, as for every role. See [Annotators and review queues](#annotators-and-review-queues). |

### PiiRevealer: real values in place of PII tokens

`PiiRevealer` is a Cognito group that grants a **permission, not a role**. It lets its
members turn on **Show real values** in the section editor for documents processed in
the PII Anonymization extension's
[tokenize-and-restore mode](extensions/pii-anonymizer.md#tokenize-and-restore-mode),
whose fields otherwise show tokens such as `[PII_NAME_0001]`.

- **It needs a role as well.** The two operations behind the view,
  `revealProtectedValues` and `protectReviewEdits`, require Admin, Author or
  Reviewer, and the resolver then requires `PiiRevealer` on top. A user who holds only
  `PiiRevealer` has no role and sees the "no role yet" page.
- **It is not part of `ANY_GROUP`.** Its resource in `template.yaml` carries
  `Metadata: idp:group-kind: capability`, and the RBAC manifest generator leaves capability
  groups out of the "any role" floor, so holding it admits no operation by itself.
- **Every reveal is checked and recorded.** The resolver checks the document against the
  caller's configuration-profile scope, refuses a Test Studio run's document to a
  caller without Test Studio (see [Test Studio run documents](#test-studio-run-documents)),
  and requires the document's profile to name a
  value-protection provider (`value_protection` in the configuration). The provider
  records each reveal and each edit conversion, with the caller's Cognito `sub` and no
  values.
- **Assign it in Cognito or from the IdP.** With an external IdP, set
  `ExternalIdPPiiRevealerGroupName`; the pre-token trigger then syncs membership at each
  fresh sign-in. Without it, add users to the group in the Cognito console.

### Multi-Group Support

Users can belong to multiple groups. Permissions are the **union** of all group permissions. For example, a user in both `Author` and `Reviewer` groups can both write documents and perform HITL reviews.

### Group names

A group name must not contain a comma, whitespace, a square bracket (`[` or `]`) or a double quote (`"`). The `cognito:groups` claim reaches the server as a string an authorizer builds from the list: the REST API's Cognito authorizer joins the names with commas (`Admin,Reviewer`), and the HTTP API JWT authorizer that extension backends use sends `[Admin Reviewer]`. Every reader parses that string with `idp_common.cognito_groups.groups_from_claim`, which also reads a JSON-encoded list (`["Admin","Reviewer"]`), so those characters are syntax there: a group named `Admin,Reviewer` would read as the two groups `Admin` and `Reviewer` and be granted what both grant. Cognito itself allows them, so keeping to letters, digits, hyphens and underscores is up to the administrator who creates a group in the Cognito console or API. The groups the stack creates follow the rule, and `scripts/tests/test_cognito_groups_vendored.py` checks them. The external identity provider mapping (`ExternalIdP*GroupName`) only adds users to those groups, so an identity provider's own group names never reach the claim.

## The Annotator Role

`Annotator` exists so ground-truth labeling can be delegated to people who should
not see the rest of the deployment. It is the only role whose access is granted
per-object rather than per-feature: an Annotator reaches a test set only when it is
in their `allowedTestSets`, and a Production review queue only when the queue lists
them, so an Annotator with neither has no review work at all.

**What an Annotator can reach in Test Studio**

| Operation | Purpose |
|---|---|
| `getAnnotationQueue` | Their worst-first review queue for one assigned set |
| `getTestSetDocuments` | The documents and label state of an assigned set |
| `estimateReviewEffort` | The "what your review is buying" panel in the workspace |
| `openTestSetAnnotationDraft` | Open the set version an annotation session commits to |
| `reextractTestSetDocument` / `getDraftLabelJob` | Re-run extraction after correcting a document's class, and follow it to its outcome |
| `updateTestSetDocumentSections` | Correct an assigned document's page grouping and section classes |
| `claimReview` / `releaseReview` / `completeSectionReview` | Claim a document and apply corrected labels |
| `saveTestSetDocumentSection` / `saveTestSetDocumentSectionDraft` | Apply labels to authored ground truth; save a section's changes as a draft, which is not reviewed and starts nothing |
| `listInboxMessages` and the other Inbox operations | Their own Inbox messages and mute settings (every role has an Inbox) |

The review-queue operations, Production and Test Studio, are listed under
[Annotators and review queues](#annotators-and-review-queues).

Everything else in Test Studio — creating sets, publishing versions, generating
draft labels, resetting labels, deleting — stays Admin/Author. `skipAllSectionsReview`
is deliberately excluded: marking a document reviewed without opening it is the set
owner's decision, not an annotator's.

**Two-layer enforcement.** Group membership only reaches the operation; every one
of the above additionally asserts the target test set is in the caller's
`allowedTestSets`. The check is centralized in
`idp_common/testset_scope.py::assert_can_access_test_set` and **fails closed** — an
unreadable users record, a missing attribute, or an empty list all deny an Annotator.
Admins and Authors own the test sets and are not test-set scoped; any other caller,
a Reviewer included, is refused. Reaching a
test-set operation is never the same as being allowed to see a given set.

For `claimReview`, `releaseReview` and `completeSectionReview` the scope is resolved
from the document rather than an argument: a review document carries the `TestSetId`
it came from, and an Annotator attempting a document with no `TestSetId` (a production
document) is refused outright. An Annotator works production review through the
review-queue operations instead. The reverse holds for a Reviewer who is not also an
Admin, Author or Annotator: `claimReview`, `releaseReview`, `skipAllSectionsReview`,
`saveSectionReviewEdits`, `completeSectionReview`, `processChanges`,
`getProcessChangesPlan` and `updateDocumentSections` refuse them a document a Test
Studio run submitted, recognised by any of the three markers described in
[Test Studio run documents](#test-studio-run-documents), not by `TestSetId` alone,
and a key no document is tracked under, with the same refusal.

**Where membership and scope come from.** The `Annotator` group itself can be
assigned in User Management or from an external IdP group claim, by setting
`ExternalIdPAnnotatorGroupName` — see
[external-idp.md](external-idp.md#annotators-and-the-allowedtestsets-scope).
`allowedTestSets` never comes from the IdP: an Admin sets it in User Management, and
listing an Annotator on a Test Studio queue, or assigning them one of its documents,
adds that set. So a federated Annotator holds the role with an empty test-set scope,
denied every test set, until an Admin does one of those.

**Scope caching.** Lookups are cached briefly per Lambda container. The TTL is
asymmetric on purpose: a populated scope is held for 5 minutes (bounding how long a
revoked annotator keeps access), while an empty scope is held for only 10 seconds,
so granting a new assignment takes effect almost immediately rather than leaving the
user locked out for the full TTL.

## Annotators and review queues

[Review queues](./review-queues.md) are worked by the Annotators listed on them and,
for Production queues, by every Reviewer. An Annotator claims an item from one of their
queues, or an Admin assigns it to them; a Reviewer claims their own items and is never
assigned them (`reassignReviewItem` refuses a Reviewer). A Reviewer has the same
Production review-queue operations as an Annotator (`getMyReviewQueues`,
`listReviewQueueItems`, `listMyReviewWork`, `getReviewItem`, `claimReviewItem`,
`claimNextReviewItem`, `releaseReviewItem`, `saveReviewDraft`, `completeReviewItem`,
`rejectReviewItem`, `sendBackReviewItem`, `getReviewCompletionPlan`), within their
`allowedConfigVersions`. A Reviewer works
Production review queues only: Test Studio queues, labelling and test-set file reads
are for Admins, Authors and Annotators, so a Reviewer who labels test sets also needs
the Annotator role.

- **What an Annotator can call.**
  - Their queues: `getMyReviewQueues`, `listReviewQueueItems`, `claimReviewItem`,
    `claimNextReviewItem` and `releaseReviewItem` (Release) for Production queues, and
    `listTestSetQueues` and `claimTestSetDocument` for Test Studio queues. Each is
    limited to the queues that list the caller (otherwise `NOT_A_MEMBER` or
    `NOT_ELIGIBLE`), and only the holder may release an item (`NOT_LEASE_HOLDER`).
    `claimTestSetDocument` is Annotator-only, at the gateway as well as in the
    resolver: Admins assign test-set documents (`assignTestSetDocuments`) rather than
    claim them, and Reviewers work Production queues only. A user in both Admin and
    Annotator may claim.
  - Within those queues, an Annotator with `allowedConfigVersions` sees and works only
    the Production items whose own profile is in that scope, in every listing as well
    as when an item is opened or claimed. A listing's page token names nothing outside
    that scope either (see [Page tokens](#page-tokens)).
  - Their work: `listMyReviewWork`, `getReviewItem`, `saveReviewDraft`,
    `completeReviewItem`, `rejectReviewItem`, `sendBackReviewItem` and
    `getReviewCompletionPlan`. `getReviewItem`
    is read-only for an item the caller doesn't hold; saving and the dispositions need
    the claim. `sendBackReviewItem` withdraws the review and has the document processed
    again. It takes the document, the review cycle and an optional note, and no start
    step: the run starts at classification, or at the beginning in Blueprint mode and for a
    document whose page text is missing, and a request that names a step is refused
    as a bad request. The service accepts it only from the item's holder (or an
    Admin), and then queues the run itself, so a reviewer who may send a document back
    does not need the Admin or Author role that `reprocessDocument` requires.
  - `getReviewCompletionPlan` is the read behind the dialog that finishes a review.
    It answers what completing the review, and what sending the document back, would
    run: the step each run starts at, every step with whether the run does it, and
    the sections extracted again. It returns step ids, labels and section ids, and no
    document content. It is refused for anyone but the item's holder
    (`NOT_LEASE_HOLDER`), except an Admin on an item that is open or assigned; for an
    item in another state or of another review cycle; and for an item whose profile
    is outside the caller's `allowedConfigVersions`. `getReviewItem` also admits the
    queue's other members; this read does not.
  - `listMyTestSetTasks` and the Test Studio annotation operations for the test sets
    in its `allowedTestSets`. A test-set save, made with `updateTestSetDocumentSections`,
    `completeSectionReview`, `saveTestSetDocumentSection` (documents with no review
    copy, such as authored ground truth) or `saveTestSetDocumentSectionDraft` (a draft,
    which is not reviewed and starts nothing), and a `releaseTestSetDocument`, are
    accepted only from the document's assignee; Admins and Authors are exempt. An
    Author is refused every write to the labels of a document with a review copy,
    whose completion (`completeSectionReview`) excludes Authors: the draft, the
    section save, the page grouping and class save (`updateTestSetDocumentSections`)
    and the re-extract after a class correction (`reextractTestSetDocument`), and a
    `generateDraftLabels` that forces a `documentClass`, which is that re-extract. A
    forced class or section grouping reaches a run only through those two operations:
    `startTestRun` refuses `documentClass` and `documentSections`, which its input does
    not declare, with 400. `saveDocumentSectionEdits` refuses a caller who is not an
    Admin a Test Studio run's document, because completing that document's section
    review writes the edited section into the test set's ground truth. The
    label's `_editHistory` is server-owned: a trail sent with a save is discarded, and
    the page grouping save and the re-extract each add an entry naming the caller.
  - `updateDocumentSections` (Edit Page Grouping) on a document of a test set in its
    `allowedTestSets`, or on a production document while it holds the document's
    review-queue item within its `allowedConfigVersions`; and `getConfigVersion`, which
    answers it with the profile's class names and descriptions only, for the class
    dropdown.
  - The operations every role gets: its own profile (`getMyProfile`, `ANY`), and the
    Inbox and document reads (`ANY_GROUP`).
- **What is Admin-only.**
  - Review Management: `listReviewQueues`, `createReviewQueue`, `updateReviewQueue`,
    `deleteReviewQueue`, `updateTestSetQueue`, `listAnnotators`,
    `getReviewQueuesOverview`, and `listTestSetQueues` across every set.
  - Review routing: `testRoutingTable` (run a routing table on a processed document;
    it reads the document and changes nothing) and `getReviewQueueReferences` (which
    profiles' routing rules send documents to a queue). Changing a profile's routing
    rules, its human-review settings or its other Admin-only settings is Admin-only
    too, although `updateConfiguration` admits Authors: see
    [Routing rules and other Admin-only settings](#routing-rules-and-other-admin-only-settings).
  - Assignment: `reassignReviewItem` (assign), `takeOverReviewItem` (take an item
    assigned to someone else), `forceReleaseReviewItem` (unassign),
    `assignTestSetDocuments`, `unassignTestSetDocuments`.
  - `moveReviewItem`, `skipReviewItem` (Skip review) and `renewReviewLease`.
- **What scopes it.**
  - A queue's **Eligible Annotators** list is its membership: an Annotator sees,
    claims and is assigned only in queues that list them. An empty list means no
    Annotators; Admins work every queue.
  - Only members of the Cognito `Annotator` group can claim a Test Studio document or
    be assigned work. An Admin can claim and work Production items without being an
    Annotator; a user who is Admin and Annotator can also be assigned. Both the
    production and the Test Studio checks use the group, not the UsersTable persona.
  - The owner key is taken from the verified claims. An Annotator keeps the items
    they hold even after being taken off a queue's list.
  - `allowedConfigVersions` limits which profiles' Production items an Annotator
    can work.
  - Listing an Annotator on a Test Studio queue, or assigning them one of its
    documents, adds the test set to their `allowedTestSets`. Taking them off the
    list doesn't remove it.
- **What the console shows.** Every signed-in user has **Home** first in the
  navigation, with their **Inbox**, and the notifications bell; the Inbox operations
  are `ANY_GROUP`, scoped to the caller's own messages. A user in `Annotator` also
  has **Tasks** and **Queues** under Home, and a user whose only app group is
  `Annotator`, or a `Reviewer` with no `Admin`, `Author` or `Viewer` group, sees exactly
  that: Home (Inbox, Tasks and Queues) and Deployment Info, plus a document's
  edit page (`#/documents/<document>/edit`), which Tasks and Inbox messages link to.
  Both land on Home › Tasks. For an Annotator-only user the rest of the documents app
  isn't routed; a Reviewer-only user's Document List is out of the navigation but still
  routed, its documents filtered server-side to the caller's scope as for every role. Navigation is
  a convenience, not the boundary: every queue operation applies the caller's
  `allowedConfigVersions` to each item. **Review Studio › Review Management** is
  Admin-only.
- **Legacy HITL.** The Reviewer role works its operations (`claimReview`,
  `releaseReview`, `completeSectionReview`, `skipAllSectionsReview`,
  `saveSectionReviewEdits`) on production documents only; `saveSectionReviewEdits` is
  not open to Annotators. `claimReview` and `releaseReview` refuse a finished review
  (`REVIEW_FINISHED`) for every role, `claimReview` also refuses a document no
  review was raised on (`NO_REVIEW_PENDING`) for every role, and
  `skipAllSectionsReview` refuses a caller
  who is not an Admin unless a review was raised on the document and has not
  finished (`REVIEW_FINISHED`, `NO_REVIEW_PENDING`), which is where the web UI offers
  **Skip All Reviews**. Bulk Skip All Reviews (`bulkSkipAllReviews`) applies that rule to
  every role, Admins included, skips a production review-queue item only when it is
  waiting or is the caller's own claim (any claim for an Admin), refuses a review
  another reviewer holds for a caller who is not an Admin (**Held by another
  reviewer**), and never skips a Test Studio document. Bulk Skip All Reviews and
  `sendToReview` recognise one as the document reads do (see
  [Test Studio run documents](#test-studio-run-documents)) and report it as
  **Test Studio excluded**, for every role.
  On a production document `completeSectionReview` refuses a finished review
  (`REVIEW_FINISHED`) for every role, and for a caller who is not an Admin requires
  owning the review, as `saveSectionReviewEdits` does. A Test Studio review copy is
  exempt from both, because correcting a reviewed label into the set's next version
  happens after its review finished; the set's assignee rule applies there instead.
  For every role, `completeSectionReview` and `processChanges` refuse documents that
  are in a production review queue (`QUEUE_MANAGED`), and `uploadDocument` refuses a
  page's text of such a document (`<document>/pages/<n>/result.json` in the Output
  bucket). `uploadDocument` never writes a section result, in any state; section
  results are written through `saveDocumentSectionEdits`. For a Reviewer who is not an Admin, `processChanges` also requires
  owning the document's open review, refuses a finished review or a document that is
  still processing, and applies the caller's `allowedConfigVersions`.
  `getProcessChangesPlan`, the read behind the confirmation of **Process Changes**
  on a direct edit, is for Admins and Reviewers and refuses what `processChanges`
  refuses: a document in a production review queue (`QUEUE_MANAGED`), a document
  outside the caller's scope, a Reviewer who does not own the document's open
  review, and, for every caller, a document that is being processed or that the
  malware scan holds. It answers where the run would start and its steps, starts no
  run and writes nothing.
- **Residual access.** Like every role, an Annotator can call `listDocuments`,
  `getDocument` and the object-read operations (`getFileContents`,
  `getFilePresignedUrl`, `getFilePresignedUrls`) for any document in its
  configuration-profile scope, which is every document when it has none, although its
  console offers no Document List. Test Set bucket objects are read only for the test
  sets in its `allowedTestSets`. The review pages are a convenience, not the security
  boundary.

## Test Studio run documents

A Test Studio run copies its test set's documents into the pipeline under a
`<test_run_id>/` prefix, where each copy is processed and tracked like any other
document. Those documents, their evaluation reports and the ground truth staged for
them in the Evaluation Baseline bucket belong to Test Studio, so a caller who holds
none of the groups that have Test Studio (Admin, Author and Annotator) is not shown
them and cannot read them. In practice that is a Viewer, a Reviewer, or a user who
holds only those two. An Annotator keeps them, because the review copies Test
Studio labelling works on are documents of this kind.

The server recognises a test-run document by any one of three things:
`TestSetId` is set on its tracking row, `SubmissionSource` is `test-studio`, or the
first folder of its key names a test run that has a `testrun#<id>` record in the
tracking table. Only the test runner writes that record, so a customer folder that
happens to look like a run id is not mistaken for one. The rule and the group list
are in `idp_common/testrun_documents.py`, which the two document-list resolvers and
the object-read resolver vendor because their images do not include `idp_common`.

For a caller without Test Studio:

- **Listings leave them out.** `listDocuments` and `getDocumentCount` return an
  empty Test Studio view (`view: TEST`), and the production view leaves out a row
  under a test run's folder that the GSI backfill has not yet moved to the
  test-document partition. `listDocumentsByDateRange` and
  `lookupDocumentsByAttribute` leave them out of every page. `listDocumentsDateHour` and `listDocumentsDateShard` return index rows that
  carry nothing to filter on, so they are declared for Admin, Author and Annotator
  and refuse everyone else. One gap remains in the production view's count:
  `getDocumentCount` does not apply the key rule, so it still counts a run's row
  that the backfill has not moved, although the list beside it does not show that
  row. Applying it would cost a run-record read per distinct folder on every page
  the count reads, and would turn an unscoped caller's DynamoDB `COUNT` into a
  bounded, possibly approximate tally.
- **Reads refuse them**, with the refusal an out-of-scope document gets:
  `getDocument`, `listDocumentVersions`, `getDocumentVersion`,
  `compareDocumentVersions`, `getStepFunctionExecution`, the Error Analyzer agent's
  document tools (see [Agent tools answer as the caller](#agent-tools-answer-as-the-caller)),
  the MCP `get_results` tool,
  and the three object-read operations (`getFileContents`, `getFilePresignedUrl`, `getFilePresignedUrls`) for
  any Input, Output or Evaluation Baseline object the document owns, which includes
  its evaluation report and its staged ground truth. The three object-read operations
  also refuse an object in those buckets that no tracked document owns, wherever it
  is stored, so an object under a run's folder whose document row is gone and a
  missing object anywhere else get the same 403; the one store they serve outside a
  document is a workflow case's review result under the Output bucket's `cases/`
  folder, which a Reviewer reads. `getDocument`,
  `listDocumentVersions`, `getDocumentVersion`, `compareDocumentVersions`,
  `listDocumentHistory`, a document chat turn, `revealProtectedValues`,
  `protectReviewEdits`, the Error Analyzer agent's document tools and the Analytics
  agent's section search refuse a key no document is tracked under too, wherever it is, with the same message, so the answer says
  neither which test-run documents nor which runs exist. `getStepFunctionExecution`
  answers a name no execution has with the refusal an out-of-scope execution gets,
  for the same reason, to every caller but an Admin and an unscoped caller with
  Test Studio. The MCP `status` tool and `get_results` for a batch leave them out of
  their counts and pages, and a batch holding nothing else reads as one that does
  not exist; `status` for documents named by id, like `get_results` for one
  document, refuses the request when one of them is a run's document or names no
  tracked document.
- **Review operations refuse them.** A Reviewer who holds none of Admin, Author
  and Annotator is refused one by the legacy review operations, `processChanges`,
  `getProcessChangesPlan` and `updateDocumentSections` (see
  [The Annotator Role](#the-annotator-role)). Every review-queue operation that
  names a document refuses one, before the item is looked up, to a caller without
  Test Studio, with the refusal an out-of-scope document gets, and so do
  `revealProtectedValues` and `protectReviewEdits`. Each of these operations
  refuses such a caller a key no document is tracked under too, with the same 403,
  so the answer to a key that names no document is the same whether or not it sits
  under a test run's folder. Bulk Skip All Reviews and
  `sendToReview` leave one out for every role, and review routing never places one
  in a queue: it recognises one by `TestSetId`, by `SubmissionSource` or by its
  run's folder, as above. The review-queue listings
  (`listReviewQueueItems`, `getMyReviewQueues` and `listMyReviewWork`) and
  `claimNextReviewItem` leave out, item by item, an item of a run's document for a
  caller without Test Studio; the queue counts are not adjusted. An item of a run's
  document that an earlier release placed is withdrawn when the document runs again,
  or when a caller without Test Studio who holds it lists or claims their items.
- **Chat refuses them.** A chat turn on one (`sendChatDocumentMessage` and the
  streaming route) is refused before it is accepted, with the 403 `getDocument`
  gives, and a key no document is tracked under gets the same 403, so the chat does
  not say whether the document exists. The processor, which checks again, answers
  one as a key that tracks nothing.
- **Knowledge Base answers that draw on them are withheld.** The knowledge base
  indexes the whole Output bucket, so `queryKnowledgeBase` checks every document an
  answer cites (the same check applies the caller's configuration scope; see
  [Scope Enforcement Points](#scope-enforcement-points)). When one is a test-run
  document, its reference is removed and the
  generated answer is replaced by a message saying it drew on documents the caller
  does not have access to, because the text was written from them; references to
  other documents stay. A citation that cannot be checked withholds the answer the
  same way, and the Bedrock session behind a withheld answer is not continued. The
  rule reads what the answer cites, so a passage the model used without citing it
  is not seen.
- **The web UI follows.** Test Studio is not routed for them, and the Document
  List does not offer its Production / Test Studio source control.

`getDocument` also returns `IsTestRunDocument`, computed from the same rule for
every caller it serves. The document page and the edit page read it to hide **Use
As Evaluation Baseline** on a test-run document, which `copyToBaseline` refuses,
and the edit page does not offer its baseline for editing, which
`saveDocumentSectionEdits` refuses when a save carries one: such a document's
ground truth is its test set's, edited in Test Studio. Both refusals apply to
every role.

## Permission Matrix

```
Feature / API                     Admin   Author   Reviewer   Viewer   Annotator
──────────────────────────────────────────────────────────────────────────────────
DOCUMENTS
  List documents                   ✅      ✅†      ✅*†      ✅†       ✅†
  View document details            ✅      ✅†      ✅*†      ✅†       ✅†
  Upload documents                 ✅      ✅       ❌        ❌        ❌
  Delete documents                 ✅      ✅       ❌        ❌        ❌
  Delete a document version        ✅      ❌       ❌        ❌        ❌
  Reprocess documents              ✅      ✅       ❌        ❌        ❌
  Abort workflows                  ✅      ✅       ❌        ❌        ❌
  Copy to evaluation baseline      ✅      ✅       ❌        ❌        ❌
  Regroup pages (Edit Page Grouping)  ✅      ❌       ✅        ❌        ✅‡
  Troubleshoot                     ✅      ✅       ❌        ✅        ❌

HITL REVIEW
  Claim/Release review             ✅      ❌       ✅        ❌        ✅‡
  Complete section review          ✅      ❌       ✅        ❌        ✅‡
  Skip all section reviews         ✅      ❌       ✅        ❌        ❌
  Bulk Skip All Reviews, Jobs      ✅      ❌       ✅        ❌        ❌
  Send to review                   ✅      ❌       ✅        ❌        ❌
  Process changes                  ✅      ❌       ✅        ❌        ❌

REVIEW QUEUES
  Work Production queues           ✅      ❌       ✅†       ❌        ✅†‡
  Manage queues and assign work    ✅      ❌       ❌        ❌        ❌

CONFIGURATION
  View config profiles             ✅      ✅†      ✅†       ✅†       ✅†
  View configuration               ✅      ✅†      ❌        ✅†       ❌
  Edit configuration               ✅      ✅†      ❌        ❌        ❌
  Save as Profile (new profile)    ✅      ✅†      ❌        ❌        ❌
  Save as Default                  ✅      ❌       ❌        ❌        ❌
  Delete config profile            ✅      ❌       ❌        ❌        ❌
  Set active profile               ✅      ✅†      ❌        ❌        ❌
  Sync BDA                         ✅      ✅†      ❌        ❌        ❌
  Manage prefix mappings           ✅      ❌       ❌        ❌        ❌

CONFIGURATION PROFILE REVISIONS
  View/compare revisions           ✅      ✅†      ❌        ✅†       ❌
  Restore a revision               ✅      ✅†      ❌        ❌        ❌
  Label a revision                 ✅      ✅†      ❌        ❌        ❌
  Delete a revision                ✅      ❌       ❌        ❌        ❌

DISCOVERY
  List/run discovery jobs          ✅      ✅†      ❌        ❌        ❌

AGENT CHAT & CODE EXPLORER
  Chat with agent                  ✅      ✅       ❌        ✅        ❌
  Code intelligence                ✅      ✅       ❌        ✅        ❌
  Use Quick Start                  ✅      ❌       ❌        ❌        ❌

TEST STUDIO
  View/run test sets               ✅      ✅       ❌        ❌        ❌
  Create/delete test sets          ✅      ✅       ❌        ❌        ❌
  Work Test Studio queues          ✅      ✅       ❌        ❌        ✅‡

CUSTOM MODEL FINE-TUNING
  List/view fine-tuning jobs       ✅      ✅       ✅        ✅        ✅
  Create fine-tuning jobs          ✅      ✅       ❌        ❌        ❌
  Delete fine-tuning jobs          ✅      ✅       ❌        ❌        ❌

CAPACITY PLANNING
  Calculate capacity               ✅      ✅       ❌        ✅        ❌

INBOX
  Own messages and preferences     ✅      ✅       ✅        ✅        ✅

USER MANAGEMENT
  List all users                   ✅      ❌       ❌        ❌        ❌
  Create/delete users              ✅      ❌       ❌        ❌        ❌
  Edit user scope                  ✅      ❌       ❌        ❌        ❌
  List/declare/delete tenants      ✅      ❌       ❌        ❌        ❌
  View own profile                 ✅      ✅       ✅        ✅        ✅

PRICING
  View pricing                     ✅      ✅       ❌        ✅        ❌
  Edit pricing                     ✅      ❌       ❌        ❌        ❌

MODEL LIMITS
  View model limits                ✅      ✅       ❌        ✅        ❌
  Edit model limits                ✅      ❌       ❌        ❌        ❌

✅* = Reviewer sees only docs awaiting review that are unclaimed (pending, or released back to the queue) or claimed by them (server-side filtered); see Document Filtering below
✅† = Scoped by allowedConfigVersions if set (see Configuration-Profile Scoping below)
✅‡ = Annotator: only the work given to them (the test sets in their allowedTestSets, the queues that list them, the items they hold); see the row notes below

The Annotator cells say what the REST API admits of the feature as a whole; the row notes name where a transport or a reduced payload differs, and where an Annotator-only user's console, which is Home (Inbox, Tasks, Queues), Deployment Info and a document's edit page, offers less.
List documents, View document details: an Annotator-only console has no Document List or document page; it opens a document on its edit page (#/documents/<document>/edit), which Tasks and Inbox messages link to. A Viewer or Reviewer who holds no Admin, Author or Annotator group is not shown Test Studio run documents and cannot read them (see Test Studio run documents above)
Copy to evaluation baseline: refused for a Test Studio run document, and not offered on one
Regroup pages: an Annotator only on a document of a test set in their allowedTestSets, or on a production document while holding its review-queue item within their allowedConfigVersions; the edit page offers it to an item's holder, the document page only to Admins and Reviewers
Claim/Release review, Complete section review: an Annotator only on a document of a test set in their allowedTestSets, and Complete section review only on one assigned to them; production documents are refused, and the console takes a Test Studio document from Work Test Studio queues
Regroup pages, Claim/Release review, Complete section review, Skip all section reviews, Process changes: a Reviewer who is not also an Admin, Author or Annotator only on a production document, never one in a test set
Work Production queues: list, open, claim, save, skip, finish, send back and reject the items of a Production review queue. A Reviewer works every Production queue and an Annotator the queues that list them; saving, skipping, finishing and rejecting need the claim
Work Test Studio queues: open a test set's queue and label its documents. An Annotator works only the queues that list them and the sets in their allowedTestSets, and saves or skips only a document assigned to them. Taking a document (claimTestSetDocument) is the Annotator's alone: Admins assign test-set documents, and Admins and Authors label them without taking them. Listing the Test Studio queues (listTestSetQueues) is for Admins and Annotators; an Author opens a set's queue from Test Studio
Edit configuration, Restore a revision, Label a revision, Sync BDA, List/run discovery jobs: an Author writes a profile that is neither default nor stack-managed, except its Admin-only settings (see Routing rules and other Admin-only settings below); writing default or a stack-managed profile is Admin-only on every route (see Profiles only an Admin writes below). Restore, Label and Sync BDA write only a profile that already exists; a save and discovery may also create one within the Author's scope
Save as Profile (new profile): an Author creates a profile within their configuration scope, by Save as Profile, Create profile, discovery's Create profile or a save that names a new profile. An Author with no scope may create any new name, and an Author scoped by a pattern only a name one of their patterns matches; an Author scoped to exact names creates nothing. default and the stack-managed names, prefix mappings and deleting a profile stay Admin-only, and a profile an Author copies must also be in their scope (see Who can create a profile in docs/configuration-profiles.md)
Delete a revision: refused for a revision a configuration prefix mapping pins, as well as for the profile's current revision
Label a revision: a label keeps a revision from retention pruning, so an Author may label an unlabelled revision but only an Admin may clear or replace an existing label
Delete config profile: a linked BDA or Textract Insights project is deleted with the profile only when this deployment created it for that profile and no other profile links it, and then the blueprints this stack created for it that no other project uses; otherwise the profile is unlinked and the project left in place. `idp-cli config-delete` and the SDK's `config.delete` run the same delete with the caller's AWS credentials
View config profiles: getConfigVersions answers a Reviewer or an Annotator with the profiles in their scope, for the profile pickers of the pages they work on (Skip All Reviews by profile, a document's page, the test-set item editor); each row carries a profile's name, description, timestamps, BDA sync state and write rule, never its configuration, and the Configuration page itself stays closed to them
View configuration: getConfigVersion answers a Reviewer or an Annotator with the class names and descriptions only, for the annotation class dropdown; a Viewer gets the read-only Configuration page
Chat with agent, Code intelligence: Reviewers and Annotators are refused on the REST API and on the chat-streaming Function URL, which verifies the caller's ID token (see the Agent Chat note below)
Use Quick Start: a Quick Start turn (an agent chat message with method quick_start) creates and activates a configuration profile, which is Admin-only for Quick Start, so both chat routes refuse a Quick Start turn from every other group, the UI offers Quick Start to Admins only, and neither Agent Chat nor Document Analytics lists or runs Quick Start's agent. On a stack deployed with EnableQuickStartWidget=false, both chat routes refuse it from an Admin too
Delete a document version: deleteDocumentVersion, Admin only; listing and viewing versions follow View document details (see docs/document-versions.md)
List/declare/delete tenants: listTenants, putTenant and deleteTenant, Admin only (see docs/multi-tenancy.md)
List/view fine-tuning jobs: the API answers every signed-in user (listFinetuningJobs and getFinetuningJob are ANY), but the Custom Models page and a fine-tuning job's page open for Admins and Authors only, because they exist to create and delete jobs (see Layer 3 below). A failed job's error shows the failed function's stack trace to Admins only
Delete a fine-tuning job: an Admin deletes any job; an Author only a job they started (the job records the starter's Cognito sub). A job that records no starter is deleted by an Admin
Run a configuration revision: uploading or reprocessing a document under a revision other than its profile's published one is decided as restoring that revision is: an Author may for a profile they may write, and only an Admin may for default or a stack-managed profile (see Running a chosen revision below)
```

## Configuration-Profile Scoping (Use Case Isolation)

### Overview

Non-admin users can optionally be assigned **allowedConfigVersions** — a list of Configuration Profile names that restricts their view and access to only those use cases. This enables multi-tenant or multi-use-case deployments where different teams see only their relevant documents and configurations.

### How It Works

- **Admin users**: Always unrestricted — `allowedConfigVersions` is ignored even if set
- **All other roles** (Author, Reviewer, Viewer, Annotator): If `allowedConfigVersions` is set and non-empty, the user can only:
  - See documents processed with those profiles (server-side filtering)
  - See and select those profiles in all profile dropdowns
  - View/edit configuration — and read, compare, restore, and label revisions — for those profiles only
- **No scope set** (empty/null): User sees all profiles and documents (unrestricted)

The guarantee covers the **bytes as well as the API surface**. A profile's configuration is
also an S3 object (`config_revisions/<profile>/<nnnnnn>.json.gz` in the Configuration
bucket), and the operations that serve arbitrary objects apply the same profile check to the
key — so prompts and few-shot examples from an out-of-scope profile are not reachable by
asking for the file instead of the profile. No bucket is readable with the browser's own
Cognito credentials, which is what keeps that true off the API as well. The **document**
buckets carry the same guarantee by a different route: an object there belongs to a
document, and the document's `ConfigVersion` is matched against the caller's scope
before the object is read. ⚠️ That check narrows a **scoped** caller only — an
unrestricted one reads any document's bytes through the resolver, as they already read
any document's metadata — which is the limit of what the per-document axis can express
here; see [Enforcement Layers](#enforcement-layers).

### Scope Is Enforced at the Profile, Never at the Revision

A revision is *content inside* a profile, not an access-control object of its own.
Every revision operation resolves its profile first and applies the same scope check
used by `updateConfiguration`, so there is exactly one rule to get right.

This is also why an Author scoped to a profile may **restore** and **label** its
revisions (within [Profiles only an Admin writes](#profiles-only-an-admin-writes),
and without clearing or replacing an existing label). Creating a new profile is
different, because a profile is an access-control object: a scope pattern decides
who sees it. A scoped Author may create a profile only under a name one of their
**pattern** entries matches, so the new profile is one their scope already covers
and the create widens no one's access (see
[Profiles only an Admin writes](#profiles-only-an-admin-writes)).

Each revision records who saved it as `createdBy`, the email address of the user
whose save cut it (or `system`, or `feature:<id>` for a revision an extension's
preset wrote). `listConfigProfileRevisions` shows another user's address only to an
Admin, who may read the user directory (`listUsers`). Every other caller sees their
own address, `system` and `feature:<id>` as recorded, and `null` for a revision
another user saved; the revision history shows that as `-`.

### Running a chosen revision

Uploading a document (`uploadDocument`, `uploadSampleDocument`) or reprocessing it
(`reprocessDocument`) can name a `revision` of the profile it runs under, and a Test
Studio run (`startTestRun`, and the draft-labeling run `generateDraftLabels` starts)
can name a `configRevision`. Choosing the
revision new output is produced from is the same decision as restoring that revision,
so it follows the same rule for a caller who is not an Admin:

- With no revision named, a document runs its profile's published revision, and
  anyone who may use the profile may run it. Naming the published revision is the
  same.
- Another revision of a profile the caller may write is allowed, since they could
  restore it and run it anyway.
- Another revision of `default` or of a stack-managed profile is Admin-only, as
  restoring it is. The request is refused with **403** before anything is uploaded or
  queued.

For a reprocess the rule applies to every profile the named revision would run on: a
document's own profile, the profile the request names, or the active profile for a
document that records none. A revision a prefix or attribute mapping assigns is the
mapping's and is not checked. For a Test Studio run the rule applies to the run's
profile, the one named or, with none named, the active profile: an Author compares
any revisions of a profile they may write, and only an Admin runs an older revision
of `default` or of a stack-managed profile. The test runner applies it to a run
`startTestRun` starts and to one `generateDraftLabels` starts on the caller's behalf,
and the refusal is a **403** before the run is recorded.
`ConfigurationManager.revision_run_refusal` is the one statement of the rule.

### Matching Rules

Scope entries are matched against the profile name with two deliberate rules:

- **An empty or unset scope means unrestricted.** Scoping is opt-in per user.
- **A set scope fails closed.** A profile or document with no name to match against
  is denied, not admitted. In particular, a scoped user does **not** see documents
  that carry no `ConfigVersion` (documents processed before profile stamping,
  or whose stamp failed) — an unnamed object cannot be proven in scope. The
  Analytics agent's reporting rows follow a different rule, because the reporting
  writer records an unstamped document under the profile `default` (see
  [Analytics queries return only the caller's rows](#analytics-queries-return-only-the-callers-rows)).

Entries may be exact names (`lending`) or **glob patterns** (`lending-*`,
`uc?-prod`). Patterns exist for deployments that predate revision history and encode
iterations in the name (`usecaseA_v1`, `usecaseA_v2`, …), where scoping a user to a
use case would otherwise mean re-granting on every iteration. Only an Admin can set
a scope entry, and an Author may create a profile only under a name their own scope
already covers (an unscoped Author any name, a scoped Author a name one of their
patterns matches), so a pattern cannot be used to widen one's own access. To let a
scoped Author create profiles, give them a pattern such as `claims-*`. New deployments should prefer one profile per use case with
revisions for its history, and exact-name scope entries.

The matcher lives in `idp_common/config_scope.py`. The two document-list resolvers
do not include `idp_common` in their images (they are on the hottest UI query and are kept
dependency-free), so they vendor that file verbatim; a unit test fails if the copies
drift, because a scope matcher that differs between call sites is a
privilege-escalation bug.

### Resolving *whose* Scope — Two Keys, and the Lookup Fails Closed

Matching is only half the rule. The other half is finding the caller's row, and it
obeys three rules of its own, in `resolve_allowed_config_versions` in the same module.

A user's row is `PK`/`SK` = `USER#<userId>`, where `userId` is a `uuid4` minted by user
management and named by nothing in a token. Two keys reach it, and they are **disjoint
key spaces on the same table**:

| Key | How it is read | Role |
|---|---|---|
| The immutable Cognito `sub` | `GetItem` on a `SUB#<sub>` *pointer item* holding the row's `userId`, then `GetItem` on the row | The durable join, tried **first** |
| The `email` claim | `Query` on the `EmailIndex` GSI | The compatibility join, tried second |

- **Each identifier goes only to the key space that indexes it.** Neither is a fallback
  for the other, and no third identifier stands in for either. Putting a `sub` to the
  email-keyed index does not find the row by another route: it matches **no** row, and
  an empty page is indistinguishable from "this user has no restriction". A caller whose
  verified claims carry **neither** key cannot be looked up at all, and is denied.
- **The `sub` is preferred because an email address can stop matching its row.** An
  external IdP re-maps it on every federated sign-in, a pool created with
  `ExternalIdPEmailMutable=true` lets a user change their own, and matching is
  case-sensitive while mail systems are not. Each of those reads as "no row", which
  means unrestricted — so keying on the `sub` is what keeps the restriction applied.
  See [External IdP integration](./external-idp.md).
- **Every consumer passes the identifiers as issued.** For a caller, the email and
  `sub` reach the lookup exactly as `caller_email_from_claims` and
  `caller_sub_from_claims` return them (stripped, never case-changed), including when
  they are recorded for a later re-check, as a bulk review job records
  `RequesterIssuedEmail`. For the Annotator an Admin assigns an item to, who presents
  no token, they are the `email` and `sub` attributes of their Cognito account, read
  as stored. User management stores
  the address as typed and `EmailIndex` matches it exactly, so a lowercased address
  would miss a row whose address has capitals and read as unrestricted. Where an
  address is compared case-insensitively (queue membership, owners, history) or shown,
  the lowercased form is a separate value that never reaches the lookup. Rule **SCOPE7**
  in `scripts/tests/test_scope_lookup_fail_closed.py` fails on a case-changed identity
  reaching a lookup.
- **A lookup that cannot answer denies.** No UsersTable wired, neither key present, or
  a DynamoDB read that fails on *either* key space (a missing IAM grant, a throttle)
  all refuse the request. "Cannot evaluate" is not "unrestricted": reading it as such
  would switch the control off precisely on the drift the control exists to survive.
  A caller presenting only a `sub` that no pointer records is denied for the same
  reason — their row may simply predate the pointer writer, and with no email there is
  no second key to try, so the absence of a pointer is not an answer about them.

An **empty page still means unrestricted**, which is the first matching rule above
and must stay that way — most users have no scope row.

**No table change is required, on any existing deployment.** The pointer reuses the
table's existing `PK`/`SK` key schema rather than adding a GSI, so there is no
`AWS::DynamoDB::Table` update and no index-backfill window during which a fail-closed
lookup would deny every scoped caller. The read is a `GetItem`, which every scope
consumer's IAM policy already grants alongside `dynamodb:Query`.

⚠️ A pointer item deliberately carries **no** `email` attribute, and must not gain one.
A DynamoDB GSI indexes only items that have its hash key, so a pointer is absent from
`EmailIndex` entirely — which is what keeps it out of an email query's result page. A
pointer that appeared there could be returned by an email query *in place of* the
row, and it holds no `allowedConfigVersions`, so the scope would silently lift.

⚠️ A pointer exists **only for a row that carries `allowedConfigVersions`**, and that
is a property readers depend on rather than a saving. A row with no restriction resolves
to "unrestricted" through either key, so a pointer for it changes no answer — but the
pointer is read *first*, so one at an unrestricted row would pin "unrestricted" ahead of
whatever the email join would have found. Restricted to scoped rows, resolving through a
pointer can only ever *tighten*. **Every** reader enforces the same invariant from its
side — a pointer that resolves an unscoped row is treated as stale, logged, and the email
join is tried instead — and *every* is load-bearing: the claim is about the deployment,
not about one module, so a single reader that believed such a pointer would make it
untrue. The implementations, across two spellings, are `find_scope_row` in
`idp_common.config_scope` — which `resolve_allowed_config_versions`, the vendored
`config_scope` copies (byte-for-byte), the PII-anonymizer feature API and `getMyProfile`
all reach — and the Chat-with-Document processor with its vendored twin. Rule **SCOPE6** in
`scripts/tests/test_scope_lookup_fail_closed.py` holds it as a class — any module that
reads the pointer key space and does not normalise the row it finds fails the gate —
because per-reader tests alone are what allowed one of them to spell the check with raw
truthiness, which a scope of `[""]` defeats.

`src/lambda/user_management` is the writer:

| Path | What it does |
|---|---|
| `createUser` | Records the `sub` Cognito assigns, and writes the pointer if the new user is scoped |
| `updateUser` | Writes the pointer when a scope is **set**, deletes it when a scope is **removed** |
| `deleteUser` | Deletes the pointer |
| The Cognito sync, on every Admin `listUsers` | Records the `sub` on each row it can match, and maintains that row's pointer |

The sync matches a Cognito account to its row on the recorded `sub` first, then the
exact address, then the **case-folded** address — because matching on the exact address
alone is what duplicates a row whose address has changed, and a duplicate carries no
scope. Case-folding closes the commonest cause on its own, since mail systems are
case-insensitive and DynamoDB is not.

It does **not** reach a row whose address has changed beyond case before the sync ever
ran, because no key then matches: the sync writes a fresh row for the Cognito account,
as it always has. What the scoped-rows-only invariant guarantees is that the duplicate
gets no pointer, so the original row is still reachable by its own address and
correcting the address restores the scope.

Until a row has a pointer, the email join resolves it exactly as it always did.

**To find the rows that are still email-only**, scan for a missing `cognitoSub`:

```bash
AWS_PROFILE=default aws dynamodb scan --table-name <stack>-UsersTable-<id> \
  --filter-expression 'begins_with(PK, :p) AND attribute_not_exists(cognitoSub)' \
  --expression-attribute-values '{":p":{"S":"USER#"}}' \
  --projection-expression 'userId, email'
```

`scripts/tests/test_scope_lookup_fail_closed.py` fails if a module that reads the
UsersTable derives a key from something other than that key's claim, puts one key
space's identifier to the other's, or handles a lookup failure with anything but a
refusal. It recognises a scope read by the **table**, not by the index name, because
naming the index wrongly is itself one of the ways this has failed — and it counts a
`get_item` as well as a `query`, because the `sub` key space names no index at all.

Two limits on what that gate asserts, because a green run is easy to over-read:

- It checks **key provenance, key-space confusion and failure handling only**. There is
  no rule about the *matcher* or about the empty-page rule, so a divergent
  `scope_allows` would not be caught — only the byte-identical vendored copies are
  held to the letter, by separate file-comparison tests.
- Its rules are **syntactic**. They establish that no code *spells* a fail-open shape;
  they cannot establish that the value which reached a matcher came from the table. The
  per-site unit suites are what assert the behaviour, and
  `lib/idp_common_pkg/tests/unit/test_config_scope_lookup.py` carries the transition
  matrix — a row with a pointer, a row without one, and a caller whose email and `sub`
  disagree.

Most consumers reach the shared function by import. These artifacts carry the rule in
their own code instead:

| Artifact | Files | Why it is not an import |
|---|---|---|
| Both document-list resolvers, and `get_file_contents_resolver` | 3 | No `idp_common` in their images — the document-list resolvers sit on the hottest UI query and are kept dependency-free, and the object-read resolver is kept as small — so each vendors `config_scope.py` byte-for-byte (`list_documents_gsi_resolver/test_config_scope_vendored.py` and `get_file_contents_resolver/test_scope_vendored.py` fail if a copy differs) |
| `src/lambda/user_management` | 1 | Finds its own-profile row with `find_scope_row`, but derives the caller's claims in its own code, and is the **writer** for the `sub` pointer |
| `feature-platform/pii-anonymizer/feature-api` | 1 | Finds the row with `find_scope_row`, and reads the host's isolation mode and grant source from Parameter Store, so it judges the row in its own code: it states the claim rules, the scope normaliser and the glob matcher |
| The Chat-with-Document processor | 2 | Imports the matcher but implements its own lookup, and is vendored into the chat-streaming bundle |

The vendored `config_scope.py` copies (in `list_documents_gsi_resolver`,
`list_documents_range_resolver` and `get_file_contents_resolver`) are byte-identical by
construction. The **restatements** are not, and are not claimed to be: the
PII-anonymizer feature API omits the canonical lookup's per-container cache, which is
performance rather than policy, though the row it finds is the canonical lookup's. Its matcher is behaviourally identical to
`scope_allows` today — both delegate to `fnmatchcase` under the same
normalise-and-deny-unnamed rules — and nothing mechanical holds it there.

The web UI honours patterns too. `useConfigurationVersions` filters the Configuration
Profile list with `scopeAllows` in `src/ui/src/utils/config-scope.ts`, the client-side
mirror of `scope_allows` — so a user scoped to `tenant-a_*` sees the profiles that
pattern covers, and the Reprocess control is usable. The server remains the enforcement
point; the client copy only decides what the UI offers, and the two must change
together.

⚠️ **Known limitation — an Admin cannot *enter* a glob from the UI.** The scope pickers
in User Management are multi-selects over the profile names that already exist, with no
free-text entry, so a pattern scope has to be set through the API or the CLI
(`updateUser`'s `allowedConfigVersions`). Once set, it is displayed and honoured
everywhere.

⚠️ **Known limitation — a scoped document count can be truncated silently.** A scoped
caller's `getDocumentCount` is tallied from index rows rather than taken from
DynamoDB's `Count`, and is bounded by pages and remaining invocation time so a very
large date range cannot time out. When the bound is hit the response carries
`approximate: true` and the resolver logs a WARNING — but the UI's generated client
drops the extra field and nothing alarms on the log line, so the header shows a low
number with no indication. Narrow the date range if a scoped count looks wrong.

### Page tokens

A listing that pages returns a `nextToken`, and a scoped caller's page is filtered
after the read, so the last item read is not always the last one returned. Every
listing that can leave items out therefore seals its token
(`idp_common.page_tokens`): the store position is encrypted with KMS under the stack's
key, bound by encryption context to the operation, the verified caller and the
arguments that select the listing, and accepted for one hour. The review queue
listings, the bulk review job list and job results, `listDocuments`,
`listDocumentsByDateRange`, `listFinetuningJobs`, `listAgentJobs`, `listChatSessions`
and `getTestSetDocuments` work this way, and `getMyReviewQueues` returns no token for
its items.

What each of the last three binds its token to, beyond the operation and the caller:
`listAgentJobs` the caller's own job partition; `listChatSessions` the caller's own
session partition and the `surface` filter, since with a filter the last session read
can be one of another surface that the page did not return; and `getTestSetDocuments`
the test set, the `objectKey` and the `search`, so a token from a search is refused
without it and one from the whole set is refused under a search. A position that
opens but names another partition is refused too. `listAgentJobs` is served by the
API dispatcher itself, and `listChatSessions` by a resolver whose image has no `idp_common`,
which carries a byte-identical copy of `idp_common.page_tokens` like the two
document-list resolvers.

- **A token names nothing outside the caller's scope.** It is unreadable to the caller,
  and the review listings' positions are sort keys or a merge frontier rather than
  document keys. The date-range listing's offset, which counts entries the scope left
  out, is sealed too.
- **A token is refused anywhere else.** One issued to another caller, for another
  operation or listing, altered, expired, or issued before the upgrade, is refused as
  a bad argument (`BAD_CURSOR`, HTTP 400), logged at WARNING with a reason and never
  the token, and never used to restart the listing. A start key a caller made up for
  `listFinetuningJobs` is refused the same way. On a review queue's page and a bulk
  job's results, where **Load more** keeps a token across user time, the web UI says the
  rest of the list can no longer be loaded and offers to load it from the start; Test
  Studio's **Add processed documents** dialog does the same for **Load older
  documents**, and a test set's document table and its **Generate draft labels**
  dialog do the same when a page is refused, keeping the rows shown and turning paging
  off until the list is loaded from the start. The Document List, Home › Jobs, Custom
  Models and the queue lists read every page of a listing within one load, so they
  never hold a token long enough for it to expire. A screen that adds a **Load more**
  that keeps a token across user time needs the same alert (`ListRestartAlert`).
- **The caller a token is bound to.** A signed-in caller's `sub` (else their username,
  else their email). A call with no verified claims at all, which only an IAM direct
  invoke of the function makes (the SDK and CLI path), is bound to one shared
  `iam:direct-invoke` principal, so tokens are not separated between direct invokers.
  That path already needs `lambda:InvokeFunction` on the resolver and is unscoped, so
  this is not a boundary between users.
- **What it costs.** One KMS `Encrypt` for each page that returns a token and one
  `Decrypt` for each request that carries one, through a client cached per container.
  A CLI or SDK caller passing `--next-token` must use a token from the last hour.
- **What it depends on.** Paging depends on KMS. While the key is unavailable, the
  function's role loses `kms:Encrypt` or `kms:Decrypt`, or KMS throttles beyond the
  client's three attempts, a listing that has to seal or open a token answers 500
  (`PageTokenUnavailable`, logged as `event=page_token_seal_failed` or
  `event=page_token_open_failed`); it never falls back to an unsealed token. The
  first page of a listing that fits in one page needs no KMS call.

### Scope Enforcement Points

| Layer | Enforcement |
|-------|-------------|
| **Document List** (server-side) | Both `listDocuments` resolvers filter by the `ConfigVersion` field using `allowedConfigVersions` from UsersTable (fails closed on an unstamped document), and their page tokens reveal nothing outside the caller's scope ([Page tokens](#page-tokens)) |
| **Document Count** (server-side) | `getDocumentCount` — the header figure beside that list — applies the same two filters, from the same helpers, so it cannot report documents the list does not show |
| **Document Chat** (server-side) | The chat processor resolves the target document's `ConfigVersion` and refuses out-of-scope (and unstamped) documents. Applies on both chat paths: the REST API, and the streaming Lambda Function URL, which verifies the caller's Cognito ID token and forwards its claims |
| **Single-Document Operations** (server-side) | Every operation that acts on one document by key — `getDocument`, the three document-version operations, `listDocumentHistory`, the five review operations on a production document (`claimReview`, `releaseReview`, `skipAllSectionsReview`, `saveSectionReviewEdits`, `completeSectionReview`), `deleteDocument`, `abortWorkflow`, `copyToBaseline`, `processChanges`, `saveDocumentSectionEdits` and `updateDocumentSections` on a production document — refuses a scoped caller when the document's `ConfigVersion` is outside their scope, when it has none, or when no document is tracked for the key, with one non-disclosing message for all three. The shared check is `idp_common.document_scope`; Admins are never looked up. A multi-document request is refused whole if any one key is out of scope, except `bulkSkipAllReviews` and `sendToReview`, which report an out-of-scope document, a key no document is tracked for, and a document with no profile as the same per-document outcome **Not permitted** and act on the rest; a by-profile `bulkSkipAllReviews` is refused whole unless the profile itself is in scope |
| **Raw Index Reads** (server-side) | `listDocumentsDateHour` and `listDocumentsDateShard` return index rows that carry no profile, so they are refused to any caller with a scope rather than filtered, and for the same reason they are declared for Admin, Author and Annotator only (see [Test Studio run documents](#test-studio-run-documents)). The web UI does not call them |
| **Agent Tools** (server-side) | The Error Analyzer agent's tools apply the rules of the operations above to the user the agent answers, on both Agent Chat routes and on `submitAgentQuery`: a document's record, execution history, trace and logs take the single-document rule, a read across every document takes the raw-index rule, and a named profile takes the `getConfigVersion` rule. See [Agent tools answer as the caller](#agent-tools-answer-as-the-caller). The Analytics agent's section search returns a section only when its document passes the single-document rule ([Section search returns only the caller's documents](#section-search-returns-only-the-callers-documents)) |
| **Discovery** (server-side) | `uploadDiscoveryDocument` (class and policy discovery), `startMultiDocDiscovery`, `uploadMultiDocDiscoveryZip` and `autoDetectSections` refuse a configuration profile outside the caller's scope before any upload URL is issued or any job is started. `startMultiDocDiscovery` and `autoDetectSections` also refuse, for every caller, a source bucket this deployment does not own: `autoDetectSections` the deployment's buckets, and `startMultiDocDiscovery` the Discovery, Input and Test Set buckets the multi-document panel offers. `autoDetectSections` with no profile named checks the active profile, which is the one it reads. A discovery job must name the profile it saves into, and **Replace** is refused on the active profile. `listDiscoveryJobs` returns only the jobs whose profile is in the caller's scope (a job that records no profile is hidden), and `deleteDiscoveryJob` refuses a job outside it. A caller who is not an Admin also lists and deletes only the jobs they started (the job row records the starter's Cognito `sub`; a row that records none is shown to Admins only). `deleteDiscoveryJob` also refuses, for every caller, a job that is still running (one that has not finished and has written its status within the last hour), since its processing would carry on and save its result regardless. Every status write, from the processing Lambdas and from the multi-document state machine, is conditional on the job's row existing, so a deleted job's row is not recreated, and a multi-document job deleted while it ran saves nothing into its profile. Every discovery upload gets a key under the uploader's Cognito `sub`: `uploadDiscoveryDocument` issues `discovery-uploads/<sub>/...` (a `prefix` argument is a folder inside that area), and a multi-document zip gets `multi-doc-discovery/uploads/<sub>/<upload id>/<file name>`. Every operation that reads an upload back by a key the caller names is held to those areas, for every caller, Admins included: `startMultiDocDiscovery` starts a zip job only on a key `uploadMultiDocDiscoveryZip` returned to the same caller for that file name; `autoDetectSections` reads only a Discovery-bucket key in the caller's own areas; and a `startMultiDocDiscovery` prefix job in the Discovery bucket reads only a prefix that starts with one of them. A prefix job in any bucket must name a folder: an empty `s3Prefix` is refused for every caller. `autoDetectSections` returns page ranges and short labels only, in page order and never overlapping, so at most one label per page. Admins are never looked up for scope |
| **Test Studio profile arguments** (server-side) | `generateDraftLabels`, `reextractTestSetDocument` and `estimateReviewEffort` accept an optional `configVersion`; a profile named there must be in the caller's scope unless it is the test set's own profile. With none named, `estimateReviewEffort` reads the set's own profile, and `reextractTestSetDocument` runs the set's own profile when the set has one. Otherwise a run with no profile named, and every `generateDraftLabels` run with none named, uses the active profile, which is held to the caller's scope unless it is the set's own, as on `startTestRun`. The set itself is governed by `allowedTestSets`, and Admins are never looked up |
| **Test Runs** (server-side) | `startTestRun` and `sendTestRunToReview` hold the run's profile to the caller's scope; `getTestRun`, `getTestRunStatus`, `compareTestRuns`, `abortTestRuns` and `deleteTests` refuse a run whose recorded profile is out of scope, and `getTestRuns` filters by it |
| **Review Assignment** (server-side) | `reassignReviewItem` (**Assign to…**) assigns an item only to an Annotator whose `allowedConfigVersions` admits the item's profile; a scope that cannot be read refuses the assignment, and an assignee who is an Admin is unscoped. This is the one check applied to someone other than the caller |
| **Knowledge Base** (server-side) | `queryKnowledgeBase` finds the document that owns each object an answer cites, walking the key's `/` boundaries longest-first against the tracking table, and matches its `ConfigVersion` against `allowedConfigVersions`. When a cited document is outside the scope, records no profile or is not tracked, its reference is removed and the generated answer is withheld, as for a Test Studio run document, and the Bedrock session behind it is not continued. A scope that cannot be evaluated refuses the request before the knowledge base is queried. The rule reads what the answer cites, so a passage the model used without citing it is not seen |
| **Config Profile List** (server-side) | `getConfigVersions` Lambda resolver filters returned profiles |
| **Config Profile Access** (server-side) | `getConfigVersion` Lambda resolver rejects requests for out-of-scope profiles |
| **Revision Operations** (server-side) | All five `*ConfigProfileRevision*` operations reject out-of-scope profiles before doing any work |
| **Revision Bodies in S3** (server-side) | A revision's configuration is stored as an object in the Configuration bucket, so the object-read path applies the same profile check to the **key**: `getFileContents` / `getFilePresignedUrl` match the profile in a `config_revisions/<profile>/` key against `allowedConfigVersions` before reading anything. Without it the revision operations above could be bypassed by asking for the body directly, and the Configuration bucket is no longer readable with the browser's own credentials either |
| **Test-Set Objects in S3** (server-side) | The same path applies `allowedTestSets` to every Test Set bucket key (`<test_set_id>/…` — source documents, ground truth, published baseline snapshots), so a scoped Annotator cannot read another test set's documents or labels through it, and a Reviewer or Viewer reads none of them |
| **Document Objects in S3** (server-side) | `document_scope` finds the document that owns an Input-, Output- or Evaluation-Baseline-bucket key — walking the key's `/` boundaries longest-first against the tracking table — and matches its `ConfigVersion` against `allowedConfigVersions` on all three object-read operations (`getFileContents`, `getFilePresignedUrl`, `getFilePresignedUrls`), before any S3 call. Fails closed twice over: a key no tracked document owns is refused, and so is a document carrying no `ConfigVersion`. The refusal text is the same non-disclosing 403 the key check uses, and on the batch operation a single refusal fails the whole request, so it cannot be used to probe which documents are in scope key by key. Every bucket on the allow-list declares how its reads are scoped (`READ_SCOPE_RULES` in the resolver), and a bucket with no declared rule is refused |
| **Profile Dropdowns** (UI) | `useConfigurationVersions` hook filters profiles client-side for immediate UX |
| **Default Profile Selection** (UI) | Profile pickers and the View/Edit Configuration page select the active profile when it is in scope, otherwise the first scoped one. A scoped user is never sent to `default` unless their scope admits it |

**What the static scan checks for the server-side rows.** Every operation that
`scripts/api_rbac_expectations.yaml` flags `scope_checked` or `scope_filtered` is
held by check **S4** of `make api-test-static`
([`scripts/sdlc/scan_api_rbac.py`](../scripts/sdlc/scan_api_rbac.py)) to two rules, both read from the code the operation itself can
reach (its dispatch branch or dispatch-table entry, and that code's call closure):

- **It refers to the caller's scope.** The reachable code names the scope or calls
  the shared matcher, so a sibling operation in the same module cannot satisfy it.
- **A `scope_filtered` operation filters each item it returns** (finding kind
  `S4-per-item`, a FAIL). Following calls from the resolver into `idp_common`,
  the reachable code must call a recognised per-item scope predicate inside an
  iteration over results — a comprehension, a loop body or a `filter(...)`
  predicate — or a whole-list scope filter, and that predicate must itself bottom
  out at `idp_common.config_scope.scope_allows`. The recognised names are
  `SCOPE_ITEM_PREDICATES` and `SCOPE_LIST_FILTERS` in the scanner. This is what
  covers listings served by a library service, such as the review-queue
  operations, whose filter lives in `ReviewQueueService` rather than in the
  resolver.

Both are structural checks, not dataflow: they cannot show that the filtered
collection is the one returned, or that the scope value came from the UsersTable.
The per-site unit suites and the live scope suites in `make api-test` cover those,
including a scoped Reviewer whose stored address has capitals and whose row has no
`sub` pointer, paged through the review listings with every token checked
(`SEC-2.1-SCOPE-PAGE-TOKENS`).

**Which operations have to declare a scope** is check **S10**. S4 can only check
the operations that opt in, so S10 starts from the other end: any operation whose
arguments (read from `schema.graphql`, input types included, and from the entry's
`args:`) name a configuration profile, a stored object or a session must declare how
that object is scoped. Which kind an argument is comes from the words of its name,
not from a list of spellings: `profile`, `version` or `revision` (unless the name
says whose version it is, as `versionId` and `baseRevision` do) is a profile; `key`,
`uri`, `prefix`, `path` or `bucket` is an object; `session` is a session. A profile
needs `scope_checked` or `scope_filtered`; an object needs one of those,
`document_scope_checked` (the object's own recorded or mapped profile is checked),
`testset_checked` (the test-set scope) or `ownership`; a session needs `ownership`
or `scope_checked`. On an operation that names both a profile and an object,
`scope_checked` answers for the profile only. Each
declaration is itself checked against the code the operation reaches. An operation
only Admins or IAM principals can call needs none, because neither carries a
profile scope. Anything else needs a `known_gap` or a per-operation entry in
`SCOPE_KEYED_ARGUMENT_EXEMPT`, registered with its reason in
`scripts/tests/gate_exemptions.json`.

### Affected UI Components

All pages with configuration profile selectors automatically respect scope:

| Page | Behavior |
|------|----------|
| **View/Edit Configuration** | Shows only scoped profiles in the Configuration Profiles table. Waits for that list, then opens the active profile if it is in scope, otherwise the first scoped one; a `?version=` link opens its profile directly. When no existing profile is in the user's scope the page says so instead of opening one |
| **Upload Documents** | Profile picker shows only scoped profiles |
| **Discovery** | Profile picker shows only scoped profiles, and to a user who is not an Admin only those they may write (see [Profiles only an Admin writes](#profiles-only-an-admin-writes)); when there is none it says so. **Create profile** is shown to Admins and to Authors who may create a profile within their scope, and disabled, with the reason, for an Author scoped to exact names and for an unscoped Author under `TenantIsolationMode=Strict` or an external tenant grant, whose scope the server resolves to no profile, or whose scope could not be read (`getMyProfile` reports either as `configScopeDenied`) |
| **Test Studio** | Test runner profile picker shows only scoped profiles |
| **Capacity Planning** | Profile picker shows only scoped profiles, and says so when none is in the user's scope |
| **Reprocess Document** | Defaults to the document's current profile (`ConfigVersion`), if in scope |
| **Document List** | Server-side filtered — only shows documents matching scoped profiles |

### Managing User Scope

Admins can manage user scope via the **User Management** page:

1. **Create user with scope**: When creating a new user, optionally select configuration profiles from the multiselect
2. **Edit user scope**: Click "Edit scope" on any non-Admin user row to add/remove configuration profiles
3. **Remove scope**: Clear all selections to make a user unrestricted
4. **Let a scoped Author create profiles**: add a pattern entry such as `claims-*`.
   The Author may then create profiles whose names it matches (`claims-auto`), and
   every user whose scope matches a new profile's name sees it. An Author whose
   entries are all exact names creates no profile.

Admin users' scope cannot be edited (they are always unrestricted).

The above applies when the stack's `TenantGrantSource` is `Manual`, the default. Under
`IdpClaim` the identity provider's claim writes each user's scope at every fresh
sign-in, and under `Api` an entitlement system writes it through `setUserTenant`. In
both modes the scope is exactly one tenant's profile pattern or `!no-tenant-granted`
(shown as *No tenant granted*, matching no profile), User Management shows it
read-only with the tenant and its source, `createUser` and `updateUser` refuse a
configuration-scope change, and a non-Admin with no scope sees nothing even when
`TenantIsolationMode` is `Off`. See [Who grants a
tenant](multi-tenancy.md#who-grants-a-tenant).

### API: `setUserTenant` (Admin-only, `TenantGrantSource=Api`)

```graphql
mutation SetUserTenant($email: String!, $tenantId: String) {
  setUserTenant(email: $email, tenantId: $tenantId) {
    userId
    email
    allowedConfigVersions
    scopeSource
    scopeTenant
  }
}
```

A null `tenantId` grants no tenant. The user must already exist, the tenant must be
declared, and an Admin is refused. Refused on a stack whose `TenantGrantSource` is not
`Api`.

### API: `selectActiveTenant` (any signed-in non-Admin, `TenantSelection=UserSelect`)

```graphql
mutation SelectActiveTenant($tenantId: String!) {
  selectActiveTenant(tenantId: $tenantId) {
    userId
    allowedConfigVersions
    scopeTenant
    eligibleTenants
  }
}
```

For a user the identity provider's claim grants two or more tenants. It sets the
caller's own scope to the chosen tenant's profile pattern. The caller is the verified
token's `sub`; no argument names a user. The tenant must be one of the caller's
`eligibleTenants` (written by the sign-in trigger) and still declared. The operation
is `ANY_GROUP`, so a caller in no group is refused; an Admin is refused by the handler.
Refused unless `TenantSelection` is `UserSelect` and `TenantGrantSource` is
`IdpClaim`. See [Letting a user choose among their
tenants](multi-tenancy.md#letting-a-user-choose-among-their-tenants).

### API: `getMyProfile`

All authenticated users can call `getMyProfile` to retrieve their own profile including `allowedConfigVersions`. This is used by the UI to apply client-side scope filtering immediately on page load.

```graphql
query GetMyProfile {
  getMyProfile {
    userId
    email
    persona
    allowedConfigVersions
    scopeTenant
    eligibleTenants
  }
}
```

`eligibleTenants` is returned only under `TenantSelection=UserSelect`, and only for a
user the claim grants two or more tenants.

### API: `updateUser` (Admin-only)

```graphql
mutation UpdateUser($userId: ID!, $allowedConfigVersions: [String]) {
  updateUser(userId: $userId, allowedConfigVersions: $allowedConfigVersions) {
    userId
    email
    allowedConfigVersions
  }
}
```

## Enforcement Layers

### Layer 0: The API dispatcher denies by default (Server-Side)

The Web UI calls a single REST route, `POST /op/{field}`, whose Cognito
authorizer only **authenticates** — it performs no group checks. Before routing a
request to a resolver, the dispatcher
(`nested/api-resolvers/src/lambda/http_api_dispatcher/authz.py`) compares the
caller's Cognito groups against a per-operation required-groups manifest and
refuses the request with **HTTP 403** (`errorType: "Unauthorized"`) when they do
not intersect. The groups come from the verified JWT claim
(`identity.claims['cognito:groups']`), never from the request body.

**A field with no manifest entry is denied.** Unmapped means denied, so an
operation whose required groups were never declared is closed rather than open —
this is what makes a forgotten resolver check on a **group-scoped** operation a
visible 403 instead of an unprotected endpoint.

**Four policies, and the difference between two of them is easy to miss.** An
operation declares one of:

| Policy | The dispatcher requires | Count |
|---|---|---|
| a group list, e.g. `[Admin, Author]` | one of those groups | 211 |
| `ANY_GROUP` | **any** group the stack creates — so a caller in *no* group is refused | 28 |
| `ANY` | authentication only; group membership is not consulted | 8 |
| `IAM_ONLY` | rejects every Cognito caller (backend/IAM principals only) | 2 |

`ANY` means authenticated, not vetted, and that is weaker than it reads. When you
set `AllowedSignUpEmailDomain`, the user pool permits self-service sign-up
(`AllowAdminCreateUserOnly: false`), so anyone with an address at that domain can
register themselves and hold a valid token whose `cognito:groups` claim is
**empty**. Such a caller satisfies every `ANY` operation and no group-scoped one.
`ANY_GROUP` is the declaration for "an administrator has onboarded this person,
whichever role they were given". Every document read carries it (`getDocument`,
`listDocuments`, `listDocumentsByDateRange`, `getDocumentCount`,
`listDocumentVersions`, `getDocumentVersion`, `compareDocumentVersions`,
`listDocumentHistory`, `getStepFunctionExecution`, `getFileContents`,
`getFilePresignedUrl`, `queryKnowledgeBase`) except the two raw index reads, `listDocumentsDateHour` and
`listDocumentsDateShard`, which are narrower still: Admin, Author and Annotator
(see [Test Studio run documents](#test-studio-run-documents)). So do the chat
transcript read `getChatMessages`, the processing-breaker badge
`getCircuitBreakerStatus`, three mutations (`deleteAgentJob`,
`deleteChatSession`, `sendChatDocumentMessage`), and the eight Inbox operations
(`listInboxMessages`, `getInboxUnreadCount`, `getInboxPreferences`,
`markInboxMessages`, `markAllInboxMessagesRead`, `deleteInboxMessages`,
`clearReadInboxMessages`, `updateInboxPreferences`).

That list includes the reads that return no extracted value themselves, because an
object key, a section's `s3://` URI, a state machine execution ARN and a
model-written description of a page's contents are each a step of one chain rather
than separate disclosures. Measured on a live stack, a self-registered caller in no
group went from `listDocumentsDateShard` (an object key and its queued time) to
`listDocumentVersions` (17,527 bytes: every section output URI, every page image and
text URI, the confidence alerts naming each extracted attribute, and a `ClassReason`
that read "employee personal information (name, address, Social Security Number),
pay period dates") to `getStepFunctionExecution` (317,614 bytes of execution input
and step history) with no prior knowledge of the deployment.

**That refusal is asserted against a deployed stack, per operation.** `make
api-test` creates one temporary Cognito user per group **and one in no group at
all**, and drives every operation as each of them: the groupless caller must be
refused by every policy except the 8 `ANY` ones, and the refusal must carry
`authzControl: "api-group-floor"` — a refusal attributed to a per-object control
instead means the floor let a caller it must refuse reach a resolver, and is
reported as a failure rather than a pass. The five group users include `Annotator`,
whose access is scoped per object, so the harness seeds its `allowedTestSets` with
the ids the requests name; the three review mutations keep driving the per-object
refusal, since on those the only argument that control admits would be a real
document in a real test set.

`ANY_GROUP` is written as a sentinel rather than as the five group names because
the policy is about the *vocabulary*, not about five particular names:
`scripts/sdlc/generate_api_rbac_manifest.py` resolves it against the
`AWS::Cognito::UserPoolGroup` resources in `template.yaml` on every build, so a
sixth group added there is covered without editing any operation. The Lambda never
sees the sentinel — it is expanded before the manifest is written, so the runtime
keeps one comparison, and an unexpanded `ANY_GROUP` in the manifest means a broken
build and is rejected as one (deny-all) rather than guessed at.

⚠️ **The `ANY` operations are still only authenticated.** The dispatcher enforces
authentication but *not* group membership for those 8, so a forgotten resolver
check on one of them is reachable by any authenticated caller, including a caller
in no group. They are, in full: `getMyProfile`, `listChatSessions`,
`getLatestPublishedVersion`, `listFinetuningJobs`, `getFinetuningJob`,
`listInstalledFeatures`, `listCatalogFeatures` and `checkFeatureEntitlement` — and
each entry in `scripts/api_rbac_expectations.yaml` carries a note saying why `ANY` is
the intended answer for that operation specifically, rather than for the group it sits
in. Two of the 8 are narrowed further by record ownership: `getMyProfile` returns only
the caller's own row, resolved from their token claims with no argument, and
`listChatSessions`' DynamoDB read is a key condition on the caller's own `userId`, so a
groupless caller can only ever address an empty partition.

⚠️ **A group check is not a per-document check.** `ANY_GROUP` establishes that the
caller was onboarded; it does not establish that this document is theirs. The one
per-document axis this deployment records is the **configuration profile** a document
was processed under, matched against the caller's `allowedConfigVersions`, and that
axis is now enforced on the object-read path as well as on `listDocuments` — see the
precise statement of what it closes below. Scoping is opt-in per user, so for a user
whose `allowedConfigVersions` is unset a Viewer may still read any document a Viewer
can see. If your documents must be private to their submitter, neither group
membership nor the profile scope is the axis you want: no record here says which user
a document belongs to. Privacy **per tenant** is what [tenant
declarations](multi-tenancy.md) provide: they tie a tenant's Input-bucket prefixes to
its profiles, confine each user's scope to one tenant, and — with
`TenantIsolationMode=Strict` — deny unscoped users and refuse documents that would
cross a tenant boundary at ingest.

⚠️ **The group floor gates the API, and the document bytes are now behind it rather
than beside it.** `CognitoIdentityPoolSetRole` in `template.yaml` attaches a
**single** `authenticated` role with **no `RoleMappings`**, so group membership plays
no part in which role a signed-in user assumes: whatever that role can reach, every
signed-in user can reach, including a user in no group at all, with no resolver in the
path and therefore with no group check, no per-document check and no per-user scope
check available to apply. That role, `CognitoAuthorizedRole`, reaches **no** S3 object
and **no** KMS key: it grants **nothing** on the Input and Output buckets, **nothing**
on any other bucket, and **no** `s3:GetObject`, `s3:GetObjectVersion` or `s3:ListBucket`
anywhere
([#1033](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1033)).
Its inline policies are exactly two: `ChatStreamInvoke`
(`lambda:InvokeFunction` and `lambda:InvokeFunctionUrl` on the chat-streaming Function
URL) and `ParameterStore` (`ssm:GetParameter` on the one settings parameter the UI
reads). `scripts/tests/test_browser_s3_grants.py` fails if an S3 statement reappears on
the role under any policy name, so the grant cannot come back unnoticed.

Every document byte the UI displays is therefore fetched through a URL the backend
minted. Three operations serve them — `getFileContents` returns the bytes inline (and
so is capped by Lambda's 6 MiB synchronous response), `getFilePresignedUrl` returns a
presigned GET for one object, and `getFilePresignedUrls` returns one per object so a
whole document's page images cost a single call — and all three reach S3 only through
`_parse_and_validate_one`, the one function in
`nested/api-resolvers/src/lambda/get_file_contents_resolver/index.py` that every field
and every batch entry passes through. Three server-side controls sit in front of each
document byte:

1. **The dispatcher's field-level group floor.** Each of these operations carries the
   `ANY_GROUP` policy, so a caller in no group is refused before any resolver runs.
2. **The resolver's bucket allow-list**, built from injected environment variables and
   fail-closed: an unset allow-list refuses every request rather than skipping the
   check.
3. **Per-document scope**, in `document_scope`, on the Input, Output and Evaluation
   Baseline buckets. The document owning the key is found on the tracking table by
   walking the key's `/` boundaries longest-first, and its `ConfigVersion` is matched
   against the caller's `allowedConfigVersions`. An Evaluation Baseline object is the
   ground truth for one document and is stored under that document's key, including
   the labels a test run stages under its own documents (`<test_run_id>/<key>/…`).

⚠️ **State what the per-document check closes precisely, because the two caller shapes
differ.** For a **scoped** caller — one whose UsersTable row sets
`allowedConfigVersions` — the cross-document read is **refused**: a page image or a
section result belonging to a document stamped with a profile outside their scope is
denied before S3 is touched, and so are a key no tracked document owns and a document
carrying no `ConfigVersion`, both of which fail closed. For an **unscoped** caller — a
row that sets no scope, or no row at all, which is what self-signup produces — the
check is a deliberate no-op, because `resolve_allowed_config_versions` answers
"unrestricted" for them and scoping must stay opt-in per user. So a caller in any one of
the five groups with no scope set can still read any document's bytes **through the
resolver**, which is exactly the reach `listDocuments` already gives them. Net: the
groupless hole is closed outright, and the cross-document read is closed for scoped
callers and bounded by the group floor — not by document ownership — for everyone else.
`UI.T06` in the threat model carries that residual.

⚠️ **The two buckets the per-user scope axes partition are absent from that role as
well**, and that is what makes `allowedConfigVersions` and `allowedTestSets` hold off
the API as well as on it. The Configuration bucket holds every profile's revision
history, so a browser-credential read of it would defeat the profile scope outright —
and while it was on the role the grant still carried `s3:ListBucket`, so the profile
names did not even have to be known. The Test Set bucket has never been on the role.
Both are reachable only through the three object-read operations above, where
`key_scope` checks the key against the caller's scope.

So the accurate statement of what `ANY_GROUP` buys is: **those 28 API
operations** now refuse a caller in no group, and since the document read path runs
through three of them, the document bytes are behind that floor too. What the floor
does **not** supply is per-document authorization; the profile scope supplies as much
of that as this product's data model can express. The options that were weighed —
group-scoped Identity Pool `RoleMappings` against a resolver-only read path — and the
obstacles each runs into are recorded in
[Identity Pool group scoping](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/docs/planning/identity-pool-group-scoping-plan.md),
which also records which was taken.

⚠️ **Expect a window after the stack update in which a tab left open from before it
fails to load page images, and let it resolve by reloading rather than by restoring the
grant.** The two halves of this change land independently from a browser's point of
view, and only one combination fails. The role's inline policy goes away when the stack
updates, and IAM evaluates an identity policy at **request** time — a live Identity
Pool session does not hold the old permissions for a grace period, so from the moment
the update completes an S3 GET signed with those credentials answers `AccessDenied`.
The other half is the UI bundle, and a tab opened before the update is still running the
previous one, which signs page-image, thumbnail and file-viewer GETs in the browser. So
the transitional failure has one shape: an old bundle against a narrowed role, seen as
page images and the file viewer failing to load with a 403 from S3. Reloading the app
picks up the bundle that asks the resolver instead; signing out and back in does the
same and is the easier instruction to give. There is no mirror-image failure, because
the REST API authorizes the Cognito **ID token** rather than the caller's IAM identity,
so the new bundle works under any live session. If reports of blank page images arrive
after an upgrade, have the user reload before suspecting the deployment — and do not
re-add an S3 grant to the role, which would reopen the read path this closes.

**This layer gates the REST route, and the chat-streaming Function URL applies the
same floors itself.** Chat streaming is served by a Lambda Function URL that reaches
the chat processors directly, without the dispatcher. The browser signs each request
with Cognito Identity Pool credentials, which prove only that a signed-in user of the
pool is calling, and also presents its Cognito ID token in the `x-idp-id-token`
header. The endpoint verifies that token against the user pool's key set (issuer,
the web UI's app client as audience, `token_use` of `id`, expiry) and answers 401
without a valid one. It then applies the floors from the verified claims before the
stream opens: `POST /chat/document` refuses a caller in no group, as
`sendChatDocumentMessage` does, and `POST /chat/agent` applies the Admin, Author and
Viewer check. The Function URL exists in the commercial partition only; on GovCloud
the UI falls back to the dispatcher plus polling.

**The Workflow API verifies the caller's ID token itself.** The dispatcher forwards
the raw ID token from the request's `Authorization` header, which the REST API's
Cognito authorizer validated, to every resolver it invokes as `identity.idToken`,
beside `identity.claims`. The Workflow API function
(`nested/workflows/src/workflows_api`) takes its Cognito-route caller only from that
token: it verifies it with `idp_common.cognito_id_token` (signature against the user
pool's key set, issuer, the web UI's app client as audience, `token_use` of `id`,
expiry) and builds the principal from the verified claims, never from
`identity.claims`. An event with no token, or with one that fails verification, is
refused with `Unauthorized`. The other resolvers read `identity.claims` as before.

**An `identity` carried on the event is no longer authoritative for this check.**
`idp_common.api_adapter` used to pass an event carrying its own `arguments` +
`identity` through untouched, so an invocation of that shape chose the groups this
check was made against
([#978](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/978)).
The adapter now builds `identity` from the API Gateway authorizer's verified claims,
refuses an asserted identity that contradicts them, and refuses one presented with
no verified claims at all — a `403`, like any other authorization denial. The one
shape still passed through is an explicitly null `identity`, which is how a
service-to-service invocation gated by IAM on the function ARN identifies itself.
The group-scoped operations deny it, since it carries no groups; the operations
declared `ANY` and several resolver-level checks deliberately skip the Cognito
check for it rather than failing it, IAM being the control on that path.

The manifest
(`http_api_dispatcher/api_rbac_manifest.json`) is **generated** from
`scripts/api_rbac_expectations.yaml` by
`scripts/sdlc/generate_api_rbac_manifest.py`, the same file the static scan and
the live RBAC harness assert against, so there is no separate list to keep in
step; `make api-test-static` fails if the two drift, and the dispatcher treats an
unreadable or unsupported manifest as deny-all.

This layer is a **floor, not a replacement** for the resolver checks in Layer 2:
only the resolver can enforce per-object scope (configuration profile, test set,
ownership), so both run. When triaging a 403, the dispatcher logs `Denied
<field>: ...`; a resolver denial carries the resolver's own message.

**Triaging a deploy where every operation returns 403.** Deny-all is correct when
the manifest is missing, unparseable, of an unsupported version, or carries an
entry in a shape the check cannot evaluate — but per-request it is
indistinguishable from a legitimate denial, so the dispatcher announces the
condition once per cold start at ERROR under the fixed marker
`API_RBAC_MANIFEST_UNAVAILABLE`, followed by the specific cause. Alarm on that
string in the dispatcher's log group: it means the bundled policy file is broken
(a build or packaging fault), not that the callers lack the groups they need. The
status stays 403 rather than becoming a 5xx, because the request genuinely is
unauthorized and a 5xx would invite a retry.

> **⚠️ Adding an API operation now includes declaring its required groups** in
> `scripts/api_rbac_expectations.yaml` and regenerating the manifest. Skip that
> and the new operation returns 403 for every caller, including Admin. Fix it by
> declaring the groups — never by widening an existing entry or letting an
> unmapped field through. See `.claude/skills/api-rbac-test/SKILL.md`.

### Layer 1: Authentication at the API, and the declared group policy

The UI reaches the backend over an **API Gateway REST API** with a single route,
`POST /op/{field}`, fronted by a **Cognito User Pools authorizer**. That
authorizer **only authenticates**: an unauthenticated or invalid-token request is
rejected with **401** before any code runs, but the authorizer does not know
which Cognito group a field requires. AWS AppSync used to evaluate the schema's
group directives itself; it has been removed (see
[AppSync → REST API Migration](./migration-appsync-to-rest.md) §4), so the group policy is enforced by the dispatcher's
default-deny floor (Layer 0) and, per object, by the resolvers (Layer 2) — never
by the authorizer.

What Layer 1 still contributes is the *declared* policy and the input boundary:

- **The declared policy.** `nested/api-resolvers/src/api/schema.graphql` keeps a
  `@aws_cognito_user_pools(cognito_groups: [...])` directive on every mutation
  and most queries. No AWS service evaluates these directives any more — they are
  the machine-readable **source of truth** for which groups an operation
  requires, and `make api-test-static`
  ([`scripts/sdlc/scan_api_rbac.py`](../scripts/sdlc/scan_api_rbac.py)) fails the
  build when a directive, `scripts/api_rbac_expectations.yaml`, and the resolver
  that actually enforces the check disagree. Keep using
  `@aws_cognito_user_pools(cognito_groups: [...])` when adding an operation, and
  never `@aws_auth(...)`, which the scan does not recognize.
- **Input-shape validation.** The dispatcher validates each request's arguments
  against a build-time spec generated from the same schema
  (`api_validation_spec.json`), rejecting unknown arguments, missing non-null
  arguments, wrong JSON types and out-of-set enum values with **400
  BadRequest** — the boundary check the GraphQL schema used to perform for free.

The tables below therefore list the groups each operation **requires**; the
enforcement itself is Layer 2.

**Key mutations and their allowed roles:**

| Mutation | Allowed Roles |
|----------|---------------|
| `deleteConfigVersion` | Admin |
| `deleteConfigProfileRevision` | Admin |
| `deleteDocumentVersion` | Admin |
| `listTenants`, `putTenant`, `deleteTenant` | Admin |
| `restoreConfigProfileRevision`, `labelConfigProfileRevision` | Admin, Author |
| `listConfigPrefixMappings`, `putConfigPrefixMapping`, `deleteConfigPrefixMapping`, `listConfigPrefixMappingHistory` | Admin. A prefix mapping *assigns* a Configuration Profile to everything arriving under an S3 prefix, so writing one decides which scoped users can see those documents — the same side of the line as minting a profile, not the same side as editing one's content |
| `resolveConfigPrefixMapping` | Admin, Author. A read-only dry run ("what would this key process under?") serving the upload form, so Author is the lowest role that can use it — a Viewer cannot upload. **Scope-filtered**: a caller outside the resolved profile's scope is told the destination is out of scope and nothing else — not the profile's name, not the revision, and not the **mapping prefix**. The `reason` field is returned, carrying one fixed sentence that names none of those, because it is what the upload panel renders as the whole body of its alert. The prefix is withheld because the caller supplied a *key*, so returning the mapping that governs it reveals where the boundary sits, and a probe at a time that reconstructs the routing policy `listConfigPrefixMappings` is Admin-only to protect. The subject of the check is every profile the answer could *disclose*, not the one it selected — a refusal names the mapped profile in its reason while resolving to no profile at all, and metadata precedence resolves to the caller's own in-scope profile while explaining that it beat the mapping's |
| `createUser`, `updateUser`, `deleteUser` | Admin |
| `updatePricing`, `restoreDefaultPricing` | Admin |
| `updateModelConfigLimits`, `restoreDefaultModelConfigLimits` | Admin |
| `deleteDocument`, `updateConfiguration`, `setActiveVersion` | Admin, Author. `setActiveVersion` applies the profile-name rule `updateConfiguration` applies, so a name no profile can have, including the table's reserved names, is refused |
| `uploadDocument`, `reprocessDocument`, `abortWorkflow` | Admin, Author. `uploadDocument` writes the Input, Output and Evaluation Baseline buckets only, never the Configuration bucket (its `config_library/` and `samples/` key spaces) or the Test Set bucket. An Output- or Evaluation-Baseline-bucket key must sit under a tracked document inside the caller's configuration-profile scope, and `fileName` must be a file name rather than a path. In the Output bucket the only object it writes is a page's text (`<document>/pages/<n>/result.json`, or `parsedResult.json` in Blueprint mode), and it refuses that for a document in a review queue (`QUEUE_MANAGED`); section results, review objects, recorded usage, summaries and run objects are refused. In the Evaluation Baseline bucket it refuses a Test Studio run's document for every role, as `copyToBaseline` does. `uploadDocument` and `uploadSampleDocument` refuse a `version` that names no existing profile, or a `revision` the profile does not keep, as `reprocessDocument` refuses a profile that does not exist. All three hold a named revision to the rule in [Running a chosen revision](#running-a-chosen-revision). An Input-bucket upload to the key of a tracked document replaces it, so that document's own profile must be inside the caller's scope (refused with the same message as an out-of-scope artifact) and a document in a review queue is refused for every role (`QUEUE_MANAGED`); `uploadSampleDocument` checks every file of a sample before it copies any. `reprocessDocument` answers with a result for each document; a document outside the caller's scope refuses the whole request |
| `getReprocessOptions` | Admin, Author. The steps each named document can be reprocessed from; scope-checked like `reprocessDocument`, and it reads only |
| `getProcessChangesPlan` | Admin, Reviewer. What `processChanges` would run for the document as saved: the step the run starts at, its steps and the sections extracted again. It starts no run and writes nothing. A caller who is not an Admin passes the same review-ownership, review-state, document-status and configuration-scope checks as for `processChanges`; a document in a review queue is refused (`QUEUE_MANAGED`) |
| `sendBackReviewItem` | Admin, Annotator, Reviewer. The item's holder, or an Admin, within their configuration scope |
| `getReviewCompletionPlan` | Admin, Annotator, Reviewer. What completing the review, or sending the document back, would run: the step each run starts at, its steps and the sections extracted again. It starts no run. The item's holder, or an Admin on an item that is open or assigned, within their configuration scope |
| `testRoutingTable`, `getReviewQueueReferences` | Admin |
| `validateRoutingCondition` | Admin. Checks one routing condition with the check a profile save runs and answers whether Save would accept it, with the message and column when it would not. It reads no profile and no document and writes nothing; the condition is at most 4 KiB and the class lists at most 1 MiB |
| `convertRoutingDmn` | Admin, Author, Viewer. A pure conversion between a routing section and DMN XML: it reads no profile and no document |
| `addTestSet`, `addDocumentsToTestSet`, `listBucketFiles` (import by file pattern searches a whole bucket, so it is not offered to Authors) | Admin |
| `startTestRun` (a request that sends `documentClass` or `documentSections`, which only the Test Studio resolver's own runs carry, is refused), `addTestSetFromUpload` (the archive lands at `<test_set_id>/<fileName>`, and `fileName` must be a file name rather than a path), `createEmptyTestSet`, `deleteTests`, `deleteTestSets` | Admin, Author |
| `addDocumentsToTestSetFromUpload` (the same archive rule as `addTestSetFromUpload`; the extractor acts only on an archive at `<test_set_id>/<name>.zip` for a set that is waiting for one), `addDocumentsToTestSetByKey` (exact document keys, each checked against the caller's configuration-profile scope before anything is copied; not a bucket search), `removeDocumentsFromTestSet`, `updateTestSet`, `publishTestSetVersion` | Admin, Author. `updateTestSet`'s `claimLeaseMinutes` is the test set's queue time limit, an Admin-only queue setting (`updateTestSetQueue`), so a request from anyone else that sends it is refused |
| `syncBdaIdp`, `uploadDiscoveryDocument`, `deleteDiscoveryJob`, `autoDetectSections` | Admin, Author. A `syncBdaIdp` (`syncBlueprints`) that names a project with `bdaProjectArn` writes every profile that uses that project, so for a caller who is not an Admin each other profile the deployment associates with it (one that links it, or one it was created for) must be inside the caller's scope and one they may write; otherwise the sync is refused without naming that profile |
| `copyToBaseline` | Admin, Author |
| `createFinetuningJob`, `deleteFinetuningJob` | Admin, Author. `createFinetuningJob` records the starter's Cognito `sub` on the job, and an Author deletes only a job whose recorded `sub` is their own; an Admin deletes any job, and a job that records no starter only an Admin. Anyone else is refused with **403** |
| `processChanges` (a caller who is not an Admin must own the document's open review, the review must not be finished, the document must not be processing, and the document must be inside the caller's configuration-profile scope — the same checks as `saveSectionReviewEdits`, plus the document-status and scope checks) | Admin, Reviewer |
| `skipAllSectionsReview` | Admin, Reviewer |
| `bulkSkipAllReviews` (by-profile requests refused unless the profile is in the caller's scope; selected documents scoped one by one, see below), `sendToReview` (each document scoped by its own profile) | Admin, Reviewer |
| `getBulkReviewJob`, `listBulkReviewJobs`, `cancelBulkReviewJob`, `deleteBulkReviewJob` (a Reviewer reads, cancels and deletes only the jobs they requested; another user's job reads as not found; an Admin can act on every job). Deleting a job removes its document results with it and frees the one-running-job lock if it held it; a `clientRequestId` returns the job it created while that job exists, and starts a new one after it is deleted | Admin, Reviewer |
| `completeSectionReview`, `claimReview`, `releaseReview` | Admin, Reviewer, Annotator (an Annotator only for a document of a test set in their `allowedTestSets`, and `completeSectionReview` only for one assigned to them; a Reviewer only for a production document; on a production document all three refuse a finished review, and `completeSectionReview` requires a caller who is not an Admin to own the review) |
| `saveTestSetDocumentSection`, `saveTestSetDocumentSectionDraft`, `releaseTestSetDocument`, `updateTestSetDocumentSections` | Admin, Author, Annotator (an Annotator only for a document assigned to them; an Author edits authored ground truth only, so the three saves, like `reextractTestSetDocument`, refuse an Author a document with a review copy) |
| `saveSectionReviewEdits` (saves a section's corrections without completing the review; a Reviewer must be the document's review owner) | Admin, Reviewer |
| `saveDocumentSectionEdits` (saves field edits to one section result, and its evaluation baseline, outside a review queue: the document must be inside the caller's configuration-profile scope, checked before it is read and again through `_assert_caller_may_process(edit_only=True)`; a document in a review queue is refused (`QUEUE_MANAGED`), and so is one still processing; a section saved since the editor loaded it is refused (`STALE_EDIT`); a save carrying a baseline is refused for a Test Studio run's document, as `copyToBaseline` refuses it, and any other save to a Test Studio run's document is refused to a caller who is not an Admin) | Admin, Author |
| `sendAgentChatMessage` | Admin, Author, Viewer (Reviewer and Annotator excluded; also IAM for backend) |
| `deleteChatSession`, `deleteAgentJob` | Any assigned group (`ANY_GROUP`), further session-scoped; see note below |
| `markInboxMessages`, `markAllInboxMessagesRead`, `deleteInboxMessages`, `clearReadInboxMessages`, `updateInboxPreferences` | Any assigned group (`ANY_GROUP`); every key is built from the caller's verified identity, so another user's message id is not found |
| `updateChatSessionTitle`, `updateAgentChatMessage` | **Not reachable.** Both are declared in `schema.graphql` and in neither routing surface (`FIELD_FUNCTION_MAP`/`FIELD_ALIASES` and `ddb_direct._HANDLED`), so default-deny refuses them to every caller including Admin. The backend writes DynamoDB directly and does not need them |

> **Agent Chat authorization**: `sendAgentChatMessage` and `listAvailableAgents` restrict Agent Chat to **Admin, Author, Viewer** (Reviewer and Annotator excluded). The restriction is declared in `schema.graphql` **and** enforced server-side in each resolver via a `_caller_in_groups` check — the single REST route's Cognito authorizer only authenticates, so the group gate lives in the resolver. The IAM backend publish path has no Cognito identity and is not group-checked. `POST /chat/agent` on the chat-streaming Function URL, which commercial deployments stream agent chat through, applies the same check from the caller's verified ID token before the stream opens. `listChatSessions` remains open to any authenticated user, bounded by a DynamoDB key condition on the caller's own partition; `getChatMessages` and the session-scoped **mutations** (`deleteChatSession`, `deleteAgentJob`) additionally require an assigned group.
>
> *(Previously the Reviewer exclusion was UI-only — tracked as accepted-risk gap GAP-03 — because AppSync could not combine a `cognito_groups` restriction with `@aws_iam` on one field. AppSync has since been removed, so the real groups are now enforced.)*

**Key queries and their allowed roles:**

| Query | Allowed Roles |
|-------|---------------|
| `getDocument`, `listDocuments`, `listDocumentsByDateRange` | Any assigned group (`ANY_GROUP`); configuration-profile scope applied server-side on top (see [Scope Enforcement Points](#scope-enforcement-points)) |
| `lookupDocumentsByAttribute` | Admin, Author, Viewer. Each hit is filtered by the caller's `allowedConfigVersions`, and for a Viewer who holds neither Admin nor Author a Test Studio run's document is left out (see [Test Studio run documents](#test-studio-run-documents)); the `nextToken` is sealed, because its resume point can be a document either filter left out |
| `listIndexedAttributeKeys` | Any assigned group (`ANY_GROUP`). Returns the indexed attribute key names only, no document |
| `getDocumentVersion`, `compareDocumentVersions` | Any assigned group (`ANY_GROUP`) |
| `listDocumentHistory` | Any assigned group (`ANY_GROUP`), scope-checked: the same document scope and Test Studio run rule as `listDocumentVersions`. Returns the document's history entries newest first, review notes included, for every group whose scope covers the document; the `nextToken` is sealed to the caller, the document and the kind |
| `getFileContents`, `getFilePresignedUrl`, `getFilePresignedUrls` | Any assigned group (`ANY_GROUP`) and the bucket allow-list, **plus** the read rule each allow-listed bucket declares in `READ_SCOPE_RULES` (`nested/api-resolvers/src/lambda/get_file_contents_resolver/index.py`). `document` (Input, Output and Evaluation Baseline buckets): the owning document's configuration profile must be within the caller's `allowedConfigVersions`, and Test Studio run documents are withheld as [Test Studio run documents](#test-studio-run-documents) describes. `profile-or-library` (Configuration bucket): a `config_revisions/<profile>/` key's profile must be within `allowedConfigVersions`, while `config_library/` and `samples/` are bundled content any group reads. `test-set` (Test Set bucket): Admins and Authors read every test set, an Annotator reads only the test sets in its `allowedTestSets` (none when it has no scope), and every other group reads none. `unpartitioned` (Working, Reporting and Discovery buckets): no per-user partition is declared, so the group floor and the allow-list are the whole control, and wiring one of these buckets to the resolver would make every object in it readable by any assigned group unless its rule is changed first. The template does not wire the Working, Reporting and Discovery buckets to the resolver, so the allow-list refuses every read of them (403). The `allowedConfigVersions` rules narrow a **scoped** caller only; a caller whose row sets none is deliberately unrestricted, which is every user until an Admin sets a scope, so in a default deployment any assigned group reads the Input, Output and Evaluation Baseline objects and the Configuration bucket's revision bodies, apart from Test Studio run documents, which a caller holding none of Admin, Author and Annotator cannot read. A document's review data in the Output bucket, and any copy of it in the Evaluation Baseline bucket (under `<ObjectKey>/review/`: its review status object, the drafts reviewers save and the copies a review keeps, and a workflow case's review result under `cases/<case>/<step>/review/`) is read only by Admin, Reviewer and Annotator, the groups `getReviewItem` admits, whatever the caller's scope. A bucket outside the allow-list, or an object outside a scoped caller's scope, is **403** `Unauthorized`; the message names neither the bucket, the allow-list, the document, nor whether any of them exist |
| `listDocumentsDateHour`, `listDocumentsDateShard` | Admin, Author, Annotator. Raw index rows carrying object keys, Test Studio run documents included, with nothing on the row to filter those on; also refused to any caller with a configuration scope |
| `getDocumentCount`, `listDocumentVersions`, `getStepFunctionExecution` | Any assigned group (`ANY_GROUP`). These return no extracted value themselves, but they return the keys, section and page URIs, extracted-attribute names, model-written page descriptions and execution detail that lead to one, and that chain was measured composing end to end for a caller in no group. `getDocumentCount` and `getStepFunctionExecution` keep their config-version scope on top, and `getStepFunctionExecution` returns the stack traces of failed processing functions to an Admin only (every other group sees each failure's error type and message, and the Error Analyzer agent's tools apply the same rule to the logs, execution history, records and traces they return; see [Agent tools answer as the caller](#agent-tools-answer-as-the-caller)); the narrowings above other than the Admin-only stack traces stand down for a self-registered caller, who is not a Reviewer and whose absent UsersTable row means "unrestricted" |
| `getPricing`, `getModelConfigLimits`, `calculateCapacity` | Admin, Author, Viewer |
| `getConfigVersions` | Admin, Author, Viewer, Reviewer, Annotator, filtered to the caller's `allowedConfigVersions`. A row is a profile's name, description, timestamps, BDA project and sync state and whether only an Admin writes it, never its configuration |
| `getConfigVersion` | Admin, Author, Viewer, Reviewer, Annotator. A Reviewer or an Annotator receives only the profile's class names and descriptions, which the annotation class dropdown reads, never the rest of the configuration |
| `listConfigProfileRevisions`, `getConfigProfileRevision` | Admin, Author, Viewer |
| `listAvailableAgents` | Admin, Author, Viewer (Reviewer and Annotator excluded; enforced server-side — see Agent Chat note above) |
| `listChatSessions` | All authenticated, session-scoped by a DynamoDB key condition on the caller's own `userId` |
| `getChatMessages` | Any assigned group (`ANY_GROUP`), plus the session-ownership check. The message read is keyed on `sessionId` alone, so ownership is a separate verification rather than a key condition: the caller must be the owner `ChatSessionOwnersTable` records for the session id (see [Chat sessions belong to the signed-in user](#chat-sessions-belong-to-the-signed-in-user)). It denies when its tables are unconfigured. An operator can still turn it off with `ENFORCE_CHAT_SESSION_OWNERSHIP=false`, and transcripts can quote document content, so the group floor sits under a check that can be switched off |
| `getAgentChatMessages` | **Not reachable.** It is declared in `schema.graphql` and in neither of the two surfaces the dispatcher routes from — `FIELD_FUNCTION_MAP`/`FIELD_ALIASES` and `ddb_direct._HANDLED` — and it has no entry in the manifest the dispatcher authorizes against, which denies by default. So it returns 403 to every caller including Admin. Schema-only surface; use `getChatMessages` |
| `submitAgentQuery`, `getAgentJobStatus`, `listAgentJobs` | Admin, Author, Viewer |
| `listConfigurationLibrary`, `getConfigurationLibraryFile` | Admin, Author, Viewer |
| `listDiscoveryJobs` | Admin, Author |
| `getTestRun`, `getTestRuns`, `getTestRunStatus`, `compareTestRuns`, `getTestSets`, `validateTestFileName` | Admin, Author |
| `listFinetuningJobs`, `getFinetuningJob` | All authenticated — whole-deployment job, model and deployment state, with no per-caller scope (the rows record no owner). A failed job's `errorMessage` carries the stack trace of the failed step's function to an Admin only; every other caller sees its error type and message, the rule `getStepFunctionExecution` follows. The UI surfaces them to Admin and Author only. The projection deliberately carries no dataset location, and `finetuning_jobs_resolver/test_projected_keys.py` pins its key set so that cannot change silently |
| `validateTestSetForFinetuning`, `listAvailableModels` | **Not reachable.** Declared in `schema.graphql` and routed from nowhere, so default-deny refuses them to every caller including Admin |
| `queryKnowledgeBase` | Any assigned group (`ANY_GROUP`); the resolver itself has no group check (GAP-02), so the dispatcher's floor is the only one. For a caller without Test Studio, an answer citing a Test Studio run document is withheld (see [Test Studio run documents](#test-studio-run-documents)), and for a caller with a configuration scope, an answer citing a document outside it (see [Scope Enforcement Points](#scope-enforcement-points)) |
| `sendChatDocumentMessage` | Any assigned group (`ANY_GROUP`), on the REST route and, from the verified ID token, on the chat Function URL. Both register the session id to the caller or refuse it when another user owns it, then refuse a turn on a document the caller may not read with the 403 `getDocument` gives (the caller's `allowedConfigVersions`, and a Test Studio run's document for a role without Test Studio; an untracked key gets the same 403), and forward the caller's verified claims, from which the processor enforces the scope again; a scope it cannot evaluate denies the turn. A `modelId` the chat panel does not offer is refused with a 400 (see [Document chat runs on an offered model](#document-chat-runs-on-an-offered-model)). A call with one of the processor's `assistant_*` methods that carries a user identity is refused unless the owner registry already records that user as the session's owner, and never creates an owner record; only a call with no identity at all is the processor's own |
| `onChatDocumentMessageUpdate` | **Not reachable.** Declared in `schema.graphql` and routed from nowhere, and the manifest the dispatcher authorizes against carries no subscription fields at all, so default-deny refuses it to every caller including Admin. Its one UI call site is gated off under the `httpapi` transport; replies arrive over the streaming Function URL instead |
| `listUsers` | **Admin** — it returns every user's email and role. A non-admin reads their own record through `getMyProfile` instead |
| `getMyProfile` | All authenticated |
| `listInboxMessages`, `getInboxUnreadCount`, `getInboxPreferences` | Any assigned group (`ANY_GROUP`); every key is built from the caller's verified identity, so another user's message id is not found |

**Note**: The `updateConfiguration` mutation is schema-level restricted to Admin+Author, but the resolver additionally enforces that a `saveAsDefault` operation within that mutation is **Admin-only**. Save as Profile (`saveAsVersion`) follows the profile write rule below, so an Author may create a profile within their scope.

#### Routing rules and other Admin-only settings

A profile's `routing` section decides which documents are reviewed and by whom, so
only an Admin may change it. The same holds for the settings that decide what the
pipeline's own roles invoke and which safety policy a document is held to:

- `hitl`, the human-review switch and its thresholds;
- `malware_scanning`, the policy applied to malware-scan verdicts;
- `model_routing`, the hook-only model policy;
- `preprocessing` and `postprocessing`, the standalone pipeline hooks, and every
  step's `postHook` list;
- `value_protection`;
- every field naming a function or resource a step invokes, at any depth: a field
  named `arn` or `endpoint` or ending in `_arn`, such as a LambdaHook model's
  `model_lambda_hook_arn` and a decision model's `endpoint`.

The list is in `idp_common.config.admin_settings`, and the function fields are found
from the configuration model's declared fields, so a new one is covered without
being listed. Class schemas are not searched, because their property names are the
user's own.

`updateConfiguration` (in every mode: an edit, Save as Profile, Reset to default)
and `restoreConfigProfileRevision` compare these settings before and after the save;
when one differs and the caller is not an Admin, the save is refused with **403**,
the refusal names the settings, and nothing is written. A new profile is compared
with the profile it copies, or with `default`, so an Author's copy keeps the hooks it
copied but cannot add or change one. The same caller's save of any other setting
goes through. For other roles the Configuration editor shows every one of these
settings read-only, with a note saying only an Admin can change it, and the Routing
Rules tab is read-only; that is a convenience, and the refusal is the control. The
editor learns which settings to show read-only from the schema `getConfigVersion`
returns, which the API marks `adminOnly` from the same `admin_settings` definition the
refusal uses, so the two cannot differ. The JSON and YAML views of the editor are not
restricted field by field: a change made there to one of these settings is refused on
save like any other. A configuration uploaded with the CLI or the SDK is not
role-checked; it is authorised by the caller's AWS credentials.

A LambdaHook function is named in any of the forms Lambda accepts (a full ARN, an ARN
with an alias, a bare name, `name:alias`), and in every form its name must start with
`GENAIIDP-`, the prefix the pipeline roles' invoke grants are scoped to. A decision
model whose backend is `lambda` follows the same rule for its `endpoint`. Both are
checked when a profile is saved from the web UI, for an Admin as for an Author: a
save that sets or changes one of them to a function without the prefix is refused as
a `ValidationError` naming the setting and the reason, instead of being stored and
failing on the first document. On an edit of a profile that already exists, a value
already stored is not re-checked by a save that leaves it unchanged, so a profile
saved before the rule stays editable. Save as Default compares with the stored
`default`, so a non-prefixed value it would carry into `default` is refused until it
is corrected.

A save that creates a profile is checked in full: every LambdaHook and `lambda`
decision-model function the new profile names must have the prefix, including one
copied unchanged from another profile. That covers Save as Profile with or without a
profile to copy, the PII anonymizer's pairing and the Custom Models create-profile
flow, an ordinary save to a name that does not exist yet, and a CLI or SDK upload to
a new profile name. A stored non-prefixed value therefore cannot spread to a new
profile through any of these saves; Reset to default onto a new name is the one
exception, below, and copies `default` as it is. When a refused value is the one stored in `default`, or in the profile
Save as Profile copies, the refusal names that profile. A new profile
starts from `default`, so while `default` names a function without the prefix, a
new profile that keeps that setting is refused; an Admin corrects it in `default`. A
revision restore and Reset to default are not checked, because they are
the ways back from a bad profile; for those, and for a CLI or SDK upload to an
existing profile, the call itself still refuses such a name when a document is
processed.

Each of these writes is conditional on the configuration the operation read. When
another save lands between that read and the write, the change is applied again
to the newer configuration and the guard compares against that, so a concurrent
save is never overwritten with the configuration read before it, and a routing
change an Admin saved meanwhile is kept. An operation that cannot complete after a
few such attempts answers with a `Conflict` error, and its write over the newer
configuration is refused.

#### Profiles only an Admin writes

Two kinds of profile are written by Admins only, whichever operation writes
them: `default` and a stack-managed profile. A profile that does not exist yet is
created by the write, and an Author may create one within their configuration
scope: an Author with no scope any new name, an Author scoped by pattern only a name
one of their pattern entries matches, and an Author scoped to exact names none.
`default` and the names a stack deployment writes as stack-managed profiles
(`STACK_MANAGED_PROFILE_NAMES`, one per directory of `config_library/managed_config`)
are Admin-only to create too, whether or not this deployment holds them yet. A new
profile is neither active nor mapped to a prefix; prefix mappings and deleting a
profile stay Admin-only. An Author's Save as Profile only creates (naming an existing
profile is refused), and the profile it copies (`copyOf`) must be within the caller's
scope, checked before it is read; the copy keeps that profile's routing rules, which
the Author may not change. A restore and a label never create a profile. The rule is decided
from the stored profile rather than from the request, so it holds on every route
that writes a profile's configuration: `updateConfiguration` in every mode,
`restoreConfigProfileRevision`, `labelConfigProfileRevision` (a label keeps a
revision from retention pruning), `syncBdaIdp` (every direction, since
`cleanup_orphaned` records the profile's BDA link too), discovery
(`uploadDiscoveryDocument` when it creates a
job, `startMultiDocDiscovery` and `uploadMultiDocDiscoveryZip`), where it is
checked before any upload URL is issued and before **Replace** clears anything,
and the Test Set Generator extension, which writes a document class into a profile
(see [Who can write which profile](./extensions/idp-data-generator.md#who-can-write-which-profile)).
A non-Admin is refused with **403**, or on `syncBdaIdp` with that resolver's
in-band `Unauthorized` result, or for a name outside their scope with
`updateConfiguration`'s in-band `Unauthorized` result, which names their scope and
reads the same whether or not the profile exists. The rule is enforced in
`ConfigurationManager.profile_write_check` (`profile_create_refusal` for a new
name); `syncBdaIdp` creates no profile for an Author. `syncBdaIdp` writes no
profile for an Admin either: in every direction it refuses a `versionName` that names
no profile, or none, with an in-band `NOT_FOUND` result before it reads the profile's
project or writes its tracking row, because the blueprint service would read the missing
profile as one with no classes, and `cleanup_orphaned` would then delete every blueprint
of the named project that the stack owns.

On a profile an Author may write, an Author may set a label on an unlabelled
revision, re-send its label and change its notes, but clearing or replacing an
existing label is Admin-only, because a revision that loses its label can be
pruned and deleting a revision is Admin-only. A refusal is a **403**; the rule is
enforced in `ConfigurationManager.label_revision`.

`getConfigVersions` reports the same decision for each listed profile as
`adminOnlyWrite`, which the Discovery panels' profile pickers read to offer a
non-Admin only the profiles they may write. That is a convenience; the write
routes above still decide.

A configuration written with the CLI or the SDK (`idp-cli config-upload`) is
authorised by the caller's AWS credentials on the configuration table and bucket,
as every such upload is, and is not role-checked.

#### Operations the SDK and CLI invoke directly

Two resolver functions also accept a direct Lambda invocation, with no REST route
and no signed-in user. Permission to invoke the function (`lambda:InvokeFunction`,
an IAM permission of the deployment's operators) is the authorisation:

| Function | Operations | Caller | Treated as |
|---|---|---|---|
| Reprocess resolver | `reprocessDocument`, `getReprocessOptions` | The SDK and CLI | Trusted and unscoped, as a direct invocation of the abort resolver is |
| Reprocess resolver | `reprocessDocument` | The MCP handler, passing the signed-in caller it acts for | That caller: Admin or Author is required, and the caller's configuration scope applies |
| Reprocess resolver | `reprocessDocument` | The review queues resolver, for a send-back | Trusted: the review queue service has authorised the reviewer |
| Review queues resolver | `listReviewQueues`, `createReviewQueue`, `updateReviewQueue`, `deleteReviewQueue` | The SDK and CLI | A system Admin. Every other review operation is refused without a signed-in user |

A request that arrives through the REST API cannot claim to be a direct invocation:
the fields a direct caller passes are read only when the event carries no identity.

#### Which roles in the deployment can invoke a resolver

A resolver takes its caller from the invocation event. Through the REST API that is
the identity API Gateway's Cognito authorizer verified, but a principal that invokes
the function directly writes the whole event itself, including the identity or its
absence. So who holds `lambda:InvokeFunction` on the resolver functions is part of the
authorization model, and the deployment keeps that set narrow:

- The REST API's dispatcher is the only role granted invoke across the resolvers, and
  its grant names each function its field map routes to. No role holds a stack-wide
  `function:<StackName>-*` invoke grant.
- The other roles that invoke a resolver name the one function they call: the MCP
  handler's reprocess tool, a review queue send-back, deleting or aborting a Test
  Studio run, starting a run from a test set, and two resolvers that re-invoke
  themselves asynchronously.
- The upgrade neutraliser, which probes the previous release's custom-resource
  functions during an upgrade with an event its shim answers, is denied every
  function carrying the resolver tag. The MCP credential manager is one of its
  targets, and no released copy of it carries the tag, so the probe reaches the
  old copy while the current one is denied.
- Every resolver carries the tag `idp:api-resolver=true`, and the roles whose invoke
  grants are patterns — the pipeline's `GENAIIDP-*` decision-model and custom-prompt
  Lambdas, and the pipeline-hook dispatcher's `GENAIIDP-*` and `idp:feature-id` tag
  grants — are denied every function carrying that tag, whatever the stack is named.

`scripts/tests/test_resolver_invoke_grants.py` derives the resolver set from the
dispatcher's field map, reads every invoke grant in the parent template, the nested
stacks and the feature stacks, and fails if a role not on its list can reach a
resolver.

⚠️ This bounds the roles the deployment creates. An IAM principal of the account that
an operator grants `lambda:InvokeFunction` on these functions, directly or through a
broad policy, can still invoke a resolver with an event of its own making, which is
how the SDK and CLI paths above work. Grant that permission only to principals you
would trust with the operations those functions perform.

#### The status a refusal arrives with, and why it matters operationally

The dispatcher runs each resolver in a separate Lambda, so only two things survive
the invoke: the exception's **class name** and its message. It picks a status from
those — `PermissionError`/`AuthorizationError`, or a message beginning
`Unauthorized`/`Forbidden`, becomes **403 `Unauthorized`**; `ValueError`/`KeyError`
becomes **400 `BadRequest`**; `ResourceNotFound` becomes **404 `ResourceNotFound`**;
anything else becomes **500 `InternalError`**.

The message of a 403, 400 or 404 is the resolver's own and reaches the caller
unchanged, which is how a resolver tells the user what to do (`NOT_CLAIMED`,
`QUEUE_MANAGED`, `REVIEW_FINISHED`). A 500 does not carry the exception's text: the
caller gets "An unexpected server error occurred. Request ID: …" with the same id in
`errors[0].requestId`, and the dispatcher logs the full error under that id, which
is its Lambda request id. The one exception is `ReportedServerError`
(`idp_common.api_adapter`), a 500 whose message the resolver wrote for the caller and
which is passed through. `deleteDocument` uses it to say which documents could not be
completely deleted, and the file-read, chat-history, chat-session-list and
sample-link resolvers use it for their "Contact an administrator" messages.

The 404's errorType is deliberately `ResourceNotFound` and not the `NotFound` the
dispatcher already returns for an operation this deployment does not route: the live
RBAC harness reads a bare `NotFound` from a feature probe as "this feature is
disabled, skip this operation", so collapsing the two would turn authorization
assertions into silent skips rather than passes.

That makes the status sensitive to how a resolver re-raises. A resolver that catches
its own exceptions and re-raises them wrapped loses both signals at once — the class
name becomes `Exception`, and prefixing the message moves the `Unauthorized` token
off the front, where the anchored prefix match can no longer see it. The refusal then
arrives as a 500.

Two things go wrong when that happens, and the second is the one that matters. An
operator debugging a legitimate 403 chases a server fault that is not there. And a
monitored 5xx rate starts counting deliberate policy denials, so a genuine spike in
server faults is masked by them, and a caller probing for reachable resources
inflates the fault signal instead of the authorization-denial signal. Refusals and
faults have to be separable to be alarmable.

#### Which control refused — `errors[0].authzControl`

Every authorization refusal arrives as **403** with `errorType: "Unauthorized"`, and
two controls that answer opposite questions produce it:

| Question | Control | Label |
|---|---|---|
| "do this caller's **groups** admit this operation?" | the field-level floor in `authz.py` — including an undeclared field and an `IAM_ONLY` operation | `api-group-floor` |
| "may this caller reach the **object** they named?" | a per-object control inside a resolver: the bucket allow-list, the write-once key rule, a chat session they do not own, a discovery job they did not start (or one that does not exist, which is refused the same way), a document selection that is unfinished or out of their configuration scope, the configuration profile of the document an object read belongs to, and a document or test run the caller may not act on under `idp_common.document_scope`'s rules (out of their configuration scope, no profile recorded, a Test Studio run's document for a role without Test Studio, or a key or run id nothing is tracked under, all refused alike), on every operation that lets that refusal through: `getDocument`, the document version and history operations, the test-run operations (`getTestRun`, `getTestRunStatus`, `compareTestRuns`, `deleteTests`, `abortTestRuns`) and the other one-document operations. The review operations (the review-queue item operations, the legacy section-review operations, `processChanges`, `getProcessChangesPlan` and `updateDocumentSections`) apply the same rule. An operation that catches such a refusal and raises its own, as `getStepFunctionExecution` does, carries its own refusal's label | `resource` |
| neither is established | a resolver refusal that did not declare which control it was. A resolver's own group check is here, and so is every fail-closed refusal about the **deployment** or the **principal** — a scope that could not be evaluated, a tracking-table read that stayed throttled, a table name the template did not wire | `resolver` |
| an invocation asserted its own `identity` | `normalize_event`, reachable only with `lambda:InvokeFunction` on the dispatcher | `unverified-identity` |

The two were indistinguishable in the response, which made one shape carry two
opposite verdicts about the group check. The live RBAC matrix drives every operation
with deliberately bogus arguments, so it provokes the second while asserting the
first, and eight cells of one run reported three per-object controls working
correctly as group-authorization failures — publishing `RBAC dynamic — FAIL ❌` for a
release whose authorization was fine
([#1308](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1308)).

⚠️ **`resolver` does not mean a group check answered**, and on the object-read path
it usually has not. Reading it that way is the mistake the label exists to prevent,
one layer in: a `resolver` label on `getFileContents`, `getFilePresignedUrl` or
`getFilePresignedUrls` means the refusal was about this **deployment** or about the
**caller's** scope being unreadable, not about the object and not about their groups
— a throttled tracking table, an unwired table name, an `allowedConfigVersions`
lookup that failed. Those are the cases to take to CloudWatch, and the strict
reading `resolver` gets downstream is what keeps them in the first row an operator
sees. A refusal about the object itself on those three operations says `resource`
([#1478](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1478)).

`authzControl` names the control, and it is **additive**: the status, the
`errorType` and the message are unchanged, and a consumer that does not read the
field sees exactly what it saw before. The label is attributed from **control flow**
and the exception **class**, never from the message — ⚠️ the message cannot carry
this. Resolver group refusals are worded `Unauthorized: <op> requires <groups>
group`, but so are several per-object ones (`Unauthorized: session not found for
this user.`, `Unauthorized: your configuration scope could not be verified`) and one
that is not an authorization refusal at all (`Unauthorized: uploads are not
configured for this deployment.`), so matching on prose classifies by the sentence a
resolver author happened to write.

**To declare a per-object refusal, raise `ResourceAccessDenied`**
(`idp_common.api_adapter`, a `PermissionError` subclass, so every mapping that keyed
on `PermissionError` still applies). It is recognised by **class name** across the
invoke boundary like `ResourceNotFound`, so a resolver whose image has no `idp_common` may
declare its own class of that name — the read-path copy of the S3 helper does. Keep
the `Unauthorized` message prefix, which is what maps the refusal to 403 rather than
500 on a dispatcher that predates the class.

⚠️ **An unlabelled refusal is read as the strict verdict, not the lenient one.** A
403 that is not positively attributed to a per-object control is treated as a group
refusal by every consumer, so forgetting to raise the class costs a visible failure
rather than a silent pass. The polarity has to be this way round: defaulting to
`resource` would let a genuine group-check regression inside a resolver read as a
known coverage gap. Two kinds of refusal are therefore still unattributed **by
design** — a resolver's own group check, which is a group decision, and the per-object
controls the live matrix cannot currently reach (`key_scope`'s refusals, the
profile-scope refusals in the reprocess, upload and list paths, and the
in-band `{success:false,error:{type:"Unauthorized"}}` 200 the configuration and sync
resolvers return, which the dispatcher passes through and never sees).
`deleteDiscoveryJob`'s refusals are labelled `resource` although the live matrix
no longer provokes them: it drives that operation with a job the matrix Author
started, so that the group floor is what its cells measure, and the label is
pinned offline instead. The same holds for `getDocument`, `listDocumentHistory`,
`listDocumentVersions`, `getDocumentVersion`, `compareDocumentVersions`,
`getFileContents`, `getFilePresignedUrl` and `getFilePresignedUrls`: a Viewer or
Reviewer is refused a key no document is tracked under, so the matrix drives them
with a document it seeds for the run, one every role may read, and removes it in
teardown. The review operations that name a document refuse a Reviewer the same key,
so the matrix drives the review-queue item operations, `claimReview`,
`releaseReview`, `completeSectionReview` and `updateDocumentSections` with that
document too. It is in no review queue and its legacy review is finished, so each
answers not found or refuses the finished review without acting on it.
`skipAllSectionsReview`, `saveSectionReviewEdits`, `processChanges` and
`getProcessChangesPlan`, which could act on it for an Admin, are driven with an empty
key, which they refuse as a bad argument before reading anything.

So, for any refusal you add: raise `PermissionError` for an authorization refusal
about the caller's groups — or `ResourceAccessDenied`, its subclass, when the
decision is about the **object** the caller named, so the refusal carries the label
the section above describes — `ValueError` for a bad argument, and
`ResourceNotFound` for an object that does not exist — a not-found raised as a `ValueError` answers 400, which is the inverse of
the convention and is not caught by the reintroduction guard (it matches only a bare
`Exception`). Do not let a catch-all re-wrap any of the three.
Log a denial at **WARNING** with a "Denied"/"Forbidden"/"Rejecting" verb and no
stack trace, and reserve `logger.error(..., exc_info=True)` for a real fault — a
denial logged as `Unexpected error` with a traceback is indistinguishable from a
crash in CloudWatch and in anything alarming on ERROR.

**S3 errors need care in both directions.** S3 answers a missing key with **403
AccessDenied** rather than 404 when the reader lacks `s3:ListBucket`, so "403 means
forbidden" reports an absent object as a permissions problem. In these resolvers the
caller's own credentials never reach S3 — the function's execution role does — so an
`AccessDenied` from S3 is this deployment's IAM, bucket policy or KMS grant, and is
correctly a 500, never the caller's 403. Where the two are genuinely
indistinguishable, say so in the log rather than guessing in the response, and do
not return S3's own message: its text separates `NoSuchBucket` from `AccessDenied`
from `Forbidden`, which is an existence oracle, and its wording for a denial is
literally "Access Denied", which client-side heuristics read as the caller's
problem.

### Layer 2: Server-Side Resolver Group Checks & Filtering

**This is where authorization is enforced.** Each privileged resolver Lambda —
and each RBAC-gated operation the dispatcher serves in process from
`ddb_direct` — reads the caller's `cognito:groups` claim at its entrypoint and
rejects the request with `PermissionError` (returned as **403**, `errorType:
"Unauthorized"`) if the caller is not in an allowed group. The required groups
mirror the Layer 1 tables above (Admin, Admin+Author, or Admin+Reviewer per
operation), and `make api-test-static` fails if any routable operation lacks a
recognized enforcement pattern.

**Identity-based filtering:** Lambda resolvers also apply finer-grained
filtering based on the caller's identity:

**Document Filtering:**
- **Admin**: See all documents
- **Author/Viewer**: See all documents, filtered by `allowedConfigVersions` if scope is set
- **Reviewer-only**: See only documents awaiting review that are unclaimed (pending, or released back to the queue) or claimed by them, plus configuration-profile scope. A completed or skipped review is listed only for the reviewer who owns it, and only on a document carrying the legacy `HITLTriggered` flag or one whose finished review was claimed again, which sets it back to in progress. `listDocuments`, `getDocumentCount` and `listDocumentsByDateRange` apply the same filter

**Configuration Filtering:**
- `getConfigVersions`: Returns only profiles in user's scope (or all if unrestricted)
- `getConfigVersion`: Rejects request if the profile is not in user's scope
- `listConfigProfileRevisions` / `getConfigProfileRevision` / `restoreConfigProfileRevision` / `labelConfigProfileRevision` / `deleteConfigProfileRevision`: Reject the request if the *profile* is not in user's scope

**User Management Filtering:**
- `listUsers`: Admin only — a non-admin is refused it at the dispatcher, not filtered inside it
- `getMyProfile`: Returns the calling user's own profile (including `allowedConfigVersions`)

### Chat sessions belong to the signed-in user

A chat session id is chosen by the browser and arrives in the request body, and chat
history is stored under it alone (`ChatMessagesTable`, keyed `PK=sessionId`, shared by
Agent Chat and Chat-with-Document). So what makes a history read the caller's own is a
record of whose the id is, kept in `ChatSessionOwnersTable` (keyed `sessionId`,
holding the owner's Cognito `sub`):

- **The first user of a session id owns it.** Every path that stores a turn —
  `sendAgentChatMessage`, `sendChatDocumentMessage`, and both routes of the
  chat-streaming Function URL — registers the id to the caller with a conditional
  write before it stores anything or starts the turn, and refuses with 403 when the
  id belongs to another user. The agent chat processor checks again before it builds
  the orchestrator.
- **Reading or deleting history needs the recorded owner.** `getChatMessages` and
  `deleteChatSession` accept only the owner the table records. The caller's own row
  in the per-user session list (`ChatSessionsTable`) does not count for an id that
  has an owner, because sending one message under any id creates such a row. Neither
  operation registers an id nobody has used, so asking about one cannot reserve it.
- **Conversation memory is keyed on the user and the session**
  (`conversation#<sub>#<sessionId>` in the agent memory table), so a turn only ever
  loads the caller's own earlier turns. A turn with no verified user is built with
  no memory and stores nothing.
- **A Document Knowledge Base conversation belongs to the user who started it.**
  `queryKnowledgeBase` records each Bedrock knowledge base session it starts in the
  same table, under a `knowledge-base#<session id>` key, and continues a session
  only for that user; a request naming another user's session is refused, and one
  naming a session with no record starts a new conversation.
- **The caller is always taken from verified claims.** On the REST API those are the
  claims API Gateway's Cognito authorizer verified. On the Function URL they come from
  the Cognito ID token the browser presents in the `x-idp-id-token` header, which the
  endpoint verifies; a `callerSub` in the request body is ignored.

Sessions written before `ChatSessionOwnersTable` existed have history and no recorded
owner. Each is registered, on first use, to the caller who holds the earlier record of
using it: their own `ChatSessionsTable` row, which is keyed by the caller's email
address (or `cognito:username`), or, on the REST path for Chat-with-Document, the
ownership row in the document-chat sessions table. A first message from a caller with
no such record is refused. Two things follow from the earlier record being what it is.
A row written under another user's session id before this release counts as a record,
so if two users both hold one, whichever uses the id first after the upgrade owns it.
And a new account with the same email address as a removed one inherits that address's
earlier sessions. The streaming document-chat route consults only `ChatSessionsTable`,
so a document-chat session from before this release that was used only through the
REST path is refused there to its own owner; the web UI starts a new session id for
each document chat, so it does not reuse one. Agent conversation memory written under
the earlier `conversation#<sessionId>` key is no longer read.

The owner row's expiry moves forward on every turn and is kept an hour past the
retention period, so it outlives the messages written under it.
`scripts/tests/test_session_keyed_storage.py` reports DynamoDB keys built from a
session or conversation id with no user component: keys passed to any DynamoDB
data-plane call in the dict shapes its module docstring lists (literals, `dict(...)`,
names assigned in the same or an enclosing scope, dicts filled in by subscript,
`update` or `setdefault`, merges, comprehensions, splats and `self` attributes), key
conditions and PartiQL parameters, and `#`-joined key strings. A file that
legitimately keys on the session id alone is listed there with its pinned site count
and the ownership check it relies on. What the scan cannot see — among others a key
handed between functions, a session id not named as one, a dict built by another
function call, and an indirect call — is listed in the same docstring.

### Agent tools answer as the caller

An agent's tools run with the processor's service role, which can read every
document, log group and trace of the stack. So that Agent Chat and Document
Analytics return nothing the REST API would refuse the same user, the processor
records the verified claims of the user a turn answers around the whole agent run
(`idp_common.agents.common.caller_context`), and every Error Analyzer tool that
reads a document, a configuration profile, or the stack's log lines and traces
checks them with the shared `document_scope` and `config_scope` helpers. The one
tool that reads only aggregate figures is open to every agent caller:

| Tool | Rule applied | Same rule as |
|------|--------------|--------------|
| `fetch_document_record`, `retrieve_document_context`, `analyze_workflow_execution`, `analyze_document_trace`, `search_cloudwatch_logs` with a document | The document's profile must be in the caller's `allowedConfigVersions`, and a Test Studio run's document is refused to a caller with none of Admin, Author and Annotator. One refusal for out of scope, unstamped and untracked | `getDocument`, `getStepFunctionExecution` |
| `fetch_recent_records`, `search_cloudwatch_logs` with no document, `search_performance_issues` | Admin, Author or Annotator, and no configuration scope: these return rows or log lines for every document of the stack, Test Studio runs' included, and cannot filter them | `listDocumentsDateHour`, `listDocumentsDateShard` |
| `fetch_pipeline_configuration` | The named profile must be in the caller's scope; a scoped caller naming none is refused | `getConfigVersion` |
| `analyze_system_performance` | Any agent caller: it returns this stack's aggregate trace counts, error and throttle rates and the names of its functions and state machines, and no document's content, record or log lines | none (aggregate figures only) |

Stack traces follow `getStepFunctionExecution`'s rule: only an Admin is shown them.
For every other caller, the tools in the first two rows remove every stack frame
from what they return before the agent reads it: Python and Node.js frames in log
lines (plain or inside a JSON log line), the `stackTrace` of a Lambda error payload
and of a Step Functions cause built from one, and the `stack` of an X-Ray
exception. The error type and message of every failure are kept, so the agent can
still say why a document failed. The redaction is the one the API uses
(`idp_common.stack_traces`). `fetch_pipeline_configuration` and
`analyze_system_performance` return no log, execution or trace text, so nothing is
removed from them.

The claims come from the invoking transport only: `sendAgentChatMessage` and
`submitAgentQuery` forward the groups, `email` and `sub` the dispatcher verified,
and `POST /chat/agent` forwards those of the ID token it verifies. A turn with no
recorded caller (a direct Lambda invocation with no `identity`) is refused by every
tool in the table except `analyze_system_performance`. Because Agent Chat is Admin, Author and Viewer only, a Viewer
gets the document tools for documents they may read and none of the reads across
every document.

The logs and traces are this stack's own: the log groups searched are those in the
stack's settings parameter, a document's trace id is read from this stack's
tracking row (an X-Ray annotation query would match every deployment in the
account), and `analyze_system_performance` analyses the stack it runs in and keeps
only the service-map nodes named for it: a node whose name is the stack name, or
the stack name followed by a hyphen, as CloudFormation names a stack's resources.
A name rule cannot separate a stack from another in the same account and Region
whose name extends it with a hyphen, so for a stack named `idp` the nodes of a
stack named `idp-prod` are reported too. When `search_cloudwatch_logs` finds no
log lines by a document's Lambda request ids, it searches for the document's full
object key as one phrase and returns only error lines that name that key, not a
longer key holding it, so another
document with the same file name under a different prefix is not reported. A
caller-supplied look-back, log-group
count or event count is clamped to the advertised maximum (168 hours, 50 groups, 50
events).

### Section search returns only the caller's documents

On a stack with [section search](section-search.md), the Analytics agent's
`search_document_sections` tool reads a vector index holding a section vector for
every stored document, whatever its profile. It applies the caller's limits itself
(`idp_common.agents.analytics.tools.section_search_tool`):

- With no recorded caller, it refuses before reading anything.
- For a caller whose `allowedConfigVersions` holds only literal profile names, the
  query itself is filtered on those profiles. A scope with a `*`/`?` pattern cannot
  be expressed as an S3 Vectors filter, so it is matched against each hit's
  profile instead, by the same rule the document APIs use.
- Every hit then passes the single-document rule (`caller_context.authorize_document`):
  the profile on the document's own tracking row must be in scope, and a Test Studio
  run's document is withheld from a caller without Test Studio. A hit whose
  document no longer exists is dropped for a scoped caller and for a caller without
  Test Studio.

A result names a document, a section, its class, pages and profile, and a
similarity, never page content. When hits were withheld and fewer results than
asked for remain, the result says so (`incomplete`), so the answer does not present
a short list as the whole.

### Analytics queries return only the caller's rows

The Analytics agent answers a question by writing SQL that its Athena tool runs
over the reporting database, which holds a row for every document the stack
processed. The tool limits every query to the rows the caller's document access
allows before Athena is called (`idp_common.agents.analytics.query_scope`), using
the limits `caller_context` records for the turn:

- **Configuration-profile scope.** For a caller with an `allowedConfigVersions`
  scope, every reporting table the query reads is replaced by a subquery that keeps
  only the rows whose profile the scope allows, matched as the document APIs match
  it: exact names and `*`/`?` patterns, and never a row with no profile.
- **Test Studio runs.** For a caller with none of Admin, Author and Annotator (of
  the roles that reach the agent, a Viewer), the subquery also leaves out the rows of every document a
  Test Studio run submitted: those under a run's `<run_id>/` prefix, and those the
  tracking table records as test-run documents. Both are read from the tracking
  table's `TypeDateIndex`. A run that has been deleted is no longer listed there,
  while its documents' reporting rows remain, so the subquery also leaves out every
  row whose key's first folder has a run id's shape, `<test set name>-YYYYMMDD-HHMMSS`
  (an upload folder named in that shape is left out with them; the batch ids the
  SDK and CLI generate end in a random suffix and do not match). The run list is
  reused for up to 30 seconds within one function
  instance. The index is complete only once the backfill an upgrade starts has
  finished, so the list is read only when the newest execution of the stack's
  `GSIBackfill` state machine succeeded (or there is none); while it runs, or if
  it failed, these callers' queries are refused.

The query is parsed with sqlglot's Athena (Trino) dialect, and what Athena receives
is the statement generated from the rewritten parse, which is parsed again to check
that every table reference carries its limit. The profile column is
`config_version`, or `profile` on `document_reviews`; the reporting writer records an
unstamped document under the profile `default`, so a scope that allows `default`
also reads those documents' rows.

The agent's table descriptions are not limited the same way. `get_database_overview`
and `get_table_info` describe the document classes, `document_sections_*` tables and
attribute names and descriptions of the **active** Configuration Profile, whatever
the caller's scope. That description is schema metadata and holds no document data;
the rows any query returns stay limited to the caller's access as described above.
A scoped caller whose profiles are not the active one sees the active profile's
classes described rather than their own.

A query the rewrite cannot limit is refused with a message and nothing runs:

| Refused to a limited caller | Why |
|-----------------------------|-----|
| A statement that does not parse, more than one statement, or anything but one `SELECT` query (`SHOW` and `DESCRIBE` included) | The rewrite can only limit a query it has read |
| A table that is not a reporting table: `information_schema`, another database or catalog, a table function, an unknown name | No limit is defined for it |
| A `WITH` query named like a reporting table, and `TABLESAMPLE` or time-travel clauses on a reporting table | The name or clause would make one reference mean two things |
| `rule_validation_summary`, `rule_validation_details`, `control_plane_hourly` and `data_plane_lambda_hourly`, to a scoped caller | These tables record no profile |
| The rollups `metering_hourly`, `metering_daily`, `metering_docs_hourly` and `metering_docs_daily`, to a caller without Test Studio | One row totals many documents, so Test Studio runs' documents cannot be taken out; the raw `metering` table answers the same questions |
| A scope entry with a `[...]` character class | It has no `LIKE` equivalent |

Every limit fails closed: a turn with no recorded caller, a scope that cannot be
resolved, a failed read of the Test Studio runs, or an index backfill that has not
finished refuses the query. An Admin, and
an Author with no scope, are unlimited, and their queries run as written. The MCP
`search` tool records the caller the gateway interceptor verified, so its queries
leave out Test Studio run documents for a Viewer; it remains refused to any caller
with a configuration scope (`unscoped_only` in `idp_common.mcp_access`). Under `TenantIsolationMode=Strict` or
an external grant source, Agent Chat remains Admin-only.

### Document chat runs on an offered model

`sendChatDocumentMessage` and `POST /chat/document` take an optional `modelId`.
It must be one of the models the chat panel offers: the `chat.model` list of the
configuration schema, or the document's configuration profile's own chat model
(`chat.model`, else `summarization.model`). Any other value, including an offered
id with a service-tier or context suffix the list does not carry, and a retired
model, is refused with a 400 before the turn starts; the chat processor applies the
same check before it calls Bedrock (`idp_common.chat_models`). An empty `modelId`
uses the profile's model.

When the profile's chat model is `LambdaHook`, the processor ignores `modelId` and
sends the turn to the profile's hook, so a request cannot route a turn around the
hook to a Bedrock model; a value the schema does not offer is still refused with a
400 by the two entry points. `LambdaHook` itself names no Bedrock model, so a
request naming it is accepted only when it is the profile's own chat model, and
refused with a 400 for a profile on a Bedrock model.

### Layer 3: UI Adaptation (UX Convenience)

The UI adapts based on the user's role and scope:
- Navigation sidebar shows only relevant features per role
- **Pages open for the roles that can use them.** A page whose purpose, or whose reads when it opens, the API refuses to a role shows that role *You don't have access to this page* instead, with a link to their home page, rather than a page of refused reads. A user holding several groups opens a page when any of them does. Most pages' roles are the groups that every one of the page's operations admits, set per page in `PAGE_ACCESS` (`src/ui/src/routes/page-roles.ts`) and checked against `scripts/api_rbac_expectations.yaml` by its test. Two rows below are not a single such entry: Test Studio's guard reads `TEST_STUDIO_GROUPS`, the groups the Test Studio run-document rule serves, rather than an operation intersection; and the Custom Models row combines two entries, the Custom Models page (`getTestSets`, `createFinetuningJob`, `deleteFinetuningJob`) and a fine-tuning job's page (`deleteFinetuningJob`, `updateConfiguration`), each of which admits Admin and Author:

  | Page | Opens for | Operations |
  |------|-----------|------------|
  | Upload Documents | Admin, Author | `uploadDocument` |
  | Discovery, and a discovery job's page | Admin, Author | `listDiscoveryJobs`, `uploadDiscoveryDocument` |
  | Custom Models, and a fine-tuning job's page | Admin, Author | `getTestSets`, `createFinetuningJob`, `deleteFinetuningJob`, `updateConfiguration` |
  | Test Studio | Admin, Author, Annotator | the groups that have Test Studio (see [Test Studio run documents](#test-studio-run-documents)) |
  | Agent Chat | Admin, Author, Viewer | `listAvailableAgents`, `sendAgentChatMessage` |
  | Document Analytics | Admin, Author, Viewer | `listAvailableAgents`, `listAgentJobs`, `submitAgentQuery` |
  | Configuration, and a profile's page | Admin, Author, Viewer | `getConfigVersions`, `listConfigProfileRevisions` |
  | Pricing | Admin, Author, Viewer | `getPricing` |
  | Model Limits | Admin, Author, Viewer | `getModelConfigLimits` |
  | Capacity Planning | Admin, Author, Viewer | `calculateCapacity` |
  | User Management | Admin | `listUsers` |
  | Configuration prefix mappings | Admin | `listConfigPrefixMappings` |
  | MCP Configuration | Admin | `listMcpCredentials` |

  The Document List, a document's page and its edit page, and the Knowledge Base query open for every role. An extension's own tabs follow the same rule: the Sample: Health Insurance Review extension shows its Rules Discovery tab, which lists and starts discovery jobs, to Admins and Authors only. So a Reviewer who holds no Admin, Author or Viewer group, whose navigation is Home, reaches these and the review pages, and is shown the notice on every page in the table that does not name Reviewer.
- Action buttons and menu items (delete, reprocess, upload, save, import, and the document page's actions) are hidden for roles that can never perform them; disabled, with the reason, when they don't apply now (for example a past version, a document in a review queue or still processing, or Blueprint mode)
- Profile dropdowns are automatically filtered to show only scoped profiles
- The top navigation badge shows the user's role with color coding (blue=Admin, green=Author, grey=Reviewer/Viewer)
- **Admin-only buttons**: "Save as Default" in Configuration; Import/Restore/Save in Pricing and Model Limits. "Save as Profile" and "Create profile" are shown to Admins and to Authors who may create a profile within their scope, name the patterns a scoped Author may use, check the name as it is typed, and are disabled, with the reason, for an Author scoped to exact names
- **Pricing page**: Shows "View Pricing" (read-only) for non-admin; "Pricing Configuration" (editable) for admin
- **Model Limits page**: Shows "View Model Limits" (read-only) for non-admin; "Model Limits Configuration" (editable) for admin

**This layer is NOT a security boundary** — it's purely for user experience. Authentication is enforced at Layer 1 and authorization at Layer 2.

## MCP Tools

The [MCP server](./mcp-server.md) is a third way into the deployment, beside the web
UI's REST API and the chat streaming endpoint. Its callers are resolved and held to
the same roles and configuration scope as UI users.

- **Who the caller is.** The AgentCore Gateway validates the caller's Cognito access
  token. An interceptor Lambda then resolves it: a token from the
  user-authentication client (`MCPClientId`) is the signed-in user, with the groups
  in their token and the `allowedConfigVersions` the UI would apply to them; a token
  from any client-credentials client is a
  [service credential](./mcp-server.md#service-credentials), with that credential's
  role and configuration profiles read on every call, so a revoked or expired
  credential is refused at once. That includes the stack-created client
  (`MCPConnectorClientId`), listed as "Default (stack-created)": an Author with no
  configuration scope, registered disabled where tenant isolation applies. The credential operations
  (`listMcpCredentials`, `createMcpCredential`, `updateMcpCredential`,
  `rotateMcpCredential`, `revokeMcpCredential`, `setMcpCredentialTenant`) are Admin
  only. A scoped Admin can grant only profiles inside their own scope, and only a
  tenant whose profile pattern is inside it. The interceptor passes the result to
  the MCP handler in a block signed with a key only the two functions can read and bound to
  one gateway request, and the handler refuses any call whose block it cannot
  verify.
- **Which tools a role may call.** Each tool admits the roles of the REST operation
  it corresponds to, so MCP is never the more permissive way to do the same thing.
  The interceptor also removes the tools a caller may not call from the tool list.

| Tool | Admin | Author | Reviewer | Viewer | Corresponds to |
|---|---|---|---|---|---|
| `search` | ✅ | ✅ | ❌ | ✅ | Agent Chat (`sendAgentChatMessage`); refused to any caller with a configuration scope |
| `status` | ✅ | ✅ | ✅ | ✅ | `getDocument`; refuses or omits documents outside scope, and for a Viewer or Reviewer a Test Studio run's documents (a batch omits them, named `document_ids` are refused) |
| `get_results` | ✅ | ✅ | ✅ | ✅ | `getDocument`; refuses or omits documents outside scope, and for a Viewer or Reviewer a Test Studio run's documents |
| `process` | ✅ | ✅ | ❌ | ❌ | `uploadDocument`; refuses a destination profile outside scope |
| `reprocess` | ✅ | ✅ | ❌ | ❌ | `reprocessDocument`; refuses if any named document is outside scope |
| `lookup_documents` | ✅ | ✅ | ❌ | ✅ | `lookupDocumentsByAttribute`; omits documents outside scope and a Test Studio run's documents for every caller, and returns no resume token |
| `review_results` | ✅ | ❌ | ❌ | ❌ | `listDocumentReviewResults` and `getReviewResult`; read only, and refused to any caller with a configuration scope |

Annotator is admitted by none of them: it reaches documents only through test-set
labelling, whose per-object control has no MCP counterpart.

- **Scope.** A caller with a configuration scope cannot process from an S3
  location, because the copy is made with the MCP handler's own role, which reads
  every profile's documents; they send the document as base64 content instead, and
  may name the profile with the `profile` argument.
- **Where it is declared.** The table is `MCP_TOOL_POLICY` in
  `lib/idp_common_pkg/idp_common/mcp_access.py`, mirrored under `mcp_tools:` in
  `scripts/api_rbac_expectations.yaml`; `make api-test-static` (checks M1 to M5)
  fails when the two differ, when a tool is registered without a policy, or when a
  client the gateway admits has no resolution rule.

## User Management

Admins can create users with any of the five roles via the User Management page. Each user is:
1. Created in DynamoDB (source of truth)
2. Synced to Cognito (for authentication)
3. Added to the appropriate Cognito group (for authorization)
4. Optionally assigned `allowedConfigVersions` for configuration-profile scoping

### User Table Fields

| Field | Description |
|-------|-------------|
| `userId` | Unique identifier (UUID) |
| `email` | User's email address (used as Cognito username) |
| `persona` | Role: Admin, Author, Reviewer, Viewer, or Annotator |
| `status` | User status (active) |
| `allowedConfigVersions` | Optional list of Configuration Profile names (or glob patterns) for scoping |
| `allowedTestSets` | Optional list of test set ids an Annotator may read and annotate. A separate scope axis from `allowedConfigVersions`, not a replacement — a user may carry both. |
| `scopeSource` | Set when the scope was granted rather than edited: `idp` (the identity provider's claim) or `api` (`setUserTenant`) |
| `scopeTenant` | The tenant the grant gave, absent when it gave none |
| `source` | `cognito` on a row the sign-in trigger created for an existing Cognito user, so the user-sync stream does not create a second account |
| `createdAt` | Creation timestamp |

`listUsers` also returns `isAnnotator`, which is not stored in the table: whether the
user holds the Annotator role, as their persona or through membership of the Annotator
group read from Cognito for every listed user. It is left out
when the group cannot be read. `persona` is the highest role a user holds, so a Reviewer
who is also in the Annotator group has `persona` Reviewer and `isAnnotator` true, and
User Management shows and edits their `allowedTestSets`, which the test-set scope check
applies to anyone in the Annotator group. Admin and Author are never test-set scoped.

## Architecture

```
┌─────────────────────────────────┐
│  Browser (UI)                   │  Layer 3: Navigation/button hiding + scope filtering (UX only)
│  useUserRole + getMyProfile     │
│  useConfigurationVersions       │  ← Filters profiles by allowedConfigVersions
└────────────┬────────────────────┘
             │ POST /op/{field} (Cognito ID token)
┌────────────▼────────────────────┐
│  API Gateway REST API           │  Layer 1: Cognito User Pools authorizer — authN only (401 if not signed in)
│                                 │           Group directives are DECLARED in schema.graphql, not evaluated by AWS
└────────────┬────────────────────┘
             │
┌────────────▼────────────────────┐
│  HTTP API dispatcher            │  Layer 0: DEFAULT-DENY group check from the generated manifest
│  authz.py + validation.py       │  ← no entry for the field ⇒ 403, before routing
│  api_rbac_manifest.json         │           + input-shape validation from schema.graphql (400 BadRequest)
└────────────┬────────────────────┘
             │
┌────────────▼────────────────────┐
│  Lambda Resolvers / ddb_direct  │  Layer 2: Server-side group checks (403 Unauthorized) + filtering
│  • listDocuments: ConfigVersion │  ← Filters by allowedConfigVersions from UsersTable
│  • getConfigVersions: scope     │  ← Filters profile list
│  • getConfigVersion: scope      │  ← Rejects out-of-scope access
│  • *ConfigProfileRevision*      │  ← Scope checked at the profile
│  • getMyProfile: own record     │  ← Keyed off token claims; listUsers is Admin-only
└────────────┬────────────────────┘
             │
┌────────────▼────────────────────┐
│  DynamoDB                       │
│  TrackingTable (documents)      │
│  ConfigurationTable (profiles)  │
│  UsersTable (scope data)        │
└─────────────────────────────────┘
```

## Adding New Roles

To add a new role:
1. Add a `AWS::Cognito::UserPoolGroup` in `template.yaml`
2. Add the group name to relevant `@aws_cognito_user_pools(cognito_groups: [...])` directives in `schema.graphql` (do **not** use `@aws_auth` — see Layer 1 warning), and update the corresponding server-side group check in the resolver Lambda
3. Add the group to the affected operations in `scripts/api_rbac_expectations.yaml` and regenerate the dispatcher manifest (`python3 scripts/sdlc/generate_api_rbac_manifest.py`) — otherwise Layer 0 denies the new role even where the resolver allows it. The operations declared `ANY_GROUP` need **no** edit: the generator resolves that sentinel against the `AWS::Cognito::UserPoolGroup` resources, so the new group is granted them by step 1 alone
4. Update the `VALID_PERSONAS` dict in `src/lambda/user_management/index.py`
5. **Add the group name to `APP_GROUPS`** in `src/ui/src/hooks/use-user-role.ts`, then add its role detection there. ⚠️ `APP_GROUPS` is not cosmetic: `hasNoRole` is computed from it and gates the **whole application**, so a group the server has just granted the `ANY_GROUP` operations (step 3) but that is missing here would be shown "your account has not been granted access yet" and reach nothing. `src/ui/src/hooks/__tests__/use-user-role.appGroups.test.ts` fails when the list and `template.yaml` disagree, so this cannot be missed silently
6. Add navigation items in `src/ui/src/components/genaiidp-layout/navigation.tsx`
7. Pass the new group as an environment variable to the UserManagement Lambda (and the UserSync function)
8. Add an `ExternalIdP<Role>GroupName` parameter and its ParameterGroup entry, and map it in **both** pre-token trigger copies (inline in `template.yaml` and `src/lambda/external_idp_group_mapping/`)
9. Add the role to the headless transform's strip lists if it only exists with a headed console
10. Add the persona to the User Management picker, the top navigation's role display, the landing path and any `*Only` flag in `use-user-role.ts`
11. Add it to the live RBAC and UX harness role lists, and document it here and in [external-idp.md](./external-idp.md)

## Known Limitations

- **A row that records no Cognito `sub` is still keyed on an email address, which can stop matching it.** Scope is resolved from the immutable `sub` first and the `email` claim second, so a divergence no longer lifts the restriction for any row that records a `sub` — see [Resolving *whose* Scope](#resolving-whose-scope--two-keys-and-the-lookup-fails-closed). A row that does not yet record one falls back to the email join and keeps the original exposure: matching is exact, so a difference in letter case is a miss, while Cognito re-applies the external-IdP attribute mapping on every federated sign-in; on a pool created with `ExternalIdPEmailMutable=true` a user can change their own address, where email verification stops them adopting someone else's but not orphaning their own row. The `sub` is recorded by `createUser` and back-filled by the Cognito sync that runs on every Admin `listUsers`, so in practice a row reaches an administrator with one — but a deployment whose administrator has never opened User Management since upgrading has none. The back-fill matches a Cognito account to its row on the recorded `sub`, the exact address, or the **case-folded** address, so it does **not** reach a row whose address changed beyond case before it ever ran; that row keeps the email-only exposure indefinitely. The scan above lists exactly which rows are in that state. See [External IdP integration](./external-idp.md) for the detail and the mitigations.
- **User deletion removes the table row before the Cognito account**, warning rather than failing if the second step does not complete. The orphaned Cognito account then has no row, which means unrestricted.
- **`allowedTestSets` has no `sub` join.** The Annotator test-set axis (`idp_common/testset_scope.py`) still resolves its row from `EmailIndex` alone, and from a fallback chain of claims rather than the `email` claim by itself. Its polarity is the opposite of `allowedConfigVersions` — `assert_can_access_test_set` requires an *explicit* scope, so an Annotator whose row cannot be found is **denied** rather than granted everything — which makes a diverged address an availability problem (a locked annotation queue) rather than a widening one. `scripts/tests/test_scope_lookup_fail_closed.py` discovers this module and carries it in `PENDING_FIX` with its two rules named, so the suppression is visible and removable; giving that axis the same two-key lookup is the follow-up.
- **Analytics queries limit rows, not the questions that can be asked.** The Analytics agent's queries return only the caller's rows (see [Analytics queries return only the caller's rows](#analytics-queries-return-only-the-callers-rows)), but some tables cannot be limited and are refused instead: a scoped caller cannot read the rule-validation tables or the stack's Lambda cost tables, and a caller without Test Studio cannot read the metering rollups. A document whose tracking row marks it as a Test Studio document only through `TestSetId`, outside a run's prefix, and that the index does not list as a test-run document, is not recognised. A run started in the last 30 seconds can be missing from a function instance's cached run list. The reporting tables record an unstamped document under the profile `default`, so a scope that allows `default` (or `*`) reads those documents' rows, while the document APIs hide unstamped documents from every scoped caller. The agent describes tables from the active profile's schema whatever the caller's scope; rows stay limited to the caller's access.
- **Documents with no `ConfigVersion`** are now hidden from scoped users rather than shown (the filters fail closed). If a scoped user reports documents disappearing after an upgrade, those documents were processed before profile stamping; reprocessing them under a profile in that user's scope restores visibility.
- **Custom Model Fine-tuning** jobs are global — not scoped by `allowedConfigVersions`. A scoped Author can see all fine-tuning jobs and create jobs from any test set. However, when applying a custom model to create a configuration profile (via the "Create Configuration Profile with Custom Model" modal), the profile scope IS enforced — the Author can only target profiles within their scope.
- **A principal with `s3:PutObject` on the Input bucket chooses its own Configuration Profile.** `uploadDocument` and `uploadSampleDocument` now scope-check the **resolved** profile — covering both the `version` argument and the destination prefix once [prefix mappings](configuration-profiles.md) are in use — but that check lives in the API layer, and a write that does not go through the API never reaches it. An S3 replication rule, a partner role, an appliance, or the SDK running with its own credentials picks its own prefix and its own `x-amz-meta-config-version`, and nothing in this product sees the request. Bound this with the IAM policy on whatever writes to that bucket; the admin UI's mapping table is a routing policy, not an ingest boundary.
- **Discovery uploads are bound to their uploader, not to a profile.** Each upload's key sits under the uploader's Cognito `sub`, and the operations that read one back accept only the caller's own (see the Discovery row above); nothing in the Discovery bucket records a profile. An upload stored before this rule, at a key outside every `discovery-uploads/<sub>/` and `multi-doc-discovery/uploads/<sub>/` area, is no longer readable by `autoDetectSections` or a prefix job; upload it again. What `autoDetectSections` returns is a page map — page ranges in page order, never overlapping, each with a label of at most 64 letters, digits, hyphens and underscores — not text from the document. Discovery job rows record their profile and the Cognito `sub` of the user who started them. `listDiscoveryJobs` and `deleteDiscoveryJob` follow the caller's configuration-profile scope, and an Author lists and deletes only the jobs whose recorded `sub` is their own, so an Author does not see the document keys or the classes of another user's job. An Admin lists and deletes every job, whoever started it.
- These limitations are tracked for Phase 3 implementation.
