---
title: "Human-in-the-Loop (HITL) Review"
description: "Human review workflows with built-in review system"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Human-in-the-Loop (HITL) Review

## Table of Contents

- [Overview](#overview)
- [Architecture](#architecture)
- [Who reviews](#who-reviews)
  - [User Personas](#user-personas)
  - [Managing Users](#managing-users)
- [Workflow](#workflow)
  - [Review Status Values](#review-status-values)
- [Configuration](#configuration)
- [Document Editor](#document-editor)
- [Best Practices](#best-practices)
- [Troubleshooting](#troubleshooting)
- [Skip All Reviews for many documents](#skip-all-reviews-for-many-documents)
- [Send to review](#send-to-review)
- [When the Default queue is off](#when-the-default-queue-is-off)

## Overview

Human-in-the-loop (HITL) review sends a processed document to a person before it
finishes, when its extracted values aren't confident enough to be trusted on their
own or when a routing rule you wrote says it needs a look. The person checks and
corrects the values, and the document then finishes with the corrected data.

Review is **queue based**. A document that needs review is held in a **review queue**,
and the people who review work it from **Home › Queues** and **Home › Tasks** in the
Web UI: they claim an item, correct it in the edit page, and finish it with **Process
Changes** (or reject it, or send it back to be processed again). Which queue a
document goes to is decided by the routing rules of its configuration profile; see
[Review Routing](review-routing.md). Admins oversee the queues in **Review Studio › Review Management**. Every
page and setting of the queues is described in [Review queues](review-queues.md); this
page is the overview of the review process.

Review queues, routing rules and an Annotator working a queue, end to end (~6 minutes):

https://github.com/user-attachments/assets/b92530a9-bbd4-409c-a478-6ad830d581bb

**Supported processing modes:** both.
- Blueprint mode: Amazon Bedrock Data Automation processing with HITL review
- Pipeline mode: Textract or LLM-based OCR + Bedrock processing with HITL review

**Key Features:**
- Production review queues, managed by Admins, plus one Test Studio queue per test set
- Reviewers and Annotators work their queues from **Home › Queues** and **Home › Tasks**,
  and get an Inbox message when work is assigned to them
- Every item is held to the caller's configuration-profile scope
- One edit page for every item, with the page images beside the fields, the reason
  the document is in review, the policy rules it failed, each confidence alert, and
  a draft saved as you type
- Routing rules decide which documents are reviewed, in which queue, and with which
  reason for the reviewer
- Corrections are applied by a second run. The system decides where it starts, and
  the dialog that finishes the review lists the steps it will run. The run reuses the
  document's OCR, classification and extraction, except for a section whose pages the
  reviewer changed, which is extracted again

## Architecture

![HITL review flow: a processed document with confidence alerts is held in the Default queue, claimed or assigned and corrected, then finalized; otherwise it completes with its machine output](../images/hitl_review_queue_flow.svg)

_How a document moves through review: processing decides whether it is queued, a Reviewer or Annotator claims and corrects it (or skips it back to the queue), and the run after the review completes it with the corrected data. The figure shows the built-in routing rules, which use the Default queue._

- **Routing.** After policy rule validation, the Review Routing step evaluates the
  routing rules of the document's configuration, when Review Routing is on in it
  (`hitl.enabled`) and the Default queue is enabled. With the built-in routing rules
  a document is held in the **Default** queue when a section's extraction failed,
  when it raised a confidence alert or when it left a required field without a
  value; routing rules of your own can send
  documents to other queues, and give the reviewer a reason (see
  [Review Routing](review-routing.md)). A held document's status becomes
  `HITL_IN_PROGRESS`, shown as **In Review**, and the machine output is kept. What
  holds a document, including BDA blueprint confidence, is described in
  [How a document reaches a queue](review-queues.md#how-a-document-reaches-a-queue).
- **Queues are system-wide**, not part of any Configuration Profile, so one queue holds
  items of several profiles. Each item keeps its own profile, and that profile decides
  who may see and work it.
- **The run after the review** starts when the item is completed. The system decides
  where it starts; the reviewer chooses no step. It reuses the first run's OCR,
  classification and extraction, applies the corrections (the **Apply Review
  Changes** step), runs policy rule validation again on the corrected values,
  evaluates the routing rules again, and then runs summarization, evaluation and the
  post-processing hooks. When the reviewer changed the page grouping, the sections
  that were added or whose pages changed are extracted first, and the corrections
  saved for them are applied to the new values (see
  [What a completed review runs](#3-what-a-completed-review-runs)). Summarization and
  evaluation run only after review, so they always see the corrected data.
- **Review state** is kept in DynamoDB (the stack's `HITLTable`), and each routed
  document has a status object at
  `s3://<OutputBucket>/<documentKey>/review/status.json` that downstream consumers can
  trigger on (see [Review status for downstream consumers](review-queues.md#review-status-for-downstream-consumers)).

## Who reviews

### User Personas

| Persona | What they do in review |
|---|---|
| **Admin** | Manages the queues in **Review Studio › Review Management**: their settings, their **Eligible Annotators**, and their items (**Assign to…**, **Unassign**, **Move…**, **Skip review…**). Can open any item, work an unassigned one, and **Take over** one assigned to someone else. |
| **Reviewer** | Works **every** Production queue, with no Admin assignment: claims items, corrects them, and finishes or skips them. Works Production queues only: Test Studio queues are for Annotators, Admins and Authors. A Reviewer is never assigned work; they claim their own. |
| **Annotator** | Works the queues that list them in **Eligible Annotators**: claims their items, or is assigned them by an Admin, and finishes or skips them. Also works the test sets in their `allowedTestSets`. |
| **Author**, **Viewer** | Don't work review queues. A document in review opens read-only for them, saying it is edited in its queue. |

**Configuration scope applies to every item.** A user's `allowedConfigVersions` limits
which profiles' items they can work. An item whose profile is outside it isn't listed
in any queue or in Tasks, is skipped by **Next item**, and can't be opened, claimed,
saved, skipped or finished. That holds even for an item the user already holds, if
their scope has been narrowed since, and whatever the letter case of the address their
user record stores. A list's page token names nothing outside the scope either. A user
with no restriction works every profile's items. See [rbac.md](rbac.md#page-tokens).

**What reviewers see.** A Reviewer or Annotator whose only work is review (no Admin,
Author or Viewer role) sees **Home** (**Inbox**, **Tasks** and **Queues**) and
**Deployment Info**, and lands on **Home › Tasks** after signing in. A Reviewer or
Annotator who also holds another role keeps that role's navigation, with **Tasks** and
**Queues** added under **Home**.

### Managing Users

User management is available to Admins in **User Management**.

#### Creating a New User

1. Choose **Create User**.
2. Enter the user's email address.
3. Choose the persona: **Admin**, **Author**, **Reviewer**, **Annotator** or **Viewer**.
   For someone who reviews, choose **Reviewer** to have them work every Production
   queue, or **Annotator** to have them work only the queues an Admin lists them on.
4. Optionally restrict the user to some Configuration Profiles
   (`allowedConfigVersions`); review items of other profiles are then out of their reach.
5. Choose **Create**.

The system creates the user record in DynamoDB and the user in Cognito, adds them to
the persona's Cognito group, and sends them a temporary password by email.

An Annotator works a Production queue once an Admin lists them in that queue's
**Eligible Annotators** (Review Management › the queue's **Settings**). A Reviewer
needs nothing more: they work every Production queue as soon as they sign in.

#### Deleting a User

Choose **Delete** in the user's row and confirm. The user is removed from both
DynamoDB and Cognito.

#### User Synchronization

Users created in Cognito directly are synchronized to DynamoDB when the user list is
loaded. The persona comes from the user's Cognito groups, highest first: Admin,
Author, Reviewer, Annotator, Viewer. A user in none of them is shown as Viewer.

## Workflow

### Review Status Values

A document in review has the status **In Review** (`HITL_IN_PROGRESS`). Its queue item
is in one of these states, shown on the queue's page:

| State | Meaning |
|---|---|
| **Pending** | Waiting in its queue, assigned to nobody. Any Reviewer, and any Annotator the queue lists, can claim it. |
| **Assigned** | Claimed by, or assigned to, one person. Only they (or an Admin taking it over) can work it. |
| **In Progress** | Assigned, and the assignee has saved work. |

When the review ends, the document finishes:

| Outcome | Document status |
|---|---|
| **Process Changes** › **Complete review** | `COMPLETED`, with the corrected data, after the run that applies the review. A routing rule can place the document in a queue again |
| **Process Changes** › **Send back** | Processed again from classification (from the beginning in Blueprint mode); the review's corrections and any page regrouping are discarded, and the document can return to a queue |
| **Reject** | `REJECTED`, with the machine output unchanged |
| An Admin's **Skip review…** | `COMPLETED`, with the machine output unchanged; the review status object says `not_reviewed` |

See [How a review ends](review-queues.md#how-a-review-ends).

The document records **Review Owner** (the item's assignee) and **Review Completed By**
(whoever finished it).

### 1. Automatic Triggering

A routing rule holds a document for review. With the built-in routing rules, a
document is held when all of these are true (routing rules of your own can hold a
document for other reasons and in another queue; see
[Review Routing](review-routing.md)):
- Review Routing is on in the document's configuration (`hitl.enabled: true`; it is
  on in the profiles of a new stack)
- The Default queue is enabled (it is on a new stack)
- The document matches one of the built-in routing rules, which are tried in this
  order:
  - **Failed extractions.** A section's extraction failed without failing the
    document (for example, Amazon Bedrock's content filter withheld the model's
    reply), leaving the section with no extracted data. Its review reason reads
    **Extraction failed**, and its details name the section and what failed; see
    [Where a failed section shows up](extraction-and-confidence.md#where-a-failed-section-shows-up)
  - **Confidence alerts.** A field's confidence is under its own threshold
    (`x-aws-idp-confidence-threshold` in the class schema), or under
    `hitl.confidence_threshold` when it has none; or, in Blueprint mode, the matched
    blueprint's confidence is under `hitl.confidence_threshold` or unusable
  - **Missing required fields.** A field the class schema marks `required` has no
    extracted value, while `hitl.route_missing_required_fields` is on (the
    default). Any other field with no extracted value raises no confidence alert,
    so it does not hold a document; see
    [Absent values and missing required fields](extraction-and-confidence.md#absent-values-and-missing-required-fields)

Each alert, each missing required field and each failed section becomes a **review
reason** on the item. A profile whose routing table no longer has the built-in
routing rule for failed extractions holds such a document only when another of its
routing rules matches it. When the Default queue is off, or the stack has no review
queues, a failed section is marked pending review the same way a section with a
confidence alert is (see
[When the Default queue is off](#when-the-default-queue-is-off)). A document that
matches no routing rule isn't queued, and documents processed by a Test Studio run
are never held in a Production queue.

### 2. Review Process

**For Reviewers and Annotators:**

1. **Find work.** Open **Home › Queues** to see the queues you work: every Production
   queue for a Reviewer, the queues that list you for an Annotator. Open a queue to see
   its items. **Home › Tasks** lists everything assigned to you; its badge counts it.
   An Admin's assignment also sends you an Inbox message.
2. **Claim an item.** On a queue's page, choose **Claim** on an item nobody holds, or
   **Next item** to claim the next one waiting. The item is assigned to you and appears
   in your Tasks. You can open any item read-only first; an item someone else holds
   stays view-only.
3. **Review and correct.** Open the item from Tasks. It opens in the
   [edit page](#document-editor). **Review information** says why it is in review: the
   routing rule that placed it with its reason first, then, under **Show details
   (n)**, the policy rules the document failed and its confidence alerts, worst
   first. Earlier reviews of the document, with their results and notes, are in
   **Reports › History**. The editor opens on the fields
   with alerts. Choose an alert to move to its field, or **Next alert** to step
   through them. Correct the values. Your edits are saved as a draft as you type, or
   at once with **Save**; saving doesn't finish the review, so you can come back to
   it. **Edit Page Grouping**, on the Document Editor panel, corrects how the
   document is split into sections (Pipeline mode).
4. **Finish.** Choose **Process Changes**. It saves your latest edits and asks how
   the review ends, and lists the steps the ending you choose will run. **Complete
   review** keeps your corrections: the item leaves your Tasks, the queue counts it as
   completed, and the document ends `COMPLETED` unless a routing rule places it in a
   queue again. **Reroute**, offered when the queue has reroute reasons, completes
   the review with a reroute reason (for example "Reroute to Fraud team"), so a
   routing rule can place the document in another queue. **Send back** discards
   your corrections and has the document processed again from classification (from
   the beginning in Blueprint mode). You choose no step for any of them. When the queue
   lists reasons for the ending, pick one, and add an optional **Review note** on
   every ending: the result, reason and note are recorded as the
   [review result](review-queues.md#review-results), which the next reviewer and
   downstream systems read. **Reject**, in the action bar, ends the document as
   rejected.
5. **Or give it back.** If you can't finish it, choose **Release** and pick a reason
   from the queue's release reasons, with an optional review note. The item goes back
   to its queue, unassigned and unfinished, and its draft is kept for whoever claims
   it next. For about fifteen minutes **Next item** offers an item you released after
   every other item of the same priority, so it moves you on to other work rather than
   handing the item straight back.

#### What changed for Reviewers in v0.6.13

Up to v0.6.12 a Reviewer found documents to review in the Document List, chose
**Start Review** on the document page, corrected it there (including **Edit Mode** on
the pages table to change the page grouping), and finished with **Process Changes**. From v0.6.13, a
document that needs review is held in the Default queue, and the steps above replace
that flow:

- **The work is in Home › Queues and Home › Tasks**, not the Document List. A Reviewer
  whose only role is Reviewer no longer has **Documents** in the navigation.
- **Claim before editing.** An item opens view-only until you claim it. **Edit Page
  Grouping** stays disabled with *Claim this item first to change its page grouping*,
  and the server refuses a page-grouping change from anyone but the item's holder.
- **Process Changes on the queue item finishes the review.** The run after it applies
  your field corrections and extracts again the sections whose page grouping you
  changed; there is no separate **Start Review** step.
- **The document page doesn't edit a document in a queue.** It offers no **Start
  Review**, and its **Edit Page Grouping**, **Re-extract Sections**, **Edit Page Text**
  and **Reset Page Class** are disabled with *This document is in a review queue. Choose Edit to work on
  it there.*, and **Edit** opens the queue item. For an Author or Viewer, who don't
  work queues, the document opens read-only.
- **Start Review is still used when the Default queue is off.** Documents then wait as
  **Review Pending** and are reviewed on the document page as before: choose **Start
  Review** first, because **Process Changes** there is accepted only from the Reviewer
  who holds the open review (see [When the Default queue is off](#when-the-default-queue-is-off)).

Your configuration-profile scope (`allowedConfigVersions`) limits which items you see
and work in both flows.

**For Admins:**

- **Assign work.** In **Review Studio › Review Management**, open a queue, select items
  and choose **Assign to…** to give them to one of the queue's Annotators whose
  configuration-profile scope includes the item's profile. **Unassign**
  returns an item to its queue, keeping its draft. Reviewers aren't assigned work.
- **Work an item.** Open an item from its queue's page. Editing an unassigned item, or
  choosing **Process Changes** on it, assigns it to you. An item assigned to someone
  else is view-only, with **Take over**, which assigns it to you, keeps its draft and
  tells the former assignee.
- **Take an item out of review.** **Skip review…**, with a Skip All Reviews reason,
  ends the document `COMPLETED` with its machine output, applying no draft; an
  assignee is told.
- **Reminders.** An assignment doesn't expire. When a queue's time limit passes on an
  open item, its assignee gets one **still to complete** reminder in the Inbox.

The full Admin guide is in
[Admin guide: Review Management](review-queues.md#admin-guide-review-management).

### 3. What a completed review runs

When an item is finished with **Process Changes** › **Complete review**:
- The system decides where the run after the review starts, from the document as it
  now is. The reviewer does not choose a step, and the dialog lists the steps before
  the review is completed:

  | The document | The run starts at | Then |
  |---|---|---|
  | No section has to be extracted again | **Apply Review Changes**, which writes the corrections onto the extracted values | Policy rule validation, Review Routing, summarization, evaluation |
  | Pipeline mode, and the reviewer added a section or changed a section's pages, or a section has no extracted values | **Extraction**, for those sections only | Assessment of those sections, Apply Review Changes, policy rule validation, Review Routing, summarization, evaluation |

- A section that is extracted again gets its saved corrections set on the new values,
  field by field, with the rows of a list matched by their content. Its new values
  are not confirmed by a reviewer, so its remaining
  confidence alerts count again when the routing rules are evaluated, and the
  document can be placed in a queue again. See
  [Regrouping pages in a review](review-queues.md#regrouping-pages-in-a-review)
- The run writes the document's final outputs to S3
- Policy rule validation (again), summarization, evaluation and the optional post-processing hook
  (`PostProcessingLambdaHookFunctionArn`) run on the corrected data
- The document ends `COMPLETED`, and **Review Completed By** records who finished it
- The review status object becomes `complete`, and the item's history (claims,
  assignments, skips with their reasons, completion) is kept
- The finalize run reports only its own usage: the
  [reporting database](reporting-database.md#metering-table), the
  [`DocumentEstimatedCost`](cost-calculator.md#documentestimatedcost--a-cloudwatch-metric-you-can-alarm-on)
  metric and the run's [version](document-versions.md) count the stages that ran
  after review, not the processing before it. The document's **Estimated Cost** stays
  the total of every run

While a document is in review it is corrected only from its queue item: its other
change actions on the document page (**Edit Page Grouping**, **Re-extract Sections**,
**Edit Page Text**, **Reset Page Class**, **Use As Evaluation Baseline**) are disabled,
**Start Review** isn't offered, and the server refuses them. For an Admin, Reviewer or
Annotator who may work the item, the document page's **Edit** opens its queue item;
page grouping is changed there, by the item's holder, with **Edit Page Grouping**. Reprocessing, aborting or deleting a document in review withdraws its
review.

**Send back** ends a review without keeping it: the review is withdrawn, its
corrections and any page regrouping are discarded, and the document is processed
again from classification, which keeps the page text and splits the document into
sections again. In Blueprint mode, and for a document whose page text is missing, the run
starts at the beginning. The reviewer chooses no step and may add a review note, which is
kept with the `sent_back` review result. When the new run reaches the Review Routing step the
document is routed as one that was never reviewed, so it can return to a queue. See
[How a review ends](review-queues.md#how-a-review-ends).

## Configuration

### Turning Review Routing on and off

Whether documents are held for review is a **configuration setting**, the **Review
Routing** switch (`hitl.enabled`) of each Configuration Profile, not a stack
parameter. **A newly created stack turns it on** in the profiles it creates, so a
document with a failed section, a confidence alert or a missing required field
waits in the Default queue for a reviewer. A stack update does not turn it on: a profile that has it off
stays off until you turn it on. A headless deployment leaves it off. The cases are
listed in
[The Review Routing switch](review-routing.md#the-review-routing-switch). Review
queues also need someone to work them and the Default queue enabled:

1. **Check the Review Routing switch** in each Configuration Profile whose documents
   should be reviewed, either in the Web UI (**Configuration** › **Processing
   Settings** › **Review Routing (Optional)** › **Review Routing**, then **Save**) or
   in the configuration YAML:

   ```yaml
   hitl:
     enabled: true
     confidence_threshold: 0.8
     route_missing_required_fields: true   # a required field with no value is reviewed too
   ```

2. **Give people a review role** in **User Management**: **Reviewer** (works every
   Production queue) or **Annotator** (works the queues that list them). With an
   external identity provider, map a group instead (see [external-idp.md](external-idp.md)).
3. **Check the Default queue.** In **Review Studio › Review Management**, open the
   Default queue's **Settings**, make sure **Enabled** is on, and list any Annotators
   under **Eligible Annotators**. A change applies to documents processed after it.

**To process documents with nobody reviewing them** (a batch job, a load test, a
pipeline that waits for every document to complete), turn Review Routing off in the
profile the documents are processed with. Otherwise a document with a confidence
alert waits in the Default queue instead of completing. Switch it off in the Web UI,
or upload a configuration file that holds only the switch, which changes nothing else
in the profile:

```yaml
hitl:
  enabled: false
```

```bash
idp-cli config-upload --stack-name my-stack \
    --config-file review-routing-off.yaml --config-profile default
```

For a new stack that should come up with it off, set `hitl.enabled: false` in the
configuration passed as `CustomConfigPath` (or `idp-cli deploy --custom-config`).

> The `EnableHITL` CloudFormation parameter was removed in v0.4.11. If you are
> upgrading from before that release and had `EnableHITL=true`, turn Review Routing
> on in the configuration as above; the parameter no longer exists and passing it is
> rejected.

### Confidence Threshold Configuration

Queues have no threshold of their own. With the built-in routing rules the
confidence alerts decide routing: each
field's own threshold in the class schema (`x-aws-idp-confidence-threshold`),
otherwise `hitl.confidence_threshold`, the same thresholds that drive the alerts and
field highlights (see [extraction-and-confidence.md](extraction-and-confidence.md)).

1. Open **Configuration** in the Web UI.
2. On **Processing Settings**, find the **Review Routing (Optional)** section.
3. Set **Confidence threshold** (0.0–1.0, the `hitl.confidence_threshold` key):
   - `0.8` = 80% confidence threshold. With the default confidence model (Amazon
     Nova Lite) a threshold in this range rarely triggers review: on the v0.6.16
     benchmark grid it scored about 6 of 119,951 confidence leaves below 0.9, and
     about 3 of 6,667 on the one configuration that produced wrong values. See [Threshold Optimization](#threshold-optimization)
   - A confidence that is NaN or infinite is not a usable score and is read as 0.0, so
     it triggers review too
4. Choose **Save**.

Without confidence scoring, only BDA's blueprint confidence can queue a document.

## Document Editor

Every review item opens in the **edit page**: a Production item at its document's edit
page, `#/documents/<document>/edit`, and a Test Studio item at
`#/review-queues/test-sets/<id>/items/<document>`. `?section=<id>` opens one section,
`?field=<path>` one field, and `?view=source` the original file. The breadcrumbs read
**Home**, then the item's queue or test set, then the document.

The title is the document's name with the item's status in parentheses, with the full
object key under it. The actions are in one bar at the top:

| Where | Action | What it does |
|---|---|---|
| Bar | **Edit \| View** | **View** shows the original file in the editor's place; unsaved edits are kept |
| Reports | **History** | The document's [History](#review-history): **Timeline**, **Field Edits** (every field a save changed, in every section) and **Review Results** (how each review ended, with its reason and review note) |
| Reports | **Summary** | The document's summary, once its review is complete |
| Reports | **Policy Rule Validation Summary** | The policy rules the document passed and failed, with the reason for each; disabled for a document with no such report |
| Reports | **Processing Report** | How the open section was extracted |
| More Actions | **Use As Evaluation Baseline** | Copies the finished document's results into the evaluation baseline (Admin, Author) |
| Document Editor panel | **Edit Page Grouping** | Opens the page-grouping board, where each section's pages are changed (the item's holder) |
| Button | **Release** | Gives the item back to its queue, with a reason from the queue's release reasons and an optional review note; for about fifteen minutes **Next item** offers it to you after every other item of the same priority |
| Button | **Reject** | Ends the review with the document `REJECTED`: asks for a reason from the queue's reject reasons, with an optional review note, and leaves the extracted values as they were before the review, so your corrections are not applied and evaluation and summarization do not run |
| Button | **Cancel** | Leaves the item without finishing it; asks before discarding unsaved edits, and keeps the saved draft |
| Button | **Save** | Saves the draft now (it is also saved as you type) |
| Button | **Process Changes** | Saves your latest edits and opens **Finish the review**, which asks how the review ends and lists the steps that ending runs |

For a Reviewer or Annotator viewing an item nobody holds, the bar offers **Claim**
instead of the editing buttons, and the fields are read-only. One notice at the top
says why you can't edit, such as *View only. Claim this item to work on it; it is then
assigned to you and shows in Home › Tasks.*, with **Claim** in the notice, or, for an
Admin on an item assigned to someone else, *Assigned to {name}. Take over to edit it
and process its changes.* with **Take over**. **Edit** and **View** keep their labels. A button that doesn't apply is left out; a menu item
that doesn't apply yet stays in its menu, disabled, with the reason on hover. The info
icon opens a panel describing the screen. **Review information**, above the editor, says
why the item is in review. First comes the routing rule that placed the document
(**Routed by rule: …**) with its reason for the reviewer. **Show details (n)** holds
the rest, where n counts the failed policy rules and the alerts: **Failed policy
rules**, the policy rules the document failed with the reason policy rule validation
gave for each, then the item's alerts, worst first. The five lowest-confidence are
shown, **Show n more alerts** lists the rest, and hovering an alert shows the field,
the score and the threshold. For an item no routing rule placed and nobody sent to
review, Show details opens expanded. Each alert is a link that moves to its field, and
**Next alert**, in the Review information header, steps through them in turn. Long
texts are shortened and open in full on request; see the
[Annotator guide](review-queues.md#annotator-guide).

The **Document Editor** panel holds the editor: the page images beside the fields,
with a **Section** dropdown at its top left listing each section with its class, and
**Show Fields** set to **Confidence alerts only** when the item has review reasons.
Changing a section's class isn't available for a Production document in review;
regrouping pages is, with **Edit Page Grouping**, in Pipeline mode. In Blueprint mode Edit
Page Grouping is disabled with the reason.

#### Navigation Controls
- **Mouse Wheel Zoom**: Zoom in/out using the mouse wheel without requiring modifier keys
- **Click-and-Drag Panning**: Pan around zoomed images by clicking and dragging (cursor shows grab/grabbing state)
- **Rotate**: Turn a sideways or upside-down page in 90° steps, either direction. The rotated page is re-fitted to the panel rather than cropped, bounding-box overlays rotate with it, the rotation stays applied as you move between pages, and **Reset View** clears it along with zoom and pan
- **Section Navigation**: Choose a section from the **Section** dropdown at the top left of the Document Editor panel; unsaved edits ask before switching

#### Tabbed Interface

**Visual Editor Tab**
- Split-pane layout with document image (left) and form-based field editing (right)
- Bounding box overlay highlighting field locations on the document
- Color-coded confidence indicators (green=meets threshold, red=below threshold, black=no threshold)
- Inline editing with visual change tracking (✏️ Edited badges)
- Values only: a review edits the values a run extracted. Adding or removing list items
  and adding fields the extraction left out are offered in Test Studio annotation, where
  ground truth is built (see [Adding and removing list items and fields](test-studio.md#adding-and-removing-list-items-and-fields));
  the JSON Editor tab still edits the whole result

**JSON Editor Tab**
- Raw JSON editing for advanced users
- Section filtering with multiselect dropdown to focus on specific sections
- Full JSON validation before saving

#### Editing Features

- Edit extracted field values directly in the visual editor, with a blue left border
  on each modified field
- When evaluation is enabled, edit baseline (expected) values alongside the
  predictions, tracked separately (orange left border); a Reviewer doesn't save
  baseline edits
- **Process Changes** saves the edits and finishes the review; **Cancel** discards unsaved ones after asking

#### Smart Filtering

- **Low Confidence Filter**: Show only fields with confidence scores below threshold
- **Evaluation Mismatches Filter**: Show only fields that don't match baseline (when evaluation enabled)
- **Collapsible Tree Navigation**: Expand/Collapse All buttons for nested data structures
- **Individual Node Toggle**: Click ▶/▼ to expand or collapse specific objects/arrays

#### Evaluation Comparison Mode

When evaluation data is available, turn on **Show Evaluation**:
- Side-by-side display of prediction and baseline values for each field
- Match indicators showing ✓ Match or ⚠ Mismatch status
- Evaluation scores and LLM-generated comparison reasons
- Aggregate scores for nested groups and arrays

## Best Practices

### Review Management

- **Claim before editing**: claim an item (or use **Next item**) so nobody else works it
  at the same time
- **Release rather than abandon**: if you can't finish an item, **Release** it with a reason so
  it goes back to the queue for someone else
- **Keep the Default queue staffed**: list Annotators on it, or give reviewers the
  Reviewer role, so queued documents don't wait
- **Consistent standards**: agree correction guidelines across reviewers, and use the
  queue's release reasons to record why work was handed back
- **Quality checks**: spot-check finished items through **Reports › History**

### Threshold Optimization

- **Choose the confidence model and the threshold together**: the default confidence
  model (Amazon Nova Lite) is well calibrated but does not rank wrong values below
  right ones, so with the defaults review rarely triggers — on the v0.6.16 benchmark
  grid it scored about 6 of 119,951 confidence leaves below 0.9, and about 3 of 6,667 on
  the one configuration whose extraction got about 0.4% of values wrong. Claude Sonnet 5
  as the confidence model scored about 631 leaves below 0.9 over the same grid, and about
  132 of 6,669 on that configuration, for $147.51 against $77.08 for the whole grid
  ([config-guidance §5.4](./benchmarking/config-guidance.md#54-confidence-model),
  [confidence calibration study](./benchmarking/studies/confidence-calibration.md)).
  No measurement here supports a particular threshold: check how many known-wrong
  values fall below a candidate threshold on a labelled sample of your own documents
- **Use per-field thresholds**: set `x-aws-idp-confidence-threshold` on the fields that
  matter most, rather than lowering the profile-wide threshold
- **Iterative refinement**: use review corrections to improve extraction prompts

### User Management

- **Least privilege**: give review-only users the Reviewer or Annotator role, and
  restrict them to the Configuration Profiles they review
- **Reviewer or Annotator**: choose Reviewer for people who should take any Production
  work; choose Annotator when an Admin decides who works which queue, and for people
  who label test sets
- **Regular audits**: periodically review the user list and remove inactive users

## Troubleshooting

### Common Issues

**Documents not reaching a queue:**
- Verify Review Routing is on in the document's Configuration Profile
  (**Processing Settings** › **Review Routing (Optional)**). The profile's **Routing
  Rules** tab shows a warning while it is off
- Verify the Default queue is enabled in **Review Studio › Review Management**
- Check the confidence thresholds, and that extraction confidence scores are being calculated
- Documents processed by a Test Studio run are reviewed in their test set's queue, not a Production queue

**A reviewer can't see a queue or an item:**
- An Annotator sees only the queues that list them in **Eligible Annotators**
- An item whose profile is outside the user's `allowedConfigVersions` is never shown to them
- Verify the user's persona and scope in **User Management**, then have them sign out and in again

**Cannot claim an item:**
- Someone else may hold it: an item someone holds stays view-only
- The item may have finished or been removed from its queue; refresh the queue's page

**Cannot finish an item:**
- Only the item's assignee, or an Admin, can finish it
- An item whose profile has gone out of the user's scope is refused, even one they hold

### Monitoring

- **Review Studio › Review Management** shows each queue's items, pending, assigned and
  Annotators, and each queue's page its progress and who holds what
- The review status object (`review/status.json`) lets downstream systems react when a
  review finishes
- **CloudWatch Metrics**: track review completion rates

### Review History

Every document has a **History**: a durable record, kept on the server, of each
upload, each processing run, every review cycle with its results and review notes,
and every saved field edit. It covers every document, reviewed or not, and every
review cycle and run, so a reroute, a send-back, a routing hold, a Reprocess, Process
Changes and a new upload of the same file all leave the earlier entries in place. An
entry is kept for the document's data retention.

Open it from **Reports › History**, on the Document Details page or on the edit page.
It has three tabs, each read a page at a time with **Load more**:

| Tab | What it lists |
|---|---|
| **Timeline** | Every entry, newest first: **Time**, **Event**, **By**, **Details** (the queue, the routing rule and its reason, the review result and note, the section, the fields changed, a run's status) and **Run or cycle** |
| **Field Edits** | Every field a save changed, in every section: **When**, **By**, **Section**, **Field**, **From**, **To**. A row removed from or added to a list is one entry for the row, with the whole row as its **From** or **To**; the rows after it are not listed as changed. A save that changed a part of the section result other than its extracted values, such as `document_class`, `metadata` or `explainability_info`, is listed with that key as the **Field** and no **From** or **To** |
| **Review Results** | How each review ended, latest first: **When**, **Review result**, **By**, **Queue**, **Review reason** and **Review note** |

Any user whose role and configuration scope let them open the document can read its
History, review notes included. The SDK's
[`document.get_history()`](idp-sdk.md#documentget_history) and the CLI's
[`document-history`](idp-cli.md#document-history) read the same entries with the
operator's AWS credentials, which a Cognito user's configuration scope does not limit.

The Timeline names each event as it happened, for example **Uploaded**, **Uploaded
again**, **Processing run finished**, **Routed to a queue**, **Claimed**, **Edits
saved**, **Completed**, **Rejected**, **Released**, **Sent back for reprocessing**,
**Routed to a queue again after review**, **Reprocessed**, **Changes processed**,
**Page grouping edited** and **Fields edited**. The document still records **Review
Owner** and **Review Completed By**.

History a document recorded before durable history existed is listed after the
durable entries and marked **From the earlier review records**. Before a Reprocess,
Process Changes or a new upload removes the records it was kept in (a section
result's field edits, the document's earlier review entries), it is copied into the
History, so it is kept.

For a document reviewed outside the queues, the History lists each section a
Reviewer completed (**Section review completed**, with the section) and each **Skip
All Reviews** (**Review skipped (Skip All Reviews)**), with who did it, when, the
reason and note, the bulk job it ran in, and whether the document was resubmitted for
downstream processing.

**A document reviewed many times keeps a bounded review record.** Each of those
entries is also appended to the document's tracking record, which DynamoDB limits to
400 KB, so a document with many sections reviewed many times could fill it, and the
next review failed to save. The record's review entries are now stored compressed
once they pass about 32 KB. When even the compressed entries pass about 24 KB, which
takes roughly 420 to 600 reviews depending on how varied the entries are, the oldest
are removed from the record and replaced by one marker that counts them. Entries the
History recorded an entry of its own for are removed first, so they stay listed. If
any removed entry had none, for example because it predates the History, the History
lists **Older review records removed to fit the size limit** where they were. A review
that the record had no room for is saved after the record is shortened, rather than
lost.

**Reprocessing a document whose review has finished is recorded.** It is allowed:
an Admin or Author may reprocess a document after its review was completed,
skipped or rejected, from the web UI, the SDK, the CLI or the MCP server. When the
run replaces the review's result (it starts before policy rule validation, or the
review was not completed), the History lists **Finished review superseded by
reprocessing**, with who asked for it (for the SDK and CLI, the AWS principal they
ran as), when, the step the run starts at, and who had finished the review. This
applies to queue reviews and to reviews outside the queues alike, and the History
keeps every earlier entry whichever step the run starts at. A reprocess that
starts at policy rule validation or later leaves a completed review standing: the
History lists the **Reprocessed** entry and no superseded review.

**Saving edits to a document whose review has finished is recorded too.** Only an
Admin may do it: on such a document **Process Changes** is refused to every other
role. The Admin's saved edits change the result the review finished with, so the
History lists the same **Finished review superseded by reprocessing** entry, with
the Admin who saved the edits, when, the step the run starts at and who had finished
the review, whichever step that is.

## Skip All Reviews for many documents

**Skip All Reviews** finishes a review without anyone checking it. Besides the one
document on its page, it can close many pending production reviews at once, for
example after a confidence threshold was tuned, for a load or UAT batch whose reviews
are noise, or for a configuration profile being retired. Admins and Reviewers can use
it; a Reviewer only for documents in their configuration scope.

Two ways to choose the documents:

- **Selected documents.** In the Document List, select rows and choose **Review ›
  Skip All Reviews (N selected)**; on a production queue's page, select items and
  choose **More actions › Skip All Reviews (N)**.
- **By configuration profile.** Choose **Skip All Reviews by profile…** (Document List
  Review menu, or a queue's **More actions** menu), then a profile and a submitted-date range in UTC of
  at most 365 days. A Reviewer can choose only a profile in their scope.

What is skipped, for every role:

- A production review-queue item that is waiting or claimed finishes with its machine
  results (no edits applied), recorded as **Skipped (Skip All Reviews)** in its review
  history. A Reviewer can skip waiting items and their own claims, never another
  reviewer's claim; an Admin can skip any, and the claimant is told.
- A review outside a review queue that is pending is marked **Review Skipped**, as on
  the document page. A Reviewer cannot skip one another reviewer has started.
- Nothing else: finished reviews, documents with no review, documents still processing
  and Test Studio documents are left alone and listed with the reason.

A reason is required (the same list as on the document page) with an optional note;
both are recorded with each skip in the document's review history, with the job it
ran in. **Resubmit for downstream processing** (ticked by default, also on the
document page) re-runs Summarization and Evaluation on the unedited results and fires
the post-processing hook for a review outside a queue; untick it to only mark the
review skipped. A queue item always finishes through its own finishing run.

Before anything changes, the dialog counts what would happen to each document. A
request of up to `hitl.bulk_skip_sync_limit` documents (50 by default, see
[Configuration](configuration.md)) runs at once and shows its results. A larger one
runs as a background job, one at a time per stack and paced so it does not hold up
new documents; a job handles up to 10,000 documents. Every run is listed under **Home ›
Jobs** with its status, counts and per-document results, which can be filtered and
exported to Excel; the Inbox tells you when a background job finishes. A Reviewer sees
their own jobs, an Admin every job. Results are kept for 30 days, or for the stack's
data retention if that is shorter.

The Jobs table works like the Inbox: find a job by its ID, type, status, requester,
profile or reason, page through the list, and use the settings (gear) to choose the
page size and columns. **Job ID**, **Type**, **Status**, **Requested by**, **Created**,
**Finished**, **Processed / Total**, **Skipped** and **Action** are shown at first;
**Mode** and **Profile** can be added. A browser that has already saved its own column
choice keeps it. Each row's actions menu (**⋮**) offers:

- **Cancel**, for a queued or running job. After you confirm, the job finishes the page
  of up to 25 documents it is working on, then stops and shows **Cancelled**. Documents
  it skipped stay skipped and the rest keep their pending reviews; the requester gets
  an Inbox message.
- **Delete**, for a finished job (Succeeded, Failed or Cancelled). After you confirm,
  the job and its results leave Home › Jobs. Skipped documents stay skipped. Cancel an
  active job first.

A Reviewer can cancel and delete their own jobs; an Admin can cancel and delete any job.

A job re-checks the requester's scope before each step. A Reviewer's job that was
queued or running when the stack was upgraded to a release that records the
requester's address for that re-check stops as **Failed** with `resubmit_required`;
submit it again. Admins' jobs are not affected.

A job also checks, before each page of documents, that its requester still has the
role it runs with. When an Admin removes the requester from the Reviewer and Admin
groups, disables or deletes their account, or takes Admin away from an Admin who
submitted the job, the job stops at its next page as **Failed** with `role_revoked`,
and the requester is told in their Inbox. The documents skipped before then stay
skipped. If the role cannot be read three times in a row, the job stops with
`role_check_failed` rather than carry on unchecked.

Per-document results: **Skipped**, **Not permitted** (outside your scope, or no such
document), **Not pending**, **Already finished**, **Held by another reviewer**, **Test
Studio excluded**, **Not finished processing**, **Resubmit failed** (the review was
skipped; its downstream run could not be queued), **Failed** and **Not attempted** (an
immediate run reached its time limit first). A skipped queue item whose finishing run
could not be started at once shows **Finishing run will be retried** and is retried
automatically; the retry is recorded in its review history.

By-profile selection uses each document's recorded profile; very old documents that
carry only the earlier `ConfigurationVersion` attribute are not found this way and can
be skipped by selecting them.

## Send to review

**Send to review** puts a finished production document into the Default review queue
by hand, for a spot check or a second look after a customer query. It always uses the
Default queue; the routing rules are not evaluated for it. Choose **More
Actions › Send to review** on the document's page, or select documents in the Document
List and choose **Review › Send to review (N selected)**. Admins and Reviewers can send
documents in their configuration scope.

A reason is required (**Spot check**, **Suspected extraction error**, **Customer or
downstream query**, **Other (see note)**) with an optional note. Reviewers see it on the
item as **Sent to review**. From then on the item is worked like any other: completing
it starts the run after the review, which begins at **Apply Review Changes** (or at
**Extraction** for sections that have to be extracted again), as described in
[What a completed review runs](#3-what-a-completed-review-runs).

A document can be sent when it has finished processing, is not already in a review, and
is not a Test Studio document. The Default queue must be enabled; the profile's
Review Routing switch (`hitl.enabled`) does not matter. With the Default queue off,
Send to review is shown disabled with the reason.

## When the Default queue is off

The Default queue is enabled on a new stack. If an Admin turns it off while Review
Routing stays on in a profile, the routing rules are not evaluated and no document is
held in any queue. The **Routing Rules** tab of each profile then shows Admins a
warning, *The Default review queue is off, so routing rules are not evaluated and
documents use the document-page review flow.*, with a link to **Review Management**,
where the queue is turned on again. Review Management shows Admins the warning *The
Default review queue is off, so routing rules are not evaluated.*, with **Open
Default queue settings**. Documents that raise confidence alerts, or have a section
whose extraction failed, wait
as **Review Pending** and are reviewed on their document page instead, with **Start
Review** and **Process Changes** (or **More Actions › Skip All Reviews**; many at once
with [bulk Skip All Reviews](#skip-all-reviews-for-many-documents)). That page is
reached only by an Admin, or a Reviewer who also holds Author or Viewer; a Reviewer or
Annotator whose only work is review has no navigation to it. Keep the Default queue
enabled whenever review-only users do the reviewing. Turning it off stops new documents
from being queued; items already in review stay there and can be finished.

**Process Changes** and **Skip All Reviews** on the document page resubmit the
document. That run, like every run, reports only its own usage: the stages it skips,
such as OCR, are not reported again, and the document's **Estimated Cost** adds the new run's usage to the earlier
total. Documents reprocessed before this behaviour was introduced keep the figures they
were saved with.
