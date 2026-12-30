---
title: "GenAIIDP Web User Interface"
description: "Web interface features and usage"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# GenAIIDP Web User Interface

The solution includes a responsive web-based user interface built with React that provides comprehensive document management and monitoring capabilities.

![Document List filtered to a folder of processed sample documents](../images/WebUI.png)

_The Document List, filtered to a folder of processed sample documents, with status, configuration profile, duration and confidence-alert columns._

## Features

- Document tracking and monitoring capabilities
- Real-time status updates of document processing
- Secure authentication using Amazon Cognito
- Searchable document history
- Detailed document processing metrics and status information
- Inspection of processing outputs for section classification and information extraction, with every action on a document in one bar (see [Document Details](#document-details))
- Accuracy evaluation reports when baseline data is provided
- View and edit pattern configuration, including document classes, prompt engineering, and model settings
- Manage multiple configuration profiles — create, compare, activate, and delete profiles, and view/compare/restore each profile's revision history (see [configuration-profiles.md](configuration-profiles.md))
- Retain, view, compare, and delete **document versions** — every processing run of a document is kept and viewable read-only (see [document-versions.md](document-versions.md))
- **Confidence threshold configuration** for HITL (Human-in-the-Loop) triggering through the **Review Routing (Optional)** section of the configuration's **Processing Settings**
- Document upload from your local computer, or from the **bundled sample documents** shipped with the deployment (no local download needed)
- Knowledge base querying for document collections
- "Chat with document" from the detailed view of the document
- **Document Process Flow visualization** for detailed workflow execution monitoring and troubleshooting
- **Document Analytics** for querying and visualizing processed document data
- **Inbox** — a bell and an Inbox page for messages addressed to you or your groups, with read state, bulk actions and per-type muting (see [Inbox](#inbox))
- **Home** and **Review Studio** — every user gets Home with their Inbox, and Annotators and Reviewers also get their Tasks and Queues there; Admins and Reviewers also get **Jobs** (bulk Skip All Reviews runs); Admins manage the Default review queue and assign its items in Review Studio › Review Management; every document edit opens one edit page (see [Review Studio](#review-studio))
- **Feedback & issue reporting** — report bugs or request features on GitHub directly from the UI, with your deployment details pre-filled
- **Interface language** — use the everyday screens in English, French (Canada) or Korean, chosen from the language menu in the top navigation (see [Interface language](#interface-language))

## Welcome page and guided tour

A new user lands on a **Welcome** page. It offers **Take the tour** and **Enter IDP Console**, and, where Quick Start is enabled (the default), **Quick Start** for an Admin (see [Quick Start](quick-start.md#web-ui)). **Don't show this again** hides it in that browser. An Annotator, or a Reviewer with no other role, lands on Home › Tasks instead, and is not offered the tour.

**Take the tour** opens the Document List and walks through the main pages of the side navigation, one step each, with a line on what each page is for. It has a step only for the pages your role's side navigation shows, so it is shorter for an Author or a Viewer than for an Admin, and it ends on the last step it has for your role. Where Quick Start is enabled, an Admin's tour ends on the **Quick Start** button, and **Finish** opens Quick Start.

## Document List

The default page lists processed documents, over a scope chosen with the **Load** menu:

- **Latest** (the default) — the most recent documents regardless of age. It is the default because a time window shows an empty table whenever the stack has been quiet for longer than the window, which reads as a broken deployment rather than as "nothing recent"; Latest is empty only when there are genuinely no documents. It is also the cheapest option, since a time window loads *every* document in its range while Latest stops after the newest 200. Capped at 200 documents: when more exist beyond those loaded, the header counter reads `(200+)` instead of `(200)`.
- **A time window** — 2 hours through 30 days, or **Custom range…** for explicit start and end dates. Pick one of these when you want activity in a specific period rather than the most recent work.

Your choice is remembered, so changing it once sticks for later visits.

**The date picker will not accept a custom range longer than 365 days.** That bound
is in the picker only. The list itself is served by a single indexed query over the
chosen window, so its cost tracks the *number of documents it returns* rather than
the length of the window — a quiet year costs no more to page through than a quiet
week.

### Production vs Test Studio documents

Test Studio submits its documents through the same pipeline as ordinary uploads — deliberately, so confidence and cost figures match what real runs produce. Because it makes them indistinguishable once processed, they are recorded on a separate index partition and the Document List shows one partition at a time, selected with the **Production / Test Studio** control beside the search box:

- **Production** (the default on every visit) — documents submitted by upload, the API, the CLI, or an extension.
- **Test Studio** — documents submitted by a [Test Studio](test-studio.md) run. Adds a **Test Run** column linking to that run's results, and holds the **Abort**, **Reprocess** and **Delete** actions: a run's results (and the confidence calibration derived from them) are scored against these exact documents, so a run's lifecycle is managed from **Test Executions**, not here.

The two views are mutually exclusive by design — there is no combined view. On a stack that uses Test Studio regularly the test documents outnumber real uploads by an order of magnitude, so merging them would bury the uploads. The selection is not remembered between visits, so the list always opens on Production.

The control is shown to the roles that have Test Studio: Admin, Author and Annotator. A Viewer or Reviewer who holds none of them sees the Production view only, and the API does not list Test Studio run documents to them or let them open one, its evaluation report or its ground truth (see [Test Studio run documents](rbac.md#test-studio-run-documents)).

### Review actions on selected documents

Admins and Reviewers get a **Review** menu in the Document List's toolbar (Production
view; in the Test Studio view it is shown disabled). It holds:

- **Start Review** — claim the selected pending reviews (one opens the document).
- **Release Review** (Admin) — release the selected claimed reviews.
- **Skip All Reviews (N selected)** and **Skip All Reviews by profile…** — finish many
  pending production reviews at once, with a reason, after a count of what will happen
  (see [Skip All Reviews for many documents](human-review.md#skip-all-reviews-for-many-documents)).
- **Send to review (N selected)** — put finished documents into the Default review
  queue, with a reason (see [Send to review](human-review.md#send-to-review)).

N counts the selected rows each action applies to; the server decides each document
and reports a result per document, which can be exported. Larger runs continue as a
background job under **Home › Jobs**, where every bulk run is listed with its status,
counts and results, and where a queued or running job can be cancelled and a finished
one deleted (see [Skip All Reviews for many documents](human-review.md#skip-all-reviews-for-many-documents)).

### Adding documents to a test set

Admins can send processed documents straight to a [Test Studio](test-studio.md) test set from the Production view. Select the documents and choose **Add to test set**. The button is enabled once at least one selected document has finished processing.

It opens the same dialog as Test Studio's **Add documents → From processed documents**, with your selection already chosen and a **Test set** field in place of a fixed set. Pick an existing set; a set that is not ready (still being created or updated, or failed) is listed but cannot be picked, and a new set is created in Test Studio first. Selected documents that have not finished processing are left out, and the dialog says how many. Everything else works as it does in Test Studio: a document with no ground truth is added unlabeled and named before you confirm, the dialog warns when that would make a labeled set read as unlabeled, and a document already in the set is skipped. A notice above the table confirms the add once it is queued. See [Adding documents to existing test sets](test-studio.md#adding-documents-to-existing-test-sets).

The action is not shown in the Test Studio view, whose documents are copies made by test runs, or to users who are not Admins. Authors can still add processed documents from Test Studio.

### Deleting documents

Select one or more rows and use **Delete**. The confirmation modal applies to the whole
selection, and deleting a document removes its input object, every version of its output
objects, its tracking record and its version history. It is not reversible.

**A delete that does not finish is reported as an error naming the documents it could not
remove and why.** That matters because the cleanup spans S3 and DynamoDB, which cannot be
made one transaction, so a step can fail on its own — and the two failures seen in
practice are deployment-level rather than per-document: a permission the execution role
is missing, or a request the service refuses. Both affect every document in the selection
identically, so the banner names the cause rather than only a count.

**What is left behind depends on which step failed, and the error reports what each step
did remove.** Only one of the three cases leaves the document in the list, so it is worth
reading which one you have:

- **The list-index cleanup failed.** The document's **tracking record is deliberately
  kept**: that record's queued timestamp is the only route to its row in the list index,
  so discarding it would leave that row orphaned with nothing able to find it again. The
  document stays in the list, and retrying the delete from the UI once the underlying
  cause is fixed completes the job.
- **The output-object purge failed.** That does not hold the tracking record back, so the
  document *is* removed from the list and some or all of its output objects remain in the
  bucket. The UI has no row left to select, so finishing the job means `idp-cli` against
  the key, or deleting the prefix directly. Those objects are noncurrent versions, so the
  bucket's lifecycle rule expires them eventually; the cost of leaving them is storage
  until it does.
- **The input-object delete failed.** The document is likewise removed from the list, and
  **the originally uploaded file, or some of its versions, is still in the input bucket**.
  This is the case worth acting on if the reason for deleting was that the document should
  not be held — the remedy is the same `idp-cli` delete, or removing every version of that
  one object.

A successful delete removes the uploaded file **with every version of it**: the input
bucket is versioned, and the delete purges each version and delete marker of the
document's exact key rather than leaving the upload behind as a noncurrent version. A
deleted document cannot be recovered from the input bucket.

A selection where some documents were removed and others were not reports the failure for
the whole call and names each document it could not finish; the ones that were removed are
gone.

> **Note:** documents processed before v0.6.5 carry no provenance metadata. The `ItemType` backfill run at upgrade retypes them where it can prove they came from a test run; any it cannot prove remain in the Production view. See the 0.6.5 upgrade note in [CHANGELOG.md](../CHANGELOG.md).

## Upload Documents

The **Upload Documents** panel accepts documents from two sources, selected with the **Document source** toggle:

- **From my computer** — pick one or more files with the file picker (or drag-and-drop). Files are uploaded directly to the InputBucket via a presigned POST and processed automatically.
- **Sample documents** — choose from the sample documents bundled with the deployment (e.g. a multi-page bank statement, a lending package, a batch of W-2 forms). Selecting a sample copies it server-side into the InputBucket — no local download required. This is the easiest way to try the accelerator or evaluate a configuration preset end-to-end.

In both modes you can set an optional **folder prefix** and pick the **Configuration Profile** and **Configuration revision** used to process the document(s).

After an upload, the results list each file with its object key, which links to the document's page. The files that were uploaded leave the selection (and an uploaded sample is no longer selected), so clicking **Upload** again does not upload them a second time; a file that failed stays selected, to be tried again.

Uploading is open to the **Admin** and **Author** groups, so the **Upload Documents** link is in their side navigation only. A Viewer, Reviewer or Annotator has no such link and cannot open the page; ask an Admin or Author to upload a document for you, or an Admin to give you the Author group. See the **Upload documents** row of the [Permission Matrix](rbac.md#permission-matrix).

![Upload Documents panel with a folder prefix, configuration profile and revision selected, and three files queued](../images/webui-upload.png)

### Accepted file types

**From my computer** accepts these file types:

| Format | Extensions |
|---|---|
| PDF | `.pdf` |
| PNG | `.png` |
| JPEG | `.jpg`, `.jpeg` |
| TIFF | `.tiff`, `.tif` |
| Excel | `.xlsx`, `.xls` |
| CSV | `.csv` |
| Word | `.docx` |
| Plain text | `.txt` |

Legacy Word (`.doc`) is not accepted: re-save such a file as `.docx` first. PDF and image files are read by OCR; Word, Excel, CSV and plain-text files already hold their text, which is read directly (see [Page images](idp-fundamentals/digitization.md#step-1-page-images)). The **Upload Documents** page's help panel lists the same types.

### One-click config for samples

Many bundled samples are tuned for a specific configuration profile: either a preset in the [Configuration Library](configuration-profiles.md) (for example, the bank-statement sample pairs with the `bank-statement-sample` config) or a stack-managed profile every stack deploys (the lending package sample pairs with `lending-package-pipeline`). When you select such a sample:

- If the associated profile **exists**, because the stack deployed it or you imported it earlier, it is preselected automatically.
- If it is a library preset **not yet imported**, a pre-checked **"Also import and use its configuration"** checkbox appears. Leaving it checked imports the preset from the library as a new (non-active) configuration profile and processes the sample with it. Uncheck it to process the sample under the currently selected profile instead.
- If it is a stack-managed profile your access does not include, it has no library copy to import, so the upload asks you to clear the checkbox and choose a profile you can use.
- Samples with no associated configuration are simply uploaded under the selected profile.

The bundled sample documents and their config associations are published to the deployment's ConfigurationBucket at deploy time (under `samples/`, described by `config_library/samples-manifest.json`).

## Document Details

Opening a document from the Document List shows its Document Details page
(`#/documents/<document>`). The page title is the document's name with its status in
parentheses, over the full object key, and every action on the page is in one bar
beside it, left to right:

- **Details | Source** — Source shows the original file in place of the page's panels;
  Details brings them back, as you left them.
- **Reports** — read-only views, each in a dialog of the same width as the edit page's
  Reports dialogs (Evaluation Report opens wider): **History** (the document's
  [History](human-review.md#review-history): its **Timeline** of uploads, runs,
  reviews and edits, the **Field Edits** of every section and its **Review
  Results**, with their review notes), **Summary**, **Evaluation Report**
  (see [Evaluation report](#evaluation-report)), **Policy Rule Validation Summary**,
  **Estimated Cost** (the document's metering, priced, with the cost per page in the
  dialog's title; for the roles that may read the pricing, Admin, Author and Viewer) and
  **Processing Flow** (see
  [Document Process Flow Visualization](#document-process-flow-visualization)).
- **More Actions** — the changes, then the downloads, then Reprocess, Abort and Delete,
  each group set apart by a separator:
  - **Edit Page Grouping** — move pages between sections and change a section's class
    (see [Re-grouping a processed document's pages](#re-grouping-a-processed-documents-pages)).
  - **Re-extract Sections** — extract chosen sections again (see
    [Re-extract Sections](#re-extract-sections)).
  - **Edit Page Text** and **Reset Page Class** (see [Edit Pages](#edit-pages)).
  - **Use As Evaluation Baseline** — copy the document's results into the evaluation
    baseline. The **Evaluation** field shows the copy while it runs and when it is done
    or has failed, and a failed copy is reported.
  - **Skip All Reviews** — finish a pending review without checking it, with a reason;
    **Resubmit for downstream processing** (ticked by default) re-runs Summarization
    and Evaluation (see [Human review](human-review.md)).
  - **Send to review** — put the finished document into the Default review queue, with
    a reason (see [Send to review](human-review.md#send-to-review)).
  - **Download All (ZIP)**, **Download Predictions (ZIP)** and **Download Baselines
    (ZIP)** — the document's outputs as a ZIP (see
    [Download Document Data](#download-document-data)).
  - **Reprocess** (see [Reprocessing a document](#reprocessing-a-document)), **Abort**
    and **Delete**, Delete last.
- **Refresh** — read the document again.
- **Troubleshoot** — an AI analysis of what went wrong with the document. Reopened on
  the same document it shows the last result; **Run again** starts a new analysis.
- **Start Review** — claim a pending review, where a document has one nobody holds yet.
- **Edit** — the primary action: the document's edit page (see [Review Studio](#review-studio)), or its
  queue item while it is in a review queue and you work queues.

A document that a routing rule placed in a review queue shows two more fields among
its details, beside **Review Owner** and **Review Completed By**: **Review queue**,
the queue's name with the routing rule under it (**Routed by rule: …**, or **Routed
by the default outcome**), and **Routing reason**, the reason that routing rule gave
the reviewer, with this document's values in it. A long reason shows its beginning,
with **Show more**. Once a review has ended, the details also show **Review
result**, **Review reason** and, for a reroute, **Review target**: the latest
[review result](review-queues.md#review-results), without its note.

An action your role can never perform is not shown. One your role may perform but that
doesn't apply now is shown disabled, and hovering it says why: you are viewing a past
version, the document is in a review queue or still processing, its configuration is
still loading, it ran in Blueprint mode, or there is no report to show. Who may do what:

| Action | Roles |
|---|---|
| Reports (except Estimated Cost), the downloads, Refresh, Details \| Source | every role |
| Estimated Cost | Admin, Author, Viewer (it reads the stack's pricing) |
| Edit Page Grouping, Re-extract Sections, Reset Page Class, Skip All Reviews, Send to review, Start Review | Admin, Reviewer |
| Edit Page Text | Admin (it saves the page text and reprocesses the document, and only Admins may do both) |
| Use As Evaluation Baseline, Reprocess, Abort, Delete | Admin, Author (Use As Evaluation Baseline is not offered on a Test Studio run document, whose ground truth is its test set's) |
| Troubleshoot | Admin, Author, Viewer |
| Edit | Admin, Author, Reviewer; and Admins and Annotators on a document in a review queue |

A Reviewer, or any caller who isn't an Admin, may run Re-extract Sections, Reset Page
Class and Edit Page Grouping's **Save and Re-extract** only while holding the document's
open review: they are disabled on a finished review, on one not yet started (choose
**Start Review** first), and on one someone else holds.

The server enforces the same rules; see [RBAC](rbac.md).

Below the bar, **Document Details** lists the document's fields in four aligned columns,
fewer on a narrow screen. Then come **Document Sections** (Section ID, Class/Type, Page
IDs, Low Confidence Fields, Status) and **Document Pages** (Page ID, Class/Type, Class
Confidence, Thumbnail). Both tables share one format: the data columns share the
table's width evenly, and the **Actions** column is fixed at the right. The **⚙** icon
on each table chooses which data columns are shown, and the choice is remembered in the
browser. Each row has a **⋮** menu for that row:
a section's **Edit Data** (**View Data** for a role that can't edit), **Download Data**
and **Download Baseline**; a page's **View Page Text** and, for Admins, **Edit Page
Text**. **Version History** and **Chat with Document** follow.

A document that no longer exists shows "Document not found"; one that can't be read shows
the reason with **Retry**.

## Evaluation report

On a document that was evaluated against a baseline, **Reports › Evaluation Report** on
the document page opens a summary that leads with the figures the report exists to
answer:

- **Extraction accuracy** — weighted by field importance when the configuration
  assigns weights, otherwise the plain proportion of fields that matched (the
  label says which, because they are not the same number).
- **Classification accuracy** — page level, with the page count beneath it. Shown
  separately because classification and extraction fail independently: a
  document can be classified perfectly and extracted badly, or the reverse.
- **Split accuracy** — for a packet evaluated against section-level ground truth:
  how many expected sections were reproduced with the same pages and class, with
  the stricter in-order figure beside it.
- **F1 score**, with precision and recall beneath it.

A figure with no value is **omitted rather than shown as 0%** — a zero would be
indistinguishable from "scored nothing correctly", which is the one actively
wrong reading available. A document that could not be scored at all (no section
had an extractable schema) says so instead of showing zeros.

The report then follows the same order as the markdown it replaces, each part
collapsed unless it has something to show:

- **Sections not evaluated** — each excluded section with its class, the reason
  it was skipped, and its pages.
- **Section split analysis** — for a packet: one row per expected section
  (matched or not, page order kept or not, expected and predicted class and
  pages, which predicted section it paired with), then every predicted section
  that matched nothing, the graded packet score, and any split errors. Expanded
  automatically when a section or its ordering was wrong.
- **All metrics** — every figure the run recorded, split and extraction, with the
  rating the report applies to it.
- One expandable section per document section, its own score in the header so
  the section that pulled the document down is visible without opening each one.
  Inside: a **Section metrics** table; the per-field table with expected and
  extracted values, confidence against its threshold, score, weight, and the
  comparison method with the evaluator's reason in a tooltip; and for an
  aggregate field (a nested object or a matched list) an expandable row that
  opens into the field-by-field comparisons beneath it — which is where a
  Hungarian-matched list shows which item was paired with which. A section that
  could not be evaluated says why, with the same how-to-fix steps the markdown
  gives for that failure type.
- **Comparison methods used** — the comparators this document's evaluation
  applied. Worth checking when a score is surprising: "Acme Inc" not matching
  "Acme, Inc." is usually a comparison-method question rather than an extraction
  one.
- **How scores are computed** — the field-level methods, array matching, field
  weighting and, for packets, the split metrics, condensed from the markdown.

A list or object value is shown as what it is — "3 items", "5 fields" — and
opens into its structure on demand, rather than being flattened into one
truncated string. **Mismatches only** hides everything that matched, for working
through problems on a wide document. A wrong class is called out at the top,
because it makes the field tables below it meaningless rather than merely wrong.

The markdown report is still generated and is one click away via **Markdown
report**, which is also where **download** and **print** live. Documents
evaluated by an older build, whose JSON results cannot be read, fall back to the
markdown automatically.

## Comparing a document against its baseline

On a document that has an evaluation baseline, **Edit Data** (or **View Data**) in a
section row's ⋮ menu opens the edit screen, which shows the **document class** comparison straight away — predicted, expected, and a verdict
— and **Show evaluation** adds the field-by-field comparison, highlighting
mismatched fields with their scores and reasons. The class is
model output like any other, and getting it wrong invalidates everything beneath
it — extraction runs against that class's schema, so the fields can be filled in
competently and still be wrong. A banner above the fields reports one of:

- **Classification matches ground truth** — the class agrees.
- **Wrong class** — expected and predicted are both named, with a note that the
  fields below were extracted under the predicted class's schema.
- **No matching section** — the ground truth expects a section covering these
  pages that no predicted section matched. A splitting difference, not a
  labelling one.
- **Page order** — right class and pages, different order. Extraction is
  unaffected.

The banner is omitted when the evaluation carries no split detail, and also when
a multi-section document's section cannot be matched to a ground-truth section
unambiguously — showing a *guessed* expected class would be worse than showing
none, since a reviewer might "correct" a document that was already right.

For the run-level view of the same information across every document in a test
set, see
[Finding classification errors](./test-studio.md#finding-classification-errors).

## Re-grouping a processed document's pages

**More Actions › Edit Page Grouping** on the document page, or **Edit Page Grouping** on
the edit page's **Document Editor** panel (**Edit** on the document page), opens a board with every section
side by side and each page as a thumbnail. Drag pages between sections, or use a page's
**Move to section** menu — the keyboard and screen-reader route to the same operation.
Shift-click selects a run of pages so they move together, which is usually what a wrong
split needs. A section's class can be changed from its column, except that a user who is
only a Reviewer can't change it once the document's review has finished, while the
document is processing, or before they hold its review.

Pages within a section can also be **reordered**: drop a page onto another to place it
immediately before that one, or use **Order within this section → Move earlier / Move
later**. **View full page** in the same menu opens the page at full size, for when the
thumbnail is too small to decide. Dropping onto the column's empty space instead places the page in document order,
so an ordinary move does not create a custom order by accident. It is the same board as
the annotate view, so the gesture is identical — see
[Page order within a section](./test-studio.md#page-order-within-a-section), which also
covers why order matters for scoring.

One caveat specific to this surface: extraction sorts a section's pages before reading
them, so reordering here does not change what the pipeline extracts. It is stored and it
matters if the document is used as the prediction side of an evaluation.

The board has two saves:

| | Save page grouping | Save and Re-extract (document page only) |
|---|---|---|
| Page assignments and classes | saved | saved |
| Extracted values | **kept**, including any a reviewer corrected | **replaced** for the sections whose class or pages changed |
| Reprocessing | none | the changed sections are extracted again; OCR and classification are not repeated |
| A pending review | unchanged | marked as completed |
| Policy rule validation results | unchanged | cleared |
| Roles | Admin, Reviewer | Admin, Reviewer |

**Save page grouping** writes the page grouping and the section classes and nothing else.
The extracted values were extracted from a different set of pages, so they may no longer
match. **Save and Re-extract** first lists the sections it will extract again and asks
you to confirm, then saves the grouping and re-extracts those sections; their classes are
recorded as confirmed. If the grouping is saved but the re-extract fails, a dialog says
so, with **Re-extract again**. It is unavailable when only the page order changed (there
is nothing to re-extract), while a changed section has no class, and in Blueprint mode, where
the pipeline's extraction does not run. The edit page's own **Process Changes** starts
at policy rule validation when every section has its values, so it keeps the values too
(see [What Process Changes runs](#what-process-changes-runs)).

**Refused while the document is processing, in a review queue, or under a review in
progress.** A grouping save writes the document directly, so it would race a run in
progress; on the document page Edit Page Grouping is disabled with the reason, and if the
server refuses a save anyway, the arrangement you made stays on the board with the
message.

In Blueprint mode Edit Page Grouping is disabled with the reason; see [Blueprint-mode documents](#blueprint-mode-documents-offer-data-only-editing).

Every page must end up in exactly one section, and a section with no pages blocks the
save rather than vanishing — deleting a section discards its extracted values, so it
stays a deliberate act. The same board and the same rules are used for test-set ground
truth; see
[test-studio.md](test-studio.md#correcting-a-wrong-packet-split), where the values
being preserved matters most because they are the annotations being built.

## Re-extract Sections

**More Actions › Re-extract Sections** on the document page extracts chosen sections
again, each with its current class and pages, without regrouping anything — for values
that look wrong while the grouping is right. Choose the sections in the dialog; a section
with no class, and one its configuration skips, can't be chosen. Before you commit, the
dialog says what re-extracting does: the sections' extracted values, including any
corrected by hand, are replaced, and their classes are recorded as confirmed; a pending
review is marked as completed and policy rule validation results are cleared; the other
sections keep their values, and OCR and classification are not repeated.

![Document Details page for a six-page lending package, showing the Document Sections panel with each section's class, pages, low-confidence field count and status](../images/webui-document-sections.png)

Admins and Reviewers can re-extract. It is disabled with the reason for a past version,
for a document in a review queue or still processing, and in Blueprint mode: there, Bedrock
Data Automation produced the values, and the workflow skips it for any document that
still has sections, so a re-extracted section would come back with no values. To correct
a value in any mode, use **Edit Data** in the section row's ⋮ menu: it opens the edit
screen on the section and writes the value without reprocessing anything.

## Reprocessing a document

**More Actions › Reprocess** on a document's page, and **Reprocess** on documents
selected in the Document List, open the **Reprocess** dialog.

- **Start at** chooses the step the run begins with: **OCR (beginning)**,
  **Classification**, **Extraction**, **Assessment**, **Policy Rule Validation**,
  **Summarization** or **Evaluation** in Pipeline mode; the beginning, Policy Rule
  Validation, Summarization or Evaluation in Blueprint mode. The run does that step and every
  later step again, and keeps what the earlier steps produced. A step that is not
  available is greyed out with the reason: the document does not have the output of the
  earlier steps, it is being processed, or the configuration you chose allows the
  beginning only.
- For a document that failed, **Resume from the failed step** starts the run at the
  first step whose output is missing.
- With several documents selected, a step is offered when every one of them can start
  at it; otherwise it says for how many it is not available.
- You can choose another configuration profile or revision. One with a preprocessing
  hook or another processing mode starts at the beginning (see
  [Reprocessing from a later step](configuration-profiles.md#reprocessing-from-a-later-step)).
- After you confirm, the dialog closes when every document was queued. When some were
  not, it stays open with a result for each document: **Queued**, or **Not queued** with
  the reason.

Reprocessing a document that waits in a review queue withdraws its review. See
[Document Versions](document-versions.md#reprocessing) for what each start step clears.

## Blueprint-mode documents offer data-only editing

A document is in **Blueprint mode** when its configuration profile routes it to its blueprint service (Bedrock Data
Automation or Amazon Textract Insights): the profile sets `use_aws_blueprints` and a project of that service is linked to it. A profile that
sets `use_aws_blueprints` with no linked project processes in pipeline mode. The Web UI reads the
profile's `use_aws_blueprints` alone, so for such a profile it offers data-only editing although the
server would accept the change. The Web UI reads the profile as it is now. The server
reads `use_aws_blueprints` from the configuration revision the document is pinned to, which is the
revision the requeued run is routed by, and reads the profile as it is now only for a
document with no pinned revision. So after a profile's `use_aws_blueprints` changes, the Web UI can
offer or withhold an edit that the server decides the other way for a document pinned to
an earlier revision. For a Blueprint-mode document the Web UI disables, with the reason, the
edits that change its structure or text:

- **Edit Page Grouping**, on the document page's **More Actions** and on the edit page.
- **Re-extract Sections**, **Edit Page Text** and **Reset Page Class**, and **Save and
  Re-extract** on the Edit Page Grouping board.

Field values stay editable everywhere: **Edit Data** on a section row, and the edit
page's **Save** and **Process Changes**.

The server applies the same rule. `processChanges` refuses any section or page change to
a document whose profile routes it to BDA, for every role including Admin, with an error
beginning `BDA_MODE:`, and nothing about the document is changed. A request with no
section or page changes — field values already saved, and a run from policy rule
validation on — is accepted. The same holds in a review queue: the page grouping of a
Blueprint-mode document cannot be changed from its queue item. The mode is the one the requeued run will take, so a
document whose profile sets `use_aws_blueprints` with no BDA project linked takes section and page
changes. If the profile or the document's pinned revision cannot be read, a section or
page change is refused rather than assumed to be safe.

The reason is how a Blueprint-mode document is reprocessed. Bedrock Data Automation decided the
section boundaries and the extracted values in the first place, and a structural or text
edit clears the values of the sections it touches before the document is requeued. The
workflow then skips Bedrock Data Automation for any document that still has at least one
section, whatever state that section's extraction data is in, and nothing else in the
BDA branch extracts values. So an edited section would come back with its values gone and
nothing to replace them.

⚠️ **The Web UI can only tell that a document is in Blueprint mode when it can read the
document's configuration profile.** Users in none of the **Admin**, **Author** and
**Viewer** groups — a **Reviewer**, for example, or a **Reviewer** who is also an
**Annotator** — receive only a profile's class list, so for them these actions stay
enabled, and the server then refuses the reprocess with the `BDA_MODE:` error, which the
page shows; nothing is lost. A reviewer correcting a Blueprint-mode document should use **Edit
Data** on the section row, which writes the value without touching the structure. The
page-grouping save keeps the extracted values and does not reprocess, and the server does
not refuse it.


## Edit Pages

Each row of **Document Pages** has a ⋮ menu with **View Page Text**, and the document
page's **More Actions** has **Edit Page Text** and **Reset Page Class**.

![Document Pages panel listing each page with its class, classification confidence and thumbnail](../images/webui-document-pages.png)

### View Page Text

**View Page Text** opens the page's text read-only. The page image is shown on the left
(when available), with a right-pane toggle. **OCR Lines** (the default) lists the OCR
text lines with per-line confidence; click a line to draw its bounding box on the image;
zoom with the mouse wheel, pan by dragging, and move between pages with **Previous Page**
and **Next Page**. (Bounding boxes require an OCR backend that provides geometry, e.g.
Textract or the Mistral hook — the Cohere Parse hook boxes tables and figures only;
otherwise the lines are shown without overlays.) **Markdown** shows the page's extracted
markdown, with a Rendered ↔ Raw toggle.

The text is stored as `{"text": "..."}`; the editor shows and edits the plain text.

### Edit Page Text

**Edit Page Text** (More Actions, or a page row's ⋮ menu) opens the same viewer for
editing, at the first page with text or at the row's page. Switch the right pane to
**Markdown** and choose **Raw (editable)** to edit the text, then **Save and Reprocess**:
it saves the page's text, then extracts again the sections that hold the page, replacing
their values, including any corrected by hand. A pending review is marked as completed
and policy rule validation results are cleared. Moving to another page with unsaved edits is
disabled until you save or discard them.

If the text is saved but the reprocess fails, the dialog says so and offers **Retry
reprocess** (reprocess again, without saving the text again) and **Restore original
text** (put back the text as you opened it; nothing is reprocessed). Closing it then
leaves a notice on the page with **Retry reprocess**, so the text is never left changed
without saying so.

Only Admins can edit page text: it saves the text and reprocesses the document, and
Admin is the only role allowed both.

### Reset Page Class

**Reset Page Class** clears the class of the pages you choose and reprocesses the
document. ⚠️ **It classifies the whole document again**, not only those pages: every page
is classified again, so pages can move to other sections and sections can be added or
removed, and every section is rebuilt and extracted again, so values corrected by hand
in any section are replaced. A pending review is marked as completed and policy rule
validation results are cleared. The dialog says so before anything is sent. Admins and Reviewers can
reset; a user who is only a Reviewer can't once the review has finished, or before they
hold it.

### When they are unavailable

Edit Page Text and Reset Page Class are disabled with the reason for a past version, for
a document in a review queue or still processing, and in Blueprint mode: Bedrock Data
Automation produced the values, and the workflow skips it for any document that still
has sections, so the affected sections would come back empty. **View Page Text** is
always available and changes nothing.

## Configuration Profiles and the profile page

**Configuration › View/Edit Configuration** opens the **Configuration Profiles** page
(`#/documents/config`). Its table, **Configuration Profiles (n)**, lists the profiles
you can see; here you compare, activate (only here), import, create and delete
profiles and open a profile's revision history. Opening a profile goes to its page,
**Configuration: <profile>** (`#/documents/config/<profile>`), with the breadcrumbs
**Configuration Profiles › Configuration: <profile>**. The profile page holds its
tabs (**Workflow**, which the page opens on, **Processing Settings**, **Document
Schema** and, where they apply, **Policy Schema** and **Routing Rules**), **Save changes**, the **Actions** menu and an **Active** badge when the
profile is the active one. Unsaved changes are guarded: leaving the page, by a link or
the browser's **Back**, asks first. A profile that is not there shows **Configuration
profile not found**, with a link to Configuration Profiles. Creating, importing or
saving edits as a new profile opens the new profile's page. A link in the earlier
form, `?version=<profile>` with `tab=` and `highlight=`, opens the profile's page on
the same tab. The open tab is part of the page's URL (`?tab=`), so a link can open a
tab, and browser **Back** and **Forward** move between tabs and keep unsaved edits. See
[Managing Profiles via Web UI](configuration-profiles.md#managing-profiles-via-web-ui).

The profile page, **Pricing** and **View / Edit Model Limits** switch views with one
**View** drop-down: **Form View**, **JSON View** and **YAML View** (Form View first)
on the profile page and Pricing, and **Table View**, **JSON View** and **YAML View**
(Table View first) on Model Limits.

## Document Schema Builder

The **Document Schema** tab on a profile's Configuration page provides a visual **Schema Builder** for defining the document types (classes) and fields (attributes) that extraction produces — a JSON Schema Draft 2020-12 editor that requires no hand-editing of JSON. (The same builder powers the **Policy Schema** tab for rule validation.)

![Schema Builder with the Payslip document type selected: the class list, its attributes, and the class inspector](../images/webui-schema-builder.png)

### Layout

A three-pane master-detail: the **class list** (left, split into **Document Types** and reusable **Shared Classes**), the **attribute list** for the selected class (middle), and a **property inspector** for the selected class or attribute (right). Document types become top-level schemas; shared classes are referenced from attributes via `$ref` (single object) or `items.$ref` (array/list of that class).

### Key Capabilities

- **Add Class**: create a **Custom Class**, or import a **Standard Class** from 35+ pre-built document types derived from AWS BDA blueprints (fully editable after import).
- **Add Attribute**: add fields to the selected class. The dialog includes an **Add another** button that saves the current field and immediately starts a new one, so multiple attributes can be added without reopening the dialog. A newly-created class with no fields shows an **Add first attribute** button.
- **Show Preview**: opens preview tabs for the schema:
  - **Diagram** — a graphical entity-relationship view. Each class is a node listing its attributes; relationships are drawn as labelled edges (**solid** arrow = a single referenced object, **dashed** arrow = an array/list of that class). Document types are colored and laid out on the left, referenced shared classes to the right by reference depth. Click a node to open that class in the editor.
  - **JSON Schema** — the exported JSON Schema (one per document type, each carrying only the `$defs` it references).
  - **Statistics** — attribute counts and type distribution for the selected class.
- **Export**: download the schema as JSON — **Export all** (every document type) or **Export "&lt;class&gt;"** (the currently-selected document type plus only the shared classes it references).
- **Reorder / edit / remove**: drag attributes to reorder; click any class or attribute to edit its properties, constraints, few-shot examples, and per-class overrides in the inspector.
- **Read-only profiles**: on `default` and the stack-managed profiles, which cannot be saved, and for a role that cannot change configuration, the builder is read-only. Its fields can be read and focused but not changed, and **Add Class**, **Add Attribute**, **Wipe All**, the class edit and delete buttons, the attribute drag handles and remove buttons, and the add and remove buttons of few-shot examples and page types are not shown. Selecting, expanding, **Show Preview** and **Export** still work. Make an editable copy with **Save as Profile** to change the schema.
- **References that resolve to nothing**: the inspector warns about an attribute whose `$ref` nothing in the configuration defines, or that is not a `#/$defs/` reference, because neither the editor nor extraction can tell what such an attribute holds. A `#/$defs/` reference that names neither a definition of the class nor a class of the configuration also blocks saving the whole configuration, whichever class is being edited, with a message naming the class, the reference and its location, until it points at a class that exists or is removed.

For the schema format itself and how to author it by hand, see the [JSON Schema Migration Guide](json-schema-migration.md).

### Policy rules that may hold document values

On the **Policy Schema** tab, a policy rule that looks specific to one document
(an amount, a date, an account, card, invoice or reference number, or a person's
name, rather than a limit the policy states) is flagged: a warning badge on the
rule, and in its inspector a notice listing the text that triggered it, with
**Mark as reviewed**. A summary notice at the top of the tab counts the flagged
rules, and an error notice says when the check could not run. The check is the
same one Policy Discovery runs (see
[Policy Discovery](policy-discovery.md#document-specific-rules)); it runs when the
profile loads and after each save, and changes nothing. **Mark as reviewed** keeps
the rule as it is and silences its flag; the mark is saved with the profile, and
the flag returns when the rule's name or description changes. Policy Discovery
jobs show their warnings (a sample upload, rules that may hold document values)
in a warning notice on the job.

## Routing Rules Tab

The **Routing Rules** tab on a profile's Configuration page, after **Policy Schema**, holds
the profile's routing tables, in the order they run. The Review Routing step's table
decides whether a processed document is reviewed and in which review queue. A table at
a hook point can run a document again from a step, or override settings of the steps
still to run in this run. A table's header holds its label,
**Runs after**, its **Order** and an on and off switch, and **Add routing table** adds
one (see [Editing the table](./review-routing.md#editing-the-table)). A table lists its
routing rules in the order they are tried, with each one's id, label, conditions,
outcome and **Enabled** switch, then the **Default outcome**, and **Maximum placements
in a row** at the Review Routing step. A routing rule's label opens it.

- Admins **Add routing rule**, and edit, duplicate, move, disable and delete routing
  rules from each one's **Actions** menu (**Edit**, **Duplicate**, **Move up**, **Move
  down**, **Delete**, which asks first) or by dragging. **More actions** holds
  **Import DMN**, **Export DMN 1.5**, **Export DMN 1.3** and **Restore built-in
  routing rules**. **Test on a document** runs the Review Routing step's table as
  shown on a processed document and changes nothing.
- The routing rule dialog has the groups **Routing rule** (id, label, enabled),
  **Conditions** and **Outcome and reason**. Each condition is in a box of its own,
  titled with its number, with its menu at the top right. A condition's value is entered with
  guided controls (yes or no, a list of values, a comparison and a number), or as a
  test expression with **Edit as expression**. With **Send to a review queue**
  chosen, **Reason for the reviewer (optional)** takes the text the reviewer is
  told, and **Insert value** adds a placeholder that is filled with the document's
  value.
- Other roles see the table read-only and can open a routing rule to read it: only
  Admins can change routing rules. On `default` and the stack-managed profiles, which
  cannot be saved, an Admin sees it read-only too; change it on a copy made with
  **Save as Profile**.
- The inputs include **Review result** (`accepted` or `rerouted`) and **Review
  reason** (a key from the queue's reason lists, typed as text), which have a value
  on the run after a completed review: a routing rule on them sends a rerouted
  document to another queue (see [Inputs](review-routing.md#inputs)).
- The tab warns when **Review Routing** is off for the profile (with **Open
  Processing Settings**, where the switch is), when the Default review queue is off
  (Admins), when a routing rule reads a policy rule result while policy rule
  validation is off, and about routing rules that can never match or that name a
  queue that does not exist.

Whether routing rules are evaluated at all is the **Review Routing** switch, in
**Processing Settings → Review Routing (Optional)**. That section comes after
**Policy Rule Validation (Optional)**, in the order the pipeline runs the two steps.
A newly created stack turns Review Routing (`hitl.enabled`) on in the profiles it
creates; a stack update leaves each profile's switch as it is (see
[The Review Routing switch](review-routing.md#the-review-routing-switch)).

Routing rules, inputs, tests, the reason and its placeholders, the warnings and the
DMN format are described in [Review Routing](review-routing.md).

## Workflow Tab

The **Workflow** tab is the first tab on a profile's Configuration page, and the one
the page opens on. It draws what happens to a document under the profile. It reads the
settings on the page, unsaved changes included, and changes nothing.

- The steps appear in the order the pipeline runs them, with their main setting, such
  as the OCR backend or a model. Extraction and assessment sit in a box, since they run
  once per section. In Blueprint mode the blueprint service takes the place of OCR,
  classification and extraction.
- Pipeline hooks appear where they run, in blue. The preprocessing hook comes first, a
  step's post-step hooks come right after the step, and the postprocessing hook comes
  last.
- **Review Routing** is a decision. Under it are the hold conditions, the routing rules
  in the order they are tried, and the default outcome. A routing rule has an arrow to
  its review queue, and a queue appears once. When no table of the profile runs at the
  Review Routing step, the step runs the built-in routing rules, and they are drawn
  there.
- A routing table at a hook point is a decision among that step's hooks. A routing rule
  that runs the document again has an arrow back to the step it starts at. A routing
  rule that overrides settings names them, and has a dotted arrow to the later steps it
  changes. The legend explains the dotted arrow when the drawing has one. An override
  that changes nothing in this profile has no arrow, and a note under the drawing names
  it. When summarization is off and an override turns it on, the step is drawn, with a
  note in it that a routing rule turns it on.
- The review of a held document follows. **Complete** applies the corrections and runs
  policy rules and routing again. **Send back** processes the document again from
  classification. **Reject** ends it.
- A routing rule that runs a document again has an arrow back to the step it starts
  from, labelled with the profile and the settings it changes. A label too long for its
  place is cut short: point at it to read it whole.
- Steps, hooks and routing rules that are off are left out. **Show disabled** brings
  them back in their place, dashed. The browser keeps the choice.
- Selecting a step or a hook opens its section in **Processing Settings**. Selecting a
  routing rule opens it on the **Routing Rules** tab. Browser **Back** returns to the
  Workflow tab, and the routing rule closes. If you changed it, it waits for you, with
  your change, on the **Routing Rules** tab. Selecting another routing rule then asks
  before it discards your change.
- A hook or routing table that the drawing leaves out is listed under it, with the
  reason.
- A screen reader reads each step and routing rule, then the arrows between them as a
  list of connections, with their labels.

## Prompt Preview

The **Preview prompts** button on a profile's Configuration page (beside **Refresh**) opens the prompt preview, which lets you see exactly what prompts are sent to the LLM for each processing step, with configuration-derived placeholders filled in using your actual class definitions and schemas.

![Prompt Preview for the classification step, with configuration-derived values highlighted in the task prompt](../images/webui-prompt-preview.png)

### Key Capabilities

- **Step Selection**: Preview prompts for each classification call, Extraction, Confidence Assessment, or Summarization. The classification steps follow `classification.strategy`: under `combined` there is one, *Classification: split and classify together*; under `split_then_classify` there are two, *Classification: splitting (split then classify)* and *Classification: section classification (split then classify)*
- **Class Selection**: For Extraction and Confidence Assessment, select a specific document class to see how its JSON Schema appears in the prompt
- **Per-class Prompts**: When the selected class sets its own [`x-aws-idp-extraction-task-prompt`](extraction-and-confidence.md#per-class-extraction-prompt-overrides), the Extraction step shows that prompt, as the backend sends it: in place of the configured one, including the integrated-confidence templates, and with no bounding-box block appended. Under integrated confidence it also says when that prompt can leave the class's confidence to the standalone Assessment step (a second inference) or the class without model bounding boxes, and the Confidence Assessment step says when its prompt can still run for that class. A class's `x-aws-idp-extraction-system-prompt` is shown in Simple mode, the only mode that sends it; in Advanced mode the preview says the class sets one that is not used
- **Per-class Model**: When the selected class sets its own [`x-aws-idp-extraction-model`](extraction-and-confidence.md#per-class-extraction-model-override), the Extraction step shows that model, marked as the class's own, because the backend uses it in place of `extraction.model`. Whether the **Tool Schema** tab appears follows that model too, since some models reject a forced tool. The Confidence Assessment step always shows `extraction.confidence.model`, which no class key replaces for that call
- **Filled Placeholders**: Config-derived values (`{CLASS_NAMES_AND_DESCRIPTIONS}`, `{ATTRIBUTE_NAMES_AND_DESCRIPTIONS}`, `{DOCUMENT_CLASS}`) are replaced with actual values from your configuration
- **Runtime Markers**: Document-specific placeholders (`{DOCUMENT_TEXT}`, `{DOCUMENT_IMAGE}`, etc.) are shown as highlighted yellow markers indicating where document content will be inserted at processing time
- **Token Estimates**: Approximate token counts for the system prompt, task prompt and — when **Schema Enforcement: Forced Tool** is on — the tool schema, so the total includes the forced tool your configuration sends. In Advanced extraction mode the agent is sent its own built-in system prompt rather than `extraction.system_prompt`; the preview does not display that prompt or the schema of the agent's extraction tool, so it leaves both out of the total and says so. When [structured outputs](schema-enforcement.md) applies (Extraction mode Simple, `extraction.structured_output.enabled` on and a model that supports it), the request carries the class schema as an output format instead of a tool; the preview leaves that schema out of the total and says so in the note beside it, so the estimate is low by the schema's size; the section's `metadata.structured_output` records whether structured outputs was selected, and why it was skipped if it was
- **Tool Schema**: With Extraction mode Simple and [Schema Enforcement: Forced Tool](extraction-and-confidence.md#forced-tool-use-extractionforced_tool--experimental-off-by-default) on, a **Tool Schema** tab shows the `toolSpec` (tool name, description, input schema) the model is forced to call. Where structured outputs applies it replaces the forced tool, so no tool is sent and the tab is not shown; the preview does not display the output-format schema that is sent instead
- **Agentic System Prompt**: With Extraction mode Advanced, the System Prompt tab is labelled as built-in and says the agent's own system prompt is not displayed and `extraction.system_prompt` is not sent; the Raw System Template tab still shows what you typed, marked as not sent. The tab shows the `Expected Schema:` block that [`restate_schema_in_system_prompt`](extraction-and-confidence.md#dropping-the-duplicated-schema-restate_schema_in_system_prompt) appends to the built-in prompt, as a labelled approximation of the generated schema, and the token total counts that block
- **Copy to Clipboard**: Copy rendered or raw prompt templates for use in external tools
- **Substitution Details**: See the exact formatted class list or cleaned JSON Schema that gets inserted into the prompt

### How to Use

1. Open the profile's page from **Configuration › View/Edit Configuration**
2. Choose **Preview prompts** in the editor's header, beside **Refresh**. It previews the values in the editor, saved or not, and opens over the **Processing Settings**, **Document Schema** and **Policy Schema** tabs
3. Select a **Processing Step** from the dropdown: the classification step or steps your configured strategy makes (see above), Extraction, Confidence Assessment, or Summarization
4. For Extraction or Confidence Assessment, select a **Document Class** to preview its schema in the prompt
5. View the rendered prompts in the Task Prompt and System Prompt sub-tabs
6. Use the Raw Task Template and Raw System Template sub-tabs to see the unprocessed templates with placeholder syntax

### Use Cases

- **Schema Optimization**: See how your document class attributes appear in the extraction prompt — optimize descriptions and structure for better LLM comprehension
- **Prompt Debugging**: Verify that custom prompt edits render correctly with actual placeholder values
- **Cost Awareness**: Estimate prompt token usage before processing documents
- **Training**: Help new users understand what the LLM actually sees during each processing step

## Document Analytics

The Document Analytics feature allows users to query their processed documents using natural language and receive results in various formats including charts, tables, and text responses.

### Key Capabilities

- **Natural Language Queries**: Ask questions about your processed documents in plain English
- **Multiple Response Types**: Results can be displayed as:
  - Interactive charts and graphs (using Chart.js)
  - Structured data tables with pagination and sorting
  - Text-based responses and summaries
- **Real-time Processing**: Query processing status updates with visual indicators
- **Query History**: Track and review previous analytics queries

### Technical Implementation Notes

Analytics job status is delivered by **polling**, not server push:

- **Mechanism**: the analytics panel polls `getAgentJobStatus` through the REST API every 5 seconds while a job is in flight, and stops once the job reaches a terminal state. Polling pauses while the browser tab is hidden (`src/ui/src/hooks/use-polling.ts`), so a backgrounded tab costs nothing.
- **Latency**: a completed query surfaces within one poll interval rather than instantly. This is the deliberate trade made when AWS AppSync's subscriptions were removed — see [AppSync → REST API Migration](./migration-appsync-to-rest.md) §2 for why polling is acceptable for a document-processing console and where true streaming was kept instead.
- **Result fetch**: the status poll returns job state; the panel issues a separate query for the result payload once the job completes.

### How to Use

1. Navigate to the "Document Analytics" section in the web UI
2. Enter your question in natural language (e.g., "How many documents were processed last week?")
3. Click "Submit Query" to start processing
4. Monitor the status indicator as your query is processed
5. View results in the appropriate format (chart, table, or text)
6. Use the debug information toggle to inspect raw response data if needed

## Document Process Flow Visualization

The Document Process Flow feature provides a visual representation of the Step Functions workflow execution for each document:

![Document Process Flow](../images/DocumentProcessFlow.png)

_The Document Process Flow visualization showing the execution steps, status, and details._

### Key Capabilities

- **Interactive Flow Diagram**: Visual representation of the document processing workflow with color-coded status indicators
- **Step Details**: Detailed information about each processing step including inputs, outputs, and execution time
- **Error Diagnostics**: Clear visualization of failed steps with detailed error messages for troubleshooting
- **Timeline View**: Chronological view of all processing steps with duration information
- **Auto-Refresh**: Option to automatically refresh the flow data for active executions
- **Map State Support**: Visualization of Map state iterations for parallel processing workflows. For a document of more than 30 sections the section loops run as Distributed Maps, whose sections are child executions with histories of their own; the flow lists each child as an iteration and brings in the steps of every failed child and of a few others, so a failed section shows its failing step and error as it does for a smaller document
- **Skipped Steps**: A run that started at a later step (a reprocess from Extraction, a run after a completed review) or left out an optional step shows each step it did not do as one greyed **Skipped** entry, in step order, with a note of where the run started

### How to Use

1. Navigate to a document's detail page
2. Choose **Reports › Processing Flow** in the page's action bar
3. The flow diagram will display all steps in the document's processing workflow
4. Click on any step to view its detailed information including:
   - Input/output data
   - Execution duration
   - Error messages (if applicable)
   - Start and completion times
5. For active executions, toggle the auto-refresh option to monitor progress in real-time

### Troubleshooting with Process Flow

The Document Process Flow visualization is particularly useful for troubleshooting processing issues:

- Quickly identify which step in the workflow failed
- View detailed error messages (an Admin also sees the stack traces of failed processing functions)
- Understand the sequence of processing steps
- Analyze execution times to identify performance bottlenecks
- Inspect the input and output of each step to verify data transformation

## Download Document Data

The Document Details page's **More Actions** menu has a group of downloads that packages the document's outputs into a single ZIP archive, suitable for sharing, archival, or downstream analysis outside the IDP console. The same three scopes are available in bulk from the document list — see [Bulk download from the document list](#bulk-download-from-the-document-list) below.

### Folder layout

The ZIP preserves the **real S3 key structure** under three top-level folders that mirror their source buckets:

- `output/<key>` — files from the **OutputBucket** (section results, page OCR/confidence, page images, summary, evaluation, rule validation)
- `baseline/<key>` — files from the **EvaluationBaselineBucket** (ground-truth section results)
- `input/<key>` — files from the **InputBucket** (the original uploaded source document, optional)

This makes the archive directly comparable to the output of an `aws s3 sync` of the same buckets — users can diff, script against, or re-upload the archive without translating paths.

A self-describing `manifest.json` is written at the ZIP root capturing the export timestamp, scope, document attributes, bucket-to-folder mapping, and the list of files included. If any individual file cannot be fetched (for example, a permissions error), the download continues and the failure is recorded under `errors[]` in the manifest rather than aborting the whole archive.

### Scope options

- **Download All (ZIP)** — every output artifact for the document (summary, evaluation & rule-validation reports, per-section predictions, baselines when available, per-page text, confidence, and consolidated OCR page data). The options dialog offers two checkboxes:
  - **Include page images** (off by default) — includes the rendered page image for each page (can significantly increase archive size).
  - **Include source document** (off by default) — includes the original uploaded file from the **InputBucket** under `input/<key>`.
- **Download Predictions (ZIP)** — only the per-section `sections/<id>/result.json` files (under `output/`) plus the `manifest.json` and `document-attributes.json`.
- **Download Baselines (ZIP)** — only the per-section `sections/<id>/result.json` files from the **EvaluationBaselineBucket** (under `baseline/`). This option is shown only when an evaluation baseline is available.

### Fetching mechanics

Every file in the archive is fetched directly from S3 using a short-lived presigned URL, preserving binary content byte-for-byte. **Every URL is signed by the backend**, through the `getFilePresignedUrl` resolver, whichever bucket the file is in — the **OutputBucket** and **InputBucket** included. Your browser's Cognito credentials grant **nothing** on the document buckets, so a URL signed in the browser would fail with HTTP 403 at fetch time; routing the signature through the resolver is also what puts a group check and the caller's configuration-profile scope in front of the bytes. Up to 5 files are fetched in parallel. The surfaces that show many pages at once — the page-image viewer and the page thumbnails — use the batch form, `getFilePresignedUrls`, so opening a document asks for its page URLs in a single call — or, for a document of more than 250 pages, in one call per 250 — rather than one call per page. A progress modal reports status during the download and offers a **Cancel** button for large documents. A section row's ⋮ menu has **Download Data** and **Download Baseline** for single-file downloads.

### Bulk download from the document list

The document list's **Download** menu covers both the table itself and the artifacts of the documents you select. The two are grouped separately because they differ in scope:

- **Document list → Table as Excel (N rows)** — the document list as a spreadsheet, covering every row currently passing the filter (not just the selected ones). This is the same export the list's download button previously offered on its own.
- **Selected documents (N) → All data / Predictions / Baselines (ZIP)** — the same three scopes described above, applied to every document you tick in the table. Disabled until you select at least one row; **Baselines** additionally requires that at least one selected document has an evaluation baseline.

A bulk archive contains **one top-level folder per document**, named after its object key, each laid out exactly as a single-document archive (`output/`, `baseline/`, `input/`, `document-attributes.json`, `manifest.json`). An additional `manifest.json` at the ZIP root indexes every document with its folder, file count, and error count. Documents whose keys would collide once sanitized for the filesystem (for example `a/b.pdf` and `a_b.pdf`) get a numeric suffix rather than overwriting each other.

Selecting a scope opens a confirmation dialog stating how many documents are included; for **All data** it also carries the page-image and source-document toggles. The progress modal reports both file and document counts (`24 of 60 files processed · 3 of 5 documents`), and **Cancel** stops the export at the next file. Per-file failures are recorded per document and reported in the completion dialog prefixed with the document they belong to, so one document with a permissions problem does not spoil the rest of the archive.

Two practical limits, since the archive is assembled in your browser rather than server-side:

- Selections above 25 documents raise a warning in the confirmation dialog. Large exports take minutes and hold the whole archive in tab memory, so prefer several smaller batches.
- **Include page images** multiplies size by roughly the page count; leave it off for bulk exports unless you specifically need the images.

For unattended or very large extractions, use the CLI instead — `idp-cli download-results` pulls a batch's outputs straight from S3 with no browser involved.

## Document Versions

The Document Details page includes a **Version History** panel listing every retained processing run of the document, newest first (with the current run badged). Re-uploading a document under the same key, or reprocessing it, keeps the prior results: each successful run is kept as an immutable version whose exact output bytes are pinned by S3 object version.

From the panel you can, using each row's **⋮** menu:

- **View** any past version's outputs (the version shown reads **Viewing**) read-only — its sections, page text/images, extraction results, and summary/evaluation reports are fetched from that run's pinned S3 versions, so you see exactly what that run produced even after later runs overwrote the outputs. While you view a past version, every action that changes the document is disabled with the reason, as are **Refresh** and **Edit**, and **Policy Rule Validation Summary** is unavailable because policy rule validation results aren't kept for past versions; a banner offers **Return to current version**.
- **Compare** any two versions — a section-by-section, field-level diff of their extraction results.
- **Delete** a version (Admin only) — permanently removes that run's pinned object versions; the current version cannot be deleted, and versions still referenced by another retained run are preserved.

![Version History panel listing two processing runs of the same document](../images/webui-document-versions.png)

See the [Document Versions guide](document-versions.md) for how versioning works, retention, the CLI/API surfaces, and caveats.

## Chat with Document

The "Chat with Document" feature is available at the bottom of the Document Detail view. It provides an interactive Q&A interface grounded in the text of the single document you are viewing — no other documents are considered. The panel is shown whatever the document's status, but it answers well only once the document's status is `COMPLETED`, because before then some or all of the page text may not exist yet.

Chat answers from the document's extracted page text, kept in a per-document cache (`<document key>/summary/fulltext.txt` in the output bucket) so later turns do not re-read every page. The summarization step writes that cache while the document is processed; chat writes it only for a `COMPLETED` document that has no complete copy. A copy from before the document was last processed (for example before a re-upload or a page-text edit), or one missing pages, is rebuilt. While a document is still processing or held for review, a chat turn does not write the cached copy, because the text can still change; a current copy the summarization step has already written is still used. If a document has no readable page text, the chat says so instead of querying the model: the text is not available yet while the document is processing, and no text could be read once processing has ended in any final status. The streaming endpoint and the REST fallback behave the same way.

![Chat with the Document panel answering a question that compares the payslip and W-2 in a lending package](../images/webui-chat-with-document.png)

### Model selection

Chat has its own dedicated configuration section (**Processing Settings tab → "Chat-with-Document Configuration"**) — it is **independent from summarization**. This is important because chat sends the entire document text to the model in a single prompt, so a large-context model (such as `us.anthropic.claude-opus-4-8:1m` — the default — or `us.anthropic.claude-sonnet-4-6:1m`) is usually the best choice, even if you've configured a smaller, cheaper model for summarization.

The Chat panel includes a **Model** selector that defaults to the `chat.model` in the current configuration of the profile that processed the document (its current revision, which may be newer than the one the document ran under). You can override the model for the current chat session via the dropdown. The list of selectable models comes from the `chat.model` enum in the configuration schema. The server accepts only those models and the profile's own chat model, and refuses any other model a request names (see [Document chat runs on an offered model](rbac.md#document-chat-runs-on-an-offered-model)).

When the profile's `chat.model` is `LambdaHook`, every turn goes to the Lambda
function named in `chat.model_lambda_hook_arn` (see
[Lambda Hook Inference](lambda-hook-inference.md)). The panel then shows no model
selector, the server ignores any model a request names, and the answer appears in
one piece when the function returns rather than streaming in. `LambdaHook` is not
offered in the selector for a profile on a Bedrock model, and a request naming it
there is refused.

### Turning chat off

Set `chat.enabled` to `false` in a configuration profile to turn Chat with Document
off for the documents that profile processed. The Document Detail screen then shows
no chat panel, and a chat request that reaches the server anyway is refused with
the message "Chat with Document is turned off in this document's configuration
profile." Both read the profile's current configuration, as the model selector
does. If the profile cannot be read, a chat turn is refused rather than answered
with the default settings; when the profile has been deleted since the document
was processed, the refusal names it.

> **OpenAI GPT-5.x in chat:** `openai.gpt-5.4`, `openai.gpt-5.5`, and GPT-5.6 (`openai.gpt-5.6-sol` / `-terra` / `-luna`) are supported for Chat-with-Document and **stream** token-by-token like other models. They run on the `bedrock-mantle` Responses API (US regions only) and are tuned via `chat.reasoning_effort` rather than temperature/top_p. They are hidden from the model selector in EU-region deployments. Note: chat sends the document as **text** (extracted full text), so the PDF-document-block limitation that excludes GPT-5.x from Discovery does not apply here. See [OpenAI GPT-5.x Models](./openai-models.md).

> **xAI Grok in chat:** `us.xai.grok-4.6` and `global.xai.grok-4.6` are supported for Chat-with-Document. They run on the standard Converse API and are tuned via `chat.reasoning_effort` (`none`/`low`/`medium`/`high`/`xhigh`) rather than temperature/top_p, which Grok rejects. In EU-region deployments only the `global.` ID appears in the selector — there is no `eu.` Grok profile. A large-context model is recommended for chat; Grok's 500K window is ample, though not the largest offered (the `:1m` Claude variants and GPT-6 Astra's 1.05M window are bigger). See [xAI Grok Models](./grok-models.md).

> **OpenAI GPT-6 Astra in chat:** `us.openai.gpt-6-astra` and `global.openai.gpt-6-astra` are supported for Chat-with-Document. Like Grok they run on the standard Converse API (**not** the bedrock-mantle path the GPT-5.x models use) and are tuned via `chat.reasoning_effort` (`none`/`low`/`medium`/`high`/`xhigh`/`max`) rather than temperature/top_p, which Astra rejects with a 400. In EU-region deployments only the `global.` ID appears in the selector — there is no `eu.` Astra profile. Astra's 1.05M context window is the largest offered and can accommodate large documents, but it is also the most expensive model available. A turn whose input passes 272K tokens is billed at a higher rate, double on input. See [OpenAI Models](./openai-models.md#gpt-6-astra-converse) for context limits and pricing.

If a document is "too large for chat context window" — i.e. Bedrock returns an `Input Tokens Exceeded` error — pick a larger-context model in the Chat panel's Model selector and retry. For documents that are larger than any single-prompt model can fit, use the [Knowledge Base](./knowledge-base.md) feature instead.

### Chat history

The panel keeps earlier messages visible while you stay on the Document Detail screen; leaving and returning erases them. Each answer uses the current question and the document's extracted text. Include any details from earlier turns that the model should use.

Prompt caching is applied to the document contents across successive turns on the same document, so a turn that follows within five minutes can read them at the cache-read rate instead of the full input price. Its effect on latency has not been measured.

### Streaming & live status

Chat-with-Document runs as an asynchronous workflow so it can use long-latency large-context models without hitting the API's synchronous-request timeout. Tokens are delivered by a dedicated **Lambda Function URL** with `InvokeMode=RESPONSE_STREAM` that the browser reads directly, not through the REST API (see [AppSync → REST API Migration](./migration-appsync-to-rest.md) §3). When you submit a prompt:

1. A **status pill** appears above the input area and transitions as the backend makes progress: **Queued → Loading document text → Querying {model} → Streaming response**.
2. As soon as the model starts producing output, the assistant bubble appears with a blinking cursor and **tokens stream in** live (throttled to ~200 ms / 200-char batches server-side so the UI stays responsive under heavy throttling).
3. When generation completes the status pill clears and the bubble finalizes with a timestamp and the model ID used.
4. Errors render inline in the assistant bubble in red so you can see what went wrong without losing the context of the conversation. A configuration-profile scope denial — a document outside your `allowedConfigVersions` — is rendered the same way, on deployments where the chat turn reaches the backend through the REST API. Chat streamed from the Lambda Function URL is not restricted by that scope; see [Known Limitations in the RBAC guide](./rbac.md#known-limitations).

The session is scoped to your user — other users cannot subscribe to or continue your chat session even if they know the session ID.

See the feature in action in this video:

https://github.com/user-attachments/assets/50607084-96d6-4833-85a6-3dc0e72b28ac

### How to Use

1. Navigate to a document's detail page and scroll to the bottom
2. In the text area, type in your question and you'll see an answer pop up after the document is analyzed with the Nova Pro model

## Review Studio

**Review Studio** (human-in-the-loop, or HITL, review) brings every kind of human review work into one place:
production documents held in review queues, and test sets that need ground truth.
The pages are described in [review-queues.md](review-queues.md). In outline:

- **Navigation.** A user whose only role is Annotator, and a Reviewer with no Admin,
  Author or Viewer role, sees exactly **Home** (**Inbox**, **Tasks**, **Queues**) and
  **Deployment Info**: no **Documents** and no **Extensions**. A Reviewer finds their
  work in Home › Queues and Home › Tasks, and works every Production queue and no Test
  Studio queue; Test Studio queues are for Admins, Authors and Annotators. A Reviewer
  who also holds another role keeps that role's navigation, with Tasks and Queues
  added under **Home**. Other users have **Home** with the **Inbox** only, then the
  usual sections their roles allow: **Documents**, **Assistants**, **Test Studio**,
  **Configuration**, **Extensions**, **Resources** and **Deployment Info**. Admins also
  see **Review Studio › Review Management**.
- **Review Management** (Admins) has two tables, **Production Queues** and **Test Studio
  Queues** (one per test set), one at a time: the **Production | Test Studio** switch
  beside **Refresh** chooses which. Each lists Queue, Items, Pending, Assigned and
  Annotators with an actions menu. Admins create (**Create queue**), edit and delete
  Production queues here, setting each one's name, priority, time limit, eligible
  Annotators (who works the queue) and **Enabled** switch in its **Settings**, whose
  **Questionnaire** tab holds the queue's questions and what its items show (see
  [Questionnaires](review-queues.md#questionnaires)).
  Which queue a document goes to is decided by the routing rules of its
  configuration profile (see [Routing Rules Tab](#routing-rules-tab)); with the
  built-in routing rules, a production document that raised confidence alerts, left
  a required field without a value or has a section whose extraction failed goes
  to the Default queue, when Review Routing is on in its configuration and the
  Default queue is enabled. A newly created stack turns Review Routing
  (`hitl.enabled`) on in the profiles it creates (see
  [The Review Routing switch](review-routing.md#the-review-routing-switch)).
  Queues have no threshold of their own: the alerts use each field's own
  threshold, otherwise `hitl.confidence_threshold`. A queue's page lists the
  **Routing rules that use this queue**. Deleting a queue moves its
  items to Default; Default itself can't be deleted. On each queue's page, Admins
  select items and **Assign** them to an Annotator, **Unassign** them, **Move** them
  to another queue with an optional review note, or **Skip review** (with a Skip
  All Reviews reason: the document completes with its machine output).
- **Home › Queues** lists the queues you're listed on. On a queue's page you can
  open any item read-only and **Claim** one nobody holds, which assigns it to you.
- **Home › Tasks** lists everything assigned to you, both Production review items
  and Test Studio documents, with their document, source, queue and age. Selecting
  one opens it. The **Tasks** badge counts them; completing or releasing an item
  removes it from the list and the count straight away (**Release** gives the item back
  to its queue, unassigned and not finished), and work assigned to you by an Admin
  appears within about 30 seconds.
- **The edit page** is the same for every edit, whether you open a queue item from
  Tasks, an Inbox message or Review Management, or edit a document directly.
  - A document's edit page is `#/documents/<document>/edit`. It opens the
    document's review-queue item while the document is in review and you are an
    Admin or an Annotator; for anyone else, and for a document that is not in review,
    it opens the direct edit. A document in review opens read-only in the direct
    edit, saying it is edited in its queue. **Edit** on the document page, **Edit
    Data** in a section row's ⋮ menu, **In Review** in the Document List, Home › Tasks and
    Inbox messages all open it. Annotators whose only role is Annotator can open it
    too, although they have no Documents.
  - A Test Studio document's edit page is `#/review-queues/test-sets/<id>/items/<document>`.
  - `?section=<id>` opens a section, `?field=<path>` selects a field and
    `?view=source` opens the original file, on either page. An older Production item
    link, `#/review-queues/items/<document>`, opens the document's edit page with the
    same query, and an older Test Studio document link,
    `#/test-studio/sets/<id>/doc/<document>`, opens its Test Studio item.

  The breadcrumbs follow where the page was opened from:
  **Document Processing › Documents › {document} › Edit** from the document page or the
  Document List; **Review Studio › Review Management › {queue or test set} ›
  {document}** from Review Management; **Home › Queues › {queue} › {document}** from an
  Annotator's Queues; **Home › Tasks › {document}** from Tasks; **Test Studio › {test
  set} › {document}** from Test Studio; and **Home › Inbox › {document}** from an Inbox
  message. A link that doesn't say where it came from, such as a bookmark or a copied
  field link, gets the role's usual trail: Review Management for an Admin's queue item,
  Tasks for an Annotator, Test Studio for an Author's test set item, and the document
  page for a direct edit. The title is the document's name with its status in
  parentheses, over the full object key; a queue item's **Review information** panel follows, then
  the **Document Editor** panel. Its own buttons are right of its title: **Show
  Evaluation** (where the document has an evaluation baseline), the **Section**
  dropdown, **Show Fields** (all fields, confidence alerts only, or evaluation mismatches
  only; for the Visual Editor, so disabled on the JSON tab) and **Edit Page Grouping**
  (each section's pages and class, for the roles that may change them: an Admin or a
  Reviewer on a direct edit, the item's holder on a queue item, Annotator or Admin;
  disabled with the reason otherwise, for example "Claim this item first"). They are hidden while the original file is shown.
  The page's actions are in one bar at the top, left to right: **Edit | View** (the original
  file in the editor's place); **Reports** (**History**, the document's
  [History](human-review.md#review-history) with its Timeline, Field Edits and Review
  Results; **Summary**; **Policy Rule Validation Summary**, the policy rules the
  document passed and failed with the reason for each; **Processing Report**; each in a
  dialog of the same width); **More Actions** (**Use As Evaluation
  Baseline**, for Admins and Authors); **Refresh** (read the document again, asking first when there
  are unsaved edits); then **Release** (queue items, for the assignee, with a reason), **Reject**
  (Production queue items: ends the document as rejected, with a reason), **Cancel**
  (leave, discarding unsaved edits after asking), **Save** and **Process Changes**
  (**Submit** on a queue item whose queue has a questionnaire or doesn't let its
  extracted data be edited; see [Answering a questionnaire](#answering-a-questionnaire)). A
  menu item that doesn't apply yet, such as Summary before a document is finished, or
  Policy Rule Validation Summary on a document that has no such report, is
  disabled with the reason on hover. The info icon opens a panel describing the screen. Process Changes
  processes the corrected document again from the step the changes need; the steps
  before it are not repeated. It finishes a queue item. What it asks first depends on
  where you are: on a Production queue item it opens **Finish the review**, where you
  choose **Complete review**, **Reroute** or **Send back** (see
  [Finishing a review](#finishing-a-review)); on a direct edit it saves the
  edits and asks you to confirm the reprocessing (**Confirm Reprocessing**, which lists
  the steps the run will do; see
  [What Process Changes runs](#what-process-changes-runs)); on a Test
  Studio item with no draft version of the set open it asks **Open a new version and save
  ground truth**, because it opens the next version and writes the labels as reviewed
  ground truth. Test Studio editing is draft-first: **Save** keeps a draft and opens no
  version, and while a draft version is open the header shows a `v{base} → v{draft}`
  badge. For a Test Studio document with authored ground truth,
  which has no review copy, it only marks the labels reviewed. **Edit** and **View** keep
  their labels when you can't edit: the fields are shown read-only and one notice at the
  top says why, such as *View only. This item is assigned to {name}.*, with **Claim** in
  the notice for an item nobody holds (*View only. Claim this item to work on it; it is
  then assigned to you and shows in Home › Tasks.*), or, for an Admin, **Take over** on
  an item assigned to someone else (*Assigned to {name}. Take over to edit it and process
  its changes.*). Each alert under **Review information** › **Show details (n)** is a link that moves to its field,
  and **Next alert** in its header steps through them (see
  [Why a document is in review](#why-a-document-is-in-review)). A direct edit also shows the evaluation
  baseline when the document has one: the class comparison, **Show Evaluation** to
  compare every field, and baseline editing. An Admin edits an unassigned Production
  item directly (the first saved edit, or Process Changes, assigns it to them) and
  uses **Take over** on one assigned to someone else.
- The Document List shows a queue-held document's **Status** as **HITL_IN_PROGRESS** and its
  **Review Status** as **In Review**, which for Admins and Annotators links to the
  document's edit page (its queue item). A queued document is reviewed only from that
  item, and the server refuses a direct upload of its section results meanwhile; the legacy Reviewer flow
  (**Start Review**) applies to documents outside the queues.

### Why a document is in review

A document that a routing rule placed in a review queue carries the reason for its
reviewer: the text the routing rule's author wrote, with this document's values in
it, or a generated sentence when the routing rule has no reason (see
[The reason](review-routing.md#the-reason)). It is shown in four places:

| Where | What it shows |
|---|---|
| The **Review information** panel, above the editor of a queue item | The routing notice (**Routed by rule: …**, or **Routed by the default outcome**), a yellow warning notice, with the reason under it. A document sent to review by hand has its **Sent to review** note in the same kind of notice. A long reason shows its beginning with **Show more**. **Show details (n)** holds **Failed policy rules (n)** and the alerts as chips, and n counts both; it opens expanded for an item no routing rule placed and nobody sent to review. The first three failed policy rules are listed, each with the reason policy rule validation gave; **Show all n failed policy rules** opens a dialog with **Policy rule**, **Policy**, **Reason** and **Pages**. The document's earlier review results, with their review notes, are in **Reports › History › Review Results** |
| **Home › Tasks** and a queue's **Documents** table | The **Reason** column: the routing rule's reason, otherwise the first alert, then how many policy rules the document failed. A long reason is shortened, and choosing it shows the whole text |
| **Reports › History › Timeline** | **Routing rule: …** and **Routing reason: …** on the entry written when the document was placed |
| The document page | **Review queue**, with the routing rule under the queue's name, and **Routing reason** (see [Document Details](#document-details)) |

Both work-item tables have **Preferences** (the gear icon), with the page size and
the columns shown; the choice is kept in the browser. The panel and the tables are
described in the [Annotator guide](review-queues.md#annotator-guide).

### Finishing a review

**Process Changes** on a Production queue item saves your latest edits and opens
**Finish the review**. The dialog asks **How does this review end?** and offers
**Complete the review** (your corrections are kept and processing continues with
them), **Reroute** (completes the review with a reroute reason, so a routing rule
can send the document to another queue or team; offered when the queue has reroute
reasons) and **Send back for reprocessing** (the document is processed again
without this review, and can return to a review queue). When the queue lists
reasons for the ending, a reason is required, and each reroute reason shows its
target. Every ending takes an optional **Review note**, recorded with the
[review result](review-queues.md#review-results). There is no step to choose: the
system decides where the run starts.

**Steps of the run**, under the choice, shows what the ending you chose will run
before you confirm: **Starts at** and the step, then every step of the document's
processing mode in order, each marked **Runs**, **Skipped** or **Not enabled**, and
**Sections extracted again** with the cause of each (*added*, *pages changed*, *no
result*) when the page grouping was changed during the review. If the list cannot
be read, the dialog says so with **Retry**, and the review can still be finished.

- **Complete review** and **Reroute** start at **Apply Review Changes**, or at **Extraction** for
  the sections that were added or whose pages were changed, with Apply Review
  Changes after it. Policy rule validation, Review Routing, summarization and
  evaluation follow.
- **Send back** starts at **Classification** (the beginning in Blueprint mode). The
  dialog warns that the corrections and any page regrouping are discarded.

The runs are tabled in [How a review ends](review-queues.md#how-a-review-ends).

### Answering a questionnaire

A queue item whose queue has a questionnaire shows a **Questionnaire** panel beside
the document, and its finishing button reads **Submit**, as it does on any item
whose queue shows the extracted data **View only** or **Hidden**. Answers save as
you go, and a question that depends on an earlier answer appears only when that
answer calls for it. **Submit** with a required question unanswered names the
questions and opens nothing; otherwise it opens **Finish the review**. A queue can
also show the fields read-only (**View only**), the document without its fields
(**Hidden**), or neither (**Document pages: Not shown**), and an item can show the
results its document collected in earlier queues. A submitted item shows its result
read-only. The panel, its controls and the queue settings are described in
[Questionnaires](review-queues.md#questionnaires).

### What Process Changes runs

On a direct edit, outside a review queue, **Process Changes** saves the open
section's edits and opens **Confirm Reprocessing**. The dialog says that the document
is processed again with your saved changes and that the steps before the one the run
starts at are not repeated, and then lists the run the server plans for the document
as saved, under **Steps of the run**, as the dialog that finishes a review does:
**Starts at** with the step, every step of the document's processing mode marked
**Runs**, **Skipped** or **Not enabled** (switched off in the configuration), and
**Sections extracted again** with the cause of each. **Confirm & Process** starts the
run and **Cancel** leaves the document as saved. If the steps cannot be read, a
warning headed *The steps of the run could not be loaded* gives the reason with
**Retry**; **Confirm & Process** stays available. Where the run starts depends on the
document:

| The document as saved | The run starts at | The run does |
|---|---|---|
| Every section has its extracted values (field values were edited) | Policy Rule Validation | Policy Rule Validation, Review Routing, Summarization, Evaluation |
| A section has no extracted values | Extraction, for the sections without values | Extraction and assessment of those sections, then the steps above |
| The document is not ready for that step (it never finished, or a page has no class) | The beginning | Every step; a step whose work exists skips it |

The run is routed like any other when it reaches Review Routing (see
[Review Routing](review-routing.md)), so a document can be held for review after
Process Changes. The list is not shown, and the warning is shown in its place, for a
document that waits in a review queue, one a run is working on, one the malware scan
holds, and a caller who may not process the document: `processChanges` refuses the
same. Admins and Reviewers may read the plan (see [RBAC](rbac.md)). **Save and
Re-extract** on the Edit Page Grouping board, and Process Changes on a Test Studio
item, show their own confirmation and no list.

## Inbox

Every user has an **Inbox**, in **Home**: messages that platform components post to you,
either by name or to a Cognito group you belong to. Messages are private to you;
marking, deleting or muting them does not affect anyone else's copy. There are three
entry points:

- **Bell (top navigation).** The bell shows a badge while you have unread messages and
  opens a menu with your five most recent messages, read and unread, with unread ones
  marked **Unread**. Choosing a message opens the page it links to (or the Inbox page when it has
  no link) and marks it read. The menu also offers **Mark all as read** and
  **View all in Inbox**.
- **Inbox (left navigation).** **Inbox** is the first entry of **Home**, with a badge
  showing the unread count, for every user.
- **Inbox page.** The Inbox page lists your messages with when they were received,
  their title (an unread title is bold and a read title is in normal weight; long titles are shortened, with the full title on hover),
  type and severity. Find messages by text, or filter by read
  state (**All** or **Unread**), type and severity, and sort by any column (severity
  sorts from success to error). Select messages to **Mark as read**, **Mark as unread**
  or **Delete** them. **More actions** offers **Mark all as read** and **Clear read**
  (which deletes every read message) without a selection. Each row's actions menu
  (**⋮**) opens, marks or deletes that one message. Opening a message shows its details
  and marks it read; **Open related page** follows its link. The info icon opens a panel
  describing the page.

**Settings.** The settings button (gear icon) at the top right of the Inbox page opens
**Inbox settings**, which lists the message types and lets you turn off the ones you
don't want. A muted type isn't delivered to you at all:
it is not stored and not counted. Turning a type back on affects new messages only.

**How quickly messages appear.** The bell, the navigation badge and the Inbox page
share one check for new messages, about every 60 seconds while the browser tab is
visible. Checking pauses while the tab is hidden and resumes when you return to it.
New messages update the badges and never raise a pop-up notification. Your own
actions (marking messages read or unread, **Mark all as read**, deleting them) update
the unread count on the bell and the navigation badge as soon as they complete,
without waiting for the next check.

**Retention.** Messages are kept for a limited time and up to a per-user cap; when
the cap is reached, the oldest read messages are removed first. Administrators set
both in the configuration — see
[Inbox message retention](configuration.md#inbox-message-retention).

**What arrives in the Inbox.** HITL review queues post four kinds of message, for
production items and Test Studio documents alike:

| Type (Inbox settings) | Sent when |
|---|---|
| **Review item assigned to you** | An Admin assigns an item or document to you. |
| **Your review claim was released** | An item you hold is unassigned, reassigned or moved by an Admin, or an Admin completes, rejects or removes it from review. |
| **Task reminder** | An item or document assigned to you is still open after its queue's time limit; one reminder per assignment. |
| **Review queue items waiting** | A document enters a review queue. Sent to the queue's members rather than to one Annotator, at most once per queue every 10 minutes. |

Inbox settings also list **Review claim expiring** and **Review claim expired**. The
accelerator does not send them, because assignments do not expire. See [Review queues](review-queues.md) for the queue workflow. Developers
posting messages should read the
[notifications module README](../lib/idp_common_pkg/idp_common/notifications/README.md).

## Feedback & Issue Reporting

The UI makes it easy to report bugs or request enhancements on the project's public
GitHub repository, with your deployment details pre-filled so you don't have to
hand-type them. There are three entry points:

- **Feedback menu (top navigation).** A **Feedback** menu is available in the top
  navigation bar to every user, with **Report a bug**, **Request a feature**, and
  **View existing issues**. Bug/feature links open a pre-filled GitHub issue form in
  a new tab.
- **Report this issue on GitHub (Troubleshoot modal).** After running the
  [Error Analyzer](error-analyzer.md) on a failed document, the Troubleshoot modal
  footer offers **Report this issue on GitHub** — it pre-fills the bug form with the
  document context (object key, status, configuration profile, execution ARN, and the
  agent's findings) in addition to the environment details. A **Copy full details**
  button copies the complete environment + findings text to your clipboard for
  pasting anything the URL can't carry (long transcripts are length-capped in the
  link). The modal only closes via its **Close** button (clicking outside or pressing
  Esc no longer dismisses it, so a running analysis isn't interrupted), and a
  **Minimize** button collapses it to a small restore chip while the analysis
  continues in the background.
- **Create GitHub issue (Agent Companion Chat).** The [Agent Companion Chat](agent-companion-chat.md)
  — which can also run the Error Analyzer — shows a **Create GitHub issue** button
  under the latest agent answer, offering *Report a bug* or *Request a feature*, each
  with the answer attached as additional context.
- **Resources & help panel.** The side navigation **Resources** section includes a
  **Report an issue** link, and the right-side info (Help) panel on the Document List
  includes a **Feedback & support** section with the same links.

**What gets pre-filled.** Every link opens the repository's **Bug report** or
**Feature request** issue form with its fields pre-populated, so a report filed from
the accelerator has the same structure — and the same labels and required fields — as
one filed from GitHub's own **New issue** chooser. *Accelerator Version / Build*
carries an environment summary (**Version**, **Build**, **Stack name**, and the stack
pattern) sourced from the deployment's settings, and the bug form's *AWS Region* and
*Accelerator Processing Mode* fields are filled from the same place. Context goes to
the field that describes it: the Troubleshoot path fills *Output of the 'Troubleshoot'
agent* with the document context and the agent's findings, and the Agent Companion
Chat path fills *Additional context* with the agent's answer. The report/copy
affordances appear once the agent job completes.

*Accelerator Processing Mode* is left for you to fill in on a unified-pattern stack,
which is every current deployment: the unified pattern can run either the BDA or the
Pipeline branch and which one a document takes is decided per configuration, so the
UI cannot answer the question. The stack's pattern is reported in the version field
instead.

> **Privacy note:** issues on the public repository are visible to everyone. Nothing
> is submitted automatically — GitHub always shows you the pre-filled form to review
> first. **Please review every field and redact any sensitive document data**
> (names, account numbers, PII) before submitting.

The issue forms are in English, so the pre-filled text is English in every interface
language. In French (Canada), the reminder to redact and the note that a long text was cut
(which names the **Copy full details** button) are each followed by their French on the next
line.

The in-app links select an issue form with `?template=` and fill its individual
fields by name. A pre-filled `body` cannot be combined with that — GitHub ignores
`body` once a form template is selected — so the fields are the mechanism, and the
labels each form declares are applied automatically. The forms are read from the
repository's default branch rather than from the release a deployment was built from.
Very long findings are length-capped so the URL stays inside GitHub's limit; use
**Copy full details** in the Troubleshoot modal to grab the complete text.

## Interface language

The web UI is available in English, French (Canada) and Korean. The **language menu** in the
top navigation, the globe just before your user name, shows the current language and lists each
language under its own name: **English**, **Français (Canada)** and **한국어**. Choosing one
switches the page in place, without a reload.



https://github.com/user-attachments/assets/33b46ac6-00ff-49e6-951e-bfd107e524d5



**Which language a browser opens in.** The UI takes the first of these that applies:

1. the language last chosen from the menu in this browser;
2. the first of the browser's preferred languages that the UI offers, in any region: a browser
   set to French (France) or French (Belgium) opens in French (Canada), one set to Korean
   (South Korea) opens in Korean, and one set to English (United Kingdom) opens in English;
3. English.

The sign-in page follows the same rule; it has no language menu of its own. Nothing in the
page's address selects a language.

**The choice is kept per browser.** It is stored in the browser's local storage, so it survives
a reload and signing out. Another browser or computer starts from its own preferred languages,
and clearing the site's data in the browser resets the choice. It is not saved with your user
account.

**Dates, numbers and amounts follow the language**, in the browser's time zone. In French
(Canada) a date reads `30 octobre 2026`, a time `17 h 40`, a number `1 234,56` and an amount
`1 234,50 US$`; in Korean a date reads `2026년 10월 30일`, a time `오후 5:40`, a number `1,234.56`
and an amount `US$1,234.50`. Amounts name the currency as `US$` in every language.

**Sorting follows the language too.** A table column that shows a translated status, type,
mode, source or role, such as a document's or a test run's **Status**, sorts by the text it
shows, in that language's alphabetical order, not by the English value stored behind it. A
column of names, e-mail addresses or file names is in that language's alphabetical order as
well, rather than the browser's (French (Canada) puts `côte` before `coté`, for one). Numbers
and dates keep their numeric and chronological order. Switching the language while a table is
sorted can return the table to its default order; click the column header again to sort it
once more.

**What stays English.** These are not translated:

- a setting the configuration editor does not know, such as one an extension adds: it shows its
  English in every language (the editor's own settings, help text and options are translated in
  French (Canada) and Korean);
- in Korean, the text that is not yet in the Korean catalog on the Test Studio screens, the
  schema editors, the Discovery page, the configuration screens and the administration screens
  (Capacity Planning, Custom Models, Prefix Mappings, Model Limits, Pricing and User Management),
  and the instructions and announcements a screen reader reads on the **Edit Page Grouping**
  board: these are translated in French (Canada) and only partly in Korean;
- the emails Amazon Cognito sends (invitations and verification codes), and the Cognito errors on
  the sign-in form that the sign-in form's own dictionary for the chosen language does not cover;
- the documentation site the UI links to;
- the text the **Report an issue** links pre-fill into the repository's GitHub issue forms,
  which are in English for the maintainers who triage them. In French (Canada), the two notes
  written to you, that issues are public and that a long text was cut, are followed by their
  French on the next line (see [Feedback & Issue Reporting](#feedback--issue-reporting));
- the prompt a suggested chat prompt sends (its label is translated);
- in **Preview prompts**, the text the solution adds around a configured prompt, such as the
  forced tool's description, the class list's markup and the `Expected Schema:` label, so that the
  preview and its token count match what the model receives;
- in Agent Chat's tool-activity block, the working text of the Code Intelligence agent and of
  external MCP agents, which send their queries to services outside the deployment; the reply
  itself, and the working text of the Analytics and Error Analyzer agents, are in the chosen
  language, as described after this list;
- the answer on the **Document Analytics** page when the only agent selected is the Code
  Intelligence agent or an external MCP agent. Those agents are not given the UI's language,
  because their queries go to services outside the deployment, so the answer is in English
  unless the question asks for another language. With any other agent selected as well, the
  answer is written in the chosen language;
- CSV column headers and the words in their cells, generated report headings and exported files'
  names, and in the files Test Studio, the document list and the configuration comparison export,
  the row names and words such as `N/A`, `Total`, `(deleted)` and `Not set`, so that tools reading
  the exports keep working;
- error messages from the backend that carry no code the UI can translate, and the short
  fallbacks shown when an error has no text of its own, such as `Unknown error`. That includes
  the per-run detail after a Test Studio abort that could not confirm every document stopped:
  the warning's first sentence is translated, and the list of runs and reasons after it is the
  backend's. Likewise the browser's own message for a JSON text that does not parse, when it is
  not one of the common cases the UI words itself (such as a stray character, a cut-off file,
  an unquoted property name or a misplaced string), the YAML reader's own message for a YAML
  text that does not parse in a profile's **YAML View**, or in the **YAML View** and an imported
  YAML file on the **Pricing** and **Model Limits** pages, and the PDF reader's own reason when
  the page previews of a PDF chosen on the **Discovery** page cannot be drawn (such as
  `Invalid PDF structure.`). The other text the backend writes is the backend's too: the status
  and progress messages of Discovery jobs (such as `Discovery complete. Added document class
  'Invoice'`), the last of a Policy Discovery job's warnings when it only counts the further
  rules (`…and 3 more rules may hold values from one document.`), the warnings it adds after
  **Note:** when a profile is saved (such as a model not offered in the stack's Region), and the
  result of a blueprint sync (such as `Successfully synchronized 3 document classes to the
  Amazon Bedrock Data Automation project`), and the progress messages of a Test Set Generator job
  (such as `55% Generating 5 synthetic document(s)`). In the extensions bundled with the solution, the
  text their own backends and the host send is theirs too: an error with no code the page can
  translate (such as why a ConfBench test set ingest failed) and, when a backend sends no message,
  the HTTP status line the Sample: Document Status, PII Anonymization and health insurance review
  pages show (such as `500 Internal Server Error`); the health insurance review sample's **Full
  markdown summary**, which is the rule validation's own markdown, and the status of its Rules
  Discovery jobs; and a name or sentence the page does not know, which shows as sent: a dataset tier,
  its summary or a variant's note on the ConfBench page, or a claim status or rule result a newer
  backend adds. Likewise the browser's own message when a page cannot reach its backend at all (such
  as `Failed to fetch`);
- the names and descriptions the backend sends for the agents on the **Document Analytics** page,
  for the Inbox's message types, for the review queues, such as the **Default** queue, and for
  the sample documents on the **Upload Documents** page, and the names and descriptions of the
  standard classes and their attributes in **Import Standard Class** (an imported class keeps them
  as written), as well as the sentence the backend writes to say which configuration profile a
  document key gets and why: the result of **Test a key** on the **Prefix Mappings** page, and the
  notices on the **Upload Documents** page that show the same sentence;
- the database schema the **Document Analytics** page shows when an agent read it, which mirrors
  the schema the Analytics agent is given;
- Inbox messages stored before 0.7.1, and messages from a producer that sends no message key,
  such as an extension's. The review queue and Test Studio messages (an item assigned to you,
  a claim released, expiring or expired, a reminder, a bulk job's result, items waiting in a
  queue) and the notice that an MCP credential expires soon are shown in the chosen language,
  with the document, queue, test set and credential names as stored;
- in Korean only: **Job**, **Jobs**, **Task** and **Tasks**, the names of Home › Tasks and Home ›
  Jobs and of what they list, kept in English so the two stay apart. A help panel or notice
  that names a button, menu item or tab in a sentence names it as the screen shows it: in
  Korean for a translated control (**페이지 그룹화 편집**, **저장**), and in English for a control
  whose text is not yet in the message catalog;
- extensions that do not translate their own text, and the name and description of an extension
  whose catalog entry has no translation for the chosen language. The extensions bundled with the
  solution show their own pages in French (Canada) too, from the version this release publishes:
  an Admin updates an installed one from its page to see them. In Korean their pages show in
  English, with Korean dates and numbers. The extension catalog and the
  side navigation list each extension under the name and description in its catalog entry, in
  the chosen language where the entry translates them; the extensions bundled with the solution
  have French (Canada) names and descriptions, apart from **PII Anonymization**, whose name stays
  English, and Auto Optimizer (Beta) and Monitor (Beta), whose descriptions are translated and
  whose names are kept as their AWS Marketplace listings give them. On the PII Anonymization
  pages, the mode names stay English, as the extension's guide names them: **Redact copy and
  stop**, **Redact copy and continue** and **Tokenize and restore**, and in the Redaction Report
  **Redact & stop** and **Redact & continue**.
  The standard controls inside an extension, such as pagination or a dialog's close button,
  follow the UI language anyway, so such an extension shows them in the chosen language around
  its English text;
- document data, always: extracted values, document class names, configuration content and file
  names appear as they were written, and so do the rule names, reasons and policy text the health
  insurance review sample shows, and the description the PII Anonymization wizard writes into each
  profile it creates (such as `PII companion of invoices — processes the redacted copy (preprocessing
  off).`).

**Agent answers follow the language.** Quick Start, Agent Chat and the document chat answer in
the chosen language, and Quick Start and Agent Chat name screens, settings and extensions as
that language shows them (see
[Quick Start in French (Canada) or Korean](quick-start.md#in-french-canada-or-korean)). A
document chat profile's own system prompt can still ask for another language. The answers on
the **Document Analytics** page and in the **Troubleshoot** dialog are in the chosen language
too: a text answer, the titles, axis labels and column headings of a chart or table, and the
Troubleshoot analysis with its section headings. The queries the agents run, and the values
they return (document IDs, class names, dates, log lines and error messages), are as they are
in English (see [Agent Analysis in French (Canada) or Korean](agent-analysis.md#in-french-canada-or-korean)).

A message without a translation in the chosen language is shown in English;
`make ui-i18n-coverage` lists those messages by id, per language.

Developers: the [i18n README](../src/ui/src/i18n/README.md) explains how a message is declared
and how a language is added.

## Authentication Features

The web UI uses Amazon Cognito for secure user authentication and authorization:

### User Management

- Admin users can be created during stack deployment
- Optional self-service sign-up with email domain restrictions
- Automatic email verification
- Password policies and account recovery

### Security Controls

- Multi-factor authentication (MFA) support
- Temporary credentials and automatic token refresh
- Role-based access control using Cognito user groups
- Secure session management

## Deploying the Web UI

The web UI is automatically deployed as part of the CloudFormation stack. The deployment:

1. Creates required Cognito resources (User Pool, Identity Pool)
2. Builds and deploys the React application to S3
3. Sets up CloudFront distribution for content delivery (or API Gateway for VPC-based hosting — see [API Gateway Hosting](./apigateway-hosting.md))
4. Configures necessary IAM roles and permissions

## Accessing the Web UI

Once the stack is deployed:

1. Navigate to the `ApplicationWebURL` provided in the stack outputs
2. For first-time access:
   - Use the admin email address specified during stack deployment
   - Check your email for temporary credentials
   - You will be prompted to change your password on first login

## Running the UI Locally

To run the web UI locally for development:

1. Navigate to the `/ui` directory
2. Create a `.env` file using the `WebUITestEnvFile` output from the CloudFormation stack:

```
VITE_USER_POOL_ID=<value>
VITE_USER_POOL_CLIENT_ID=<value>
VITE_IDENTITY_POOL_ID=<value>
VITE_API_BASE_URL=<value>
VITE_STREAM_URL=<value>
VITE_AWS_REGION=<value>
VITE_SETTINGS_PARAMETER=<value>
```

Copy the output verbatim — it carries additional variables (external-IdP
settings, bucket names, feature flags) beyond the ones shown above.

3. Install dependencies: `npm install`
4. Start the development server: `npm run start`
5. Open [http://localhost:3000](http://localhost:3000) in your browser

A deployed UI reads these values from `runtime-config.json` (see below) rather than
from `.env`. The development server has no such file, so the UI falls back to
`.env`; that fallback exists only in development, and a production build contains
no value from `.env` or from its build environment (`make ui-build-only` checks this).

## Configuration Options

The following parameters are configured during stack deployment:

- `AdminEmail`: Email address for the admin user
- `AllowedSignUpEmailDomain`: Optional comma-separated list of allowed email domains for self-service signup
- `CognitoEmailSesIdentityArn` and `CognitoEmailFromAddress`: Optional Amazon SES identity that sends the invitation and verification emails, instead of Cognito's default email. See [Sending Cognito's emails through Amazon SES](./deployment.md#sending-cognitos-emails-through-amazon-ses)

### Runtime configuration (`runtime-config.json`)

The UI bundle contains no value from your stack. When the page loads, the UI
first fetches `runtime-config.json` from beside `index.html` (`/runtime-config.json`
with CloudFront hosting, `/api/runtime-config.json` with API Gateway hosting) and
reads the user pool, identity pool, API and streaming URLs, Region, settings
parameter and sign-in options from it. The bundle itself is built once, when the
release is published, and is the same for every stack; the stack's
`WebUIDeployment` custom resource copies it into the Web UI bucket and writes the
file from the stack's values. If the file is missing or invalid, the UI shows an
error page naming the problem instead of a blank screen.

Some CloudFormation parameters change the contents of that file:

| Parameter | Affects |
|-----------|---------|
| `AllowedSignUpEmailDomain` | Whether the login page offers the **Sign Up** tab |
| `ExternalIdPType` / `ExternalIdPName` | The federated "Sign in with …" button and Amplify's OAuth configuration |
| `ExternalIdPAutoLogin` | Automatic redirect to the external IdP |
| `EnableQuickStartWidget` | The Quick Start entry points in the UI. The chat routes read it at run time as well, and refuse Quick Start without a rebuild |
| `WebUIHosting` | The OAuth redirect origin, and whether the deployment invalidates the CloudFront cache |
| `CustomDomainUrl` | The OAuth redirect origin |

Each of these is a value in the stack's `WebUIDeployment` resource, so
changing one on an existing stack rewrites `runtime-config.json` (and, under
CloudFront hosting, invalidates it) during that update; no manual step is
needed, and nothing is rebuilt: the UI is built once when the release is
published, and the deployment only copies it and writes that file. Everything
else the UI shows is resolved at runtime and takes effect on the next page load.

To see the values a stack's UI is using, open the `WebUIRuntimeConfigUrl` stack
output in a browser. If a parameter change ever appears not to have taken
effect, compare that file with the parameter, then hard-reload the page.

## Security Considerations

The web UI implementation includes several security features:

- All communication is encrypted using HTTPS
- Authentication tokens are automatically rotated
- Session timeouts are enforced
- CloudFront distribution uses secure configuration (or API Gateway with AWS-managed TLS for VPC-based hosting)
- S3 buckets are configured with appropriate security policies
- API access is controlled through Cognito (the REST API's User Pools authorizer) and IAM (the chat streaming Function URL)
- Optional Web Application Firewall (WAF) protection for the REST API

### Web Application Firewall (WAF)

The solution can attach a **REGIONAL WAFv2 WebACL to the REST API stage** that
carries every UI query and mutation:

- **IP-based access control**: Restrict API access to specific IP ranges
- **Default behavior**: By default (`0.0.0.0/0`), WAF is disabled and all IPs are allowed
- **Configuration**: Use the `WAFAllowedIPv4Ranges` parameter to specify allowed IP ranges
  - Example: `"192.168.1.0/24,10.0.0.0/16"` (comma-separated list of CIDR blocks)
- **Security benefit**: the WebACL's default action is `Block`, so only your listed IPv4 ranges reach the API at all

When configuring the WAF:

- IP ranges must be in valid CIDR notation (e.g., `192.168.1.0/24`)
- Multiple ranges should be comma-separated
- The WAF is only enabled when the parameter is set to something other than the default `0.0.0.0/0`
- The allow-list is exactly what you specify. Nothing is added implicitly — in particular there is **no** automatically maintained IPSet of AWS Lambda service ranges, because backend Lambdas write DynamoDB directly and never call the UI API. If you restrict ranges, make sure the ranges your browsers egress from are included, or the UI will not load data.
- The WebACL is REGIONAL and lives in the stack's own Region. Unlike CloudFront, API Gateway does not require a us-east-1 WebACL.
- WAF protects the data API, not the static-asset origin. For access control on the UI itself, use CloudFront geo-restrictions or the private API Gateway hosting option (see [API Gateway Hosting](./apigateway-hosting.md)).

## Monitoring and Troubleshooting

The web UI includes built-in monitoring:

- CloudWatch metrics for API and authentication activity
- Access logs in CloudWatch Logs
- CloudFront distribution logs (or API Gateway access logs for VPC-based hosting)
- Error tracking and reporting
- Performance monitoring

To troubleshoot issues:

1. Check CloudWatch Logs for application errors
2. Verify Cognito user status in the AWS Console
3. Check CloudFront distribution status (or API Gateway stage / execute-api endpoint health for VPC-based hosting)
4. Verify API endpoints are accessible
5. Review browser console for client-side errors
