---
title: "Review Routing"
description: "Routing rules that decide whether a processed document is reviewed and in which review queue; testing a table; DMN XML export and import"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Review Routing

## Table of Contents

- [Overview](#overview)
- [When a document is held](#when-a-document-is-held)
- [The Review Routing switch](#the-review-routing-switch)
- [The built-in routing rules](#the-built-in-routing-rules)
- [Routing rules](#routing-rules)
- [Inputs](#inputs)
  - [Inputs by stage](#inputs-by-stage)
- [Tests](#tests)
- [Inputs that are lists](#inputs-that-are-lists)
- [Outcomes](#outcomes)
- [Tables at hook points](#tables-at-hook-points)
- [The reason](#the-reason)
- [Failed policy rules](#failed-policy-rules)
- [When the queue cannot take the document](#when-the-queue-cannot-take-the-document)
- [Reviewed documents and the placement limit](#reviewed-documents-and-the-placement-limit)
- [Editing the table](#editing-the-table)
- [Warnings](#warnings)
- [Testing a table](#testing-a-table)
- [DMN XML export and import](#dmn-xml-export-and-import)
- [Engines](#engines)
- [Limits](#limits)
- [Policy rule verdicts in routing rules](#policy-rule-verdicts-in-routing-rules)
- [The showcase preset](#the-showcase-preset)
- [Configuration reference](#configuration-reference)
- [Logs and metrics](#logs-and-metrics)

## Overview

Review Routing decides, for each processed document, whether a person reviews it
and in which [review queue](./review-queues.md). The decision is made by a
**routing table**: an ordered list of **routing rules**, each with conditions, an
outcome and a reason for the reviewer. The first enabled routing rule whose
conditions all hold decides. A document that matches no routing rule gets the
table's **default outcome**.

A configuration profile keeps its routing tables in its `routing` section. One of
them is the Review Routing step's table, described on most of this page. Others can
run earlier, at a hook point such as after OCR. They can run a document again under
another profile, or change the settings of later steps in this run (see
[Tables at hook points](#tables-at-hook-points)). The tables are
versioned with the profile, so a document is routed by the tables of the
configuration revision it is processed with. A revision that holds no `routing`
section, such as one saved before routing tables existed, routes with the table the
`default` profile holds, as it takes every setting it lacks from `default` (see
[Selecting a revision for processing or testing](./configuration-profiles.md#selecting-a-revision-for-processing-or-testing)):
the built-in routing rules unless an Admin changed `default`'s. A `routing` section
whose tables are all at hook points has no table at the Review Routing step, and that
step then runs the [built-in routing rules](#the-built-in-routing-rules).

The Review Routing step's table is evaluated once per run, by the **Review
Routing** step, which comes after policy rule validation and before summarization,
in both Pipeline mode and Blueprint mode:

```
… → Extraction → Assessment → Policy Rule Validation → Review Routing → Summarization → Evaluation
```

A routing rule can therefore read everything the earlier steps produced:
extracted values, confidence alerts, missing required fields, sections whose
extraction failed, the classes of the document's sections, and the verdicts of
[policy rules](./rule-validation.md). A document the table sends to a queue stops
there (status `HITL_IN_PROGRESS`) until its review ends; a document it does not
send to a queue goes on to summarization. A routing rule can also run the document
again from an earlier step under another configuration profile (see
[Outcomes](#outcomes)).

A profile that has never been edited routes as the
[built-in routing rules](#the-built-in-routing-rules) say: a document with a
section whose extraction failed, with confidence alerts or with missing required
fields goes to the Default queue.

Routing rules that send a packet with a bank check to a Fraud check queue and a low
gross pay to an Underwriting queue, and the review that follows (~6 minutes):

https://github.com/user-attachments/assets/b92530a9-bbd4-409c-a478-6ad830d581bb

## When a document is held

A routing rule can hold a document only when all of these are true. When one of
them is false the Review Routing step lets the document continue, and its log line
says why (see [Logs and metrics](#logs-and-metrics)):

| What must be true | Logged when it is not |
|---|---|
| The document was not submitted by a Test Studio run. Those documents are reviewed as test-set work and are never placed in a production queue. A run's document is recognised as everywhere else: by `TestSetId`, by a `SubmissionSource` of `test-studio`, or by a first folder of its key that names a test run (see [Test Studio run documents](./rbac.md#test-studio-run-documents)) | `test_studio` |
| The stack has review queues. A [headless deployment](./headless-deployment.md) has none | `no_review_store` |
| **Review Routing** is on in the document's configuration profile: `hitl.enabled: true` (see [The Review Routing switch](#the-review-routing-switch)) | `hitl_off` |
| The **Default** review queue is enabled (**Review Studio › Review Management**). While it is disabled, no document is held, whichever queue a routing rule names | `default_queue_off` |

A Default queue whose settings cannot be read for a moment (a throttled or timed-out
read) is not taken for a queue that is off: the step is retried.

The same conditions decide whether a routing rule at the Review Routing step can
run a document again (see [Outcomes](#outcomes)). A table at a hook point holds no
document, so these conditions don't apply to it (see
[Tables at hook points](#tables-at-hook-points)).

## The Review Routing switch

**Review Routing** is a setting of each configuration profile (`hitl.enabled`). In
the web UI it is the **Review Routing** switch in **Configuration → Processing
Settings → Review Routing (Optional)**, the section after **Policy Rule Validation
(Optional)**. While it is off no document of that profile is held, whatever the
routing rules say.

The same section holds the two settings the built-in routing rules read,
**Confidence threshold** (`hitl.confidence_threshold`) and **Review missing required
fields** (`hitl.route_missing_required_fields`), and the Inbox and bulk-skip
settings, which apply whether or not Review Routing is on.

**Its value on a new stack.** A newly created stack turns Review Routing on in the
profiles it creates (`default` and the managed profiles), so documents with a
failed section, confidence alerts or missing required fields wait in the Default
queue for a reviewer. These cases differ:

- A preset or a custom configuration that sets `hitl.enabled` itself decides: the
  value it sets is applied, on a new stack and on each update.
- Otherwise a stack update does not change the switch. Each profile keeps the value
  it has, and a managed profile that an update adds takes the value of `default`.
- A [headless deployment](./headless-deployment.md) has no review queues, and its
  profiles are left with Review Routing off.

A profile you create later takes the value of the profile it is created from
(`default`, for a new profile name uploaded with the CLI or the SDK), unless the
configuration you save sets `hitl.enabled`.

**Turning it off for unattended processing.** A stack that processes documents with
nobody reviewing them (a batch job, a load test, a pipeline that waits for every
document to complete) needs the switch off, or documents with a low-confidence field
wait in the Default queue. Turn it off in the profile the documents are processed
with:

- In the web UI: **Configuration → Processing Settings → Review Routing
  (Optional)**, switch **Review Routing** off, and save.
- With the CLI or the SDK, upload a file that holds only the switch. An upload is
  merged into the profile, so every other setting keeps its value:

  ```yaml
  hitl:
    enabled: false
  ```

  ```bash
  idp-cli config-upload --stack-name my-stack \
      --config-file review-routing-off.yaml --config-profile default
  ```

- For a stack that should never start with it on, set `hitl.enabled: false` in the
  custom configuration the stack is deployed with (`CustomConfigPath`, or
  `idp-cli deploy --custom-config`).

## The built-in routing rules

Every profile starts with these routing rules, and a `routing` section with no
table is read as this one:

| Order | Id | Conditions | Outcome | Reason |
|---|---|---|---|---|
| 1 | `builtin-extraction-failed` | The document has not been reviewed, and the extraction of at least one section failed without failing the document | Default queue | `Sections whose extraction failed: {extraction_failed_count}. They have no extracted values: enter them from the document.` |
| 2 | `builtin-confidence-alerts` | The document has not been reviewed, and at least one field is under its confidence threshold | Default queue | `Fields below the confidence threshold: {confidence_alert_count}. Check the highlighted fields and correct them.` |
| 3 | `builtin-missing-required` | The document has not been reviewed, `hitl.route_missing_required_fields` is on, and at least one required field has no extracted value | Default queue | `Required fields with no value: {missing_required_field_count}. Fill them in from the document.` |

Default outcome: no review.

The failed extraction comes first because such a section has no fields, so its
required fields are missing too, and the first routing rule that matches gives the
reviewer the reason. See
[Where a failed section shows up](./extraction-and-confidence.md#where-a-failed-section-shows-up).

They are ordinary routing rules. You can disable them, reorder them, change their
queue or their reason, or delete them, and **More actions › Restore built-in
routing rules** on the Routing Rules tab puts back the ones the table no longer
has. A table holds only what its routing rules say: one with no routing rule that
tests `extraction_failed_count` does not hold a document for a failed section.

## Routing rules

A routing rule has:

| Part | Meaning |
|---|---|
| **Id** | Identifies the routing rule in the document's routing record, in logs and in DMN files. Lower-case letters, digits, hyphens, dots and underscores; unique in the table. On the Routing Rules tab it cannot be changed after the routing rule is added |
| **Label** | The name reviewers see on a document the routing rule placed in a queue ("Routed by rule: …"). Optional |
| **Enabled** | A disabled routing rule is kept in the table and never evaluated |
| **Conditions** | Each condition is an [input](#inputs) and a [test](#tests) on its value. The routing rule matches a document when **every** condition holds. A routing rule with no conditions matches every document |
| **Outcome** | **Send to a review queue** (and which one), or **No review**. See [Outcomes](#outcomes) |
| **Reason** | What the reviewer is told about a document the routing rule placed in a queue. Optional. See [The reason](#the-reason) |

Routing rules are tried in the order they are listed, and the first match decides.
Put the specific routing rules first: one placed after a routing rule that matches
every document it would match can never decide, and the Routing Rules tab lists
such routing rules under **Routing rules that can never match**. A routing rule that
runs the document again doesn't count here: the run it asks for, and the run after a
review, skip it (see [Running a document again](#running-a-document-again)), so the
routing rules after it still match there.

A "No review" routing rule is how you exempt documents from a later one. For
example, a first routing rule "document class is `Receipt` → No review" keeps
receipts out of review whatever the routing rules after it say.

## Inputs

An input is one fact about the processed document. Some inputs take a **path**
that says which field, policy rule, policy type or class they read.

| Input | Path | Value | Example condition |
|---|---|---|---|
| `document_class` | — | The class of the document's first section | `document_class` test `"Invoice"` |
| `section_classes` | — | The classes of the document's sections (a list) | `section_classes`, any, test `"Bank-checks"` |
| `class_present` | class | True when at least one section of the document has that class, false when none has | `class_present` path `Bank-checks` test `false` |
| `page_count` | — | Number of pages | `page_count` test `> 50` |
| `section_count` | — | Number of sections | `section_count` test `[2..5]` |
| `confidence_alert_count` | — | Fields under their confidence threshold, over the sections that have not been confirmed by a review | `confidence_alert_count` test `> 0` |
| `missing_required_field_count` | — | Required fields with no extracted value, over the same sections | `missing_required_field_count` test `>= 2` |
| `extraction_failed_count` | — | Sections whose extraction failed without failing the document, over the same sections. Such a section has no extracted values and raises no confidence alert | `extraction_failed_count` test `> 0` |
| `route_missing_required_fields` | — | The setting `hitl.route_missing_required_fields` (true when unset) | `route_missing_required_fields` test `true` |
| `field_value` | `[Class:]field.path` | The value of an extracted field in every section (of that class, when the path names one); a list | `field_value` path `Invoice:GrossTotal`, any, test `> 1000` |
| `policy_rule_verdict` | `policy_type.rule_key` | The verdict of one policy rule: `pass`, `fail`, `not_found` or `unknown`; no value when the policy rule was not evaluated | `policy_rule_verdict` path `invoice_controls.total_matches_lines` test `"fail"` |
| `failed_policy_rule_count` | policy type, or empty for all | Policy rules whose verdict is `fail` | `failed_policy_rule_count` test `> 0` |
| `reviewed` | — | True when every section of the document has been confirmed by a completed review | `reviewed` test `false` |
| `review_result` | — | How the review that just ended finished: `accepted` (Complete) or `rerouted` (Complete with a reroute reason). Empty on any other run | `review_result` test `"rerouted"` |
| `review_reason` | — | The key of the reason the reviewer chose from the queue's accepted or reroute reasons. Empty on any other run, and when no reason was chosen | `review_reason` test `"fraud_team"` |
| `processing_mode` | — | `pipeline` or `bda` | `processing_mode` test `"bda"` |
| `hook_result` | `featureId.key` | A value an earlier hook returned: text, a number or true/false. Tables at hook points only. See [Reading a hook's result](#reading-a-hooks-result) | `hook_result` path `ocr-scorer.ocr_quality` test `"LOW"` |

Notes on the values:

- Sections whose class is excluded from processing are left out of every input.
- A **field path** is the field's name in the class schema, with dots for nested
  fields and an index for a list item: `Vendor.Name`, `LineItems[0].Amount`.
  Prefix it with a class and a colon to read sections of that class only. When a
  profile is saved, the path must exist in the class it names, or in at least one
  class when it names none.
- A **policy rule** is named `policy_type.rule_key`, the id shown beside each policy
  rule in the Policy Rule Validation Summary.
- A **class** for `class_present` is one of the profile's document classes, and is
  compared without regard to case. `class_present` is how a routing rule catches a
  package that lacks a document it should contain: `class_present` path
  `Bank-checks` test `false` holds for a lending package with no bank check. When a
  profile is saved, the class must be a class of the profile.
- `confidence_alert_count` counts what the document page shows as confidence
  alerts: each field against its own threshold, otherwise against
  `hitl.confidence_threshold` (see
  [Extraction and Confidence](./extraction-and-confidence.md)).
- `review_result` and `review_reason` have a value only on the run after a
  completed review, the one that evaluates the routing table again. A rejected or
  skipped review ends before the table is read, so those results never reach it.
  The reason is a key from the queue's list (see
  [Creating a queue](./review-queues.md#creating-a-queue)); the rule editor takes it
  as free text. A routing rule on `review_result = "rerouted"` and
  `review_reason = "fraud_team"` holds a rerouted document in another queue, which
  is how a reviewer hands a document to another team (see
  [Review results](./review-queues.md#review-results)).
- An input the document has no value for is empty. This is the case for
  `document_class` on a document with no sections, and for `policy_rule_verdict`
  when policy rule validation did not run. [Tests](#tests) says how an empty
  value compares.

### Inputs by stage

A table reads the inputs that have a value at its stage. A save refuses a condition
on another input, and the message names the input and the stage.

| Input | `post_ocr` | `post_classification` | `post_extraction` | `post_rule_validation` | Review Routing step |
|---|---|---|---|---|---|
| `page_count`, `processing_mode`, `route_missing_required_fields` | Yes | Yes | Yes | Yes | Yes |
| `hook_result` | Yes | Yes | Yes | Yes | — |
| `document_class`, `section_classes`, `class_present`, `section_count` | — | Yes | Yes | Yes | Yes |
| `confidence_alert_count`, `missing_required_field_count`, `extraction_failed_count`, `field_value`, `reviewed` | — | — | Yes | Yes | Yes |
| `policy_rule_verdict`, `failed_policy_rule_count` | — | — | — | Yes | Yes |
| `review_result`, `review_reason` | — | — | — | — | Yes |

A document has sections and classes once it is classified, and extracted values
once its sections are extracted. `reviewed` tells whether a review confirmed the
extracted values, so it starts at `post_extraction` too.

### Routing on a review's result

`review_result` and `review_reason` let a routing rule act on how a reviewer ended
the review. They have a value only on the run that follows a completed review
(**Complete**, with or without a reroute reason), which is the run that evaluates
the routing table again. On every other run, including a document's first, they are
empty.

- `review_result` is `accepted` when the reviewer completed the review with an
  accepted reason or with none, and `rerouted` when they completed it with a reroute
  reason.
- `review_reason` is the reason's **key**, not its label. Accepted reasons and
  reroute reasons are two separate lists of the queue (see
  [Creating a queue](./review-queues.md#creating-a-queue)), so the same key can mean
  different things in each. Test `review_result` beside `review_reason` to say which
  list you mean.
- A reroute reason's **target** is data for the systems downstream of the review: it
  is published with the document's review results, and it does **not** place the
  document anywhere. Only a routing rule places a document, so a reroute reaches
  another queue only when a routing rule like the first one below holds it there.

Worked routing rules, in the order they would sit in the table:

| Routing rule | Conditions | Outcome |
|---|---|---|
| Hand rerouted documents to the fraud team | `review_result` test `"rerouted"`; `review_reason` test `"fraud_team"` | Send to the `fraud` queue |
| Second look at accepted exceptions | `review_result` test `"accepted"`; `review_reason` test `"accepted_with_exception"` | Send to the `compliance` queue |
| Hold unreviewed invoices over a limit | `reviewed` test `false`; `review_result` test `null`; `field_value` path `Invoice:GrossTotal`, any, test `> 10000` | Send to the `approvals` queue |
| Never hold a rerouted document again for alerts | `review_result` test `!= "rerouted"`; `confidence_alert_count` test `> 0`; `reviewed` test `false` | Send to the Default queue |

How to write them:

- **Guard with `null`** to keep a routing rule to documents no reviewer has ended
  yet: `review_result` test `null` holds on a document's first run and on every run
  that is not the one after a completed review.
- **Guard with `!= "rerouted"`** to keep a routing rule from catching a document a
  reviewer has just handed on. Remember that `!= "rerouted"` also holds when the
  input is empty.
- **Pair with `reviewed`.** `reviewed` is true only when every section has been
  confirmed by a completed review; a document whose pages were regrouped in the
  review has sections nobody confirmed, so `reviewed` is false on its next run while
  `review_result` still has the review's value.
- **The placement limit applies.** A routing rule that holds a reviewed document
  counts as a placement in a row, so a reroute chain stops at
  **Maximum placements in a row** (see
  [Reviewed documents and the placement limit](#reviewed-documents-and-the-placement-limit)).
- **Test such a rule on a reviewed document.** **Test on a document** reads the
  result of the document's latest review when that review was completed (see
  [Testing a table](#testing-a-table)). Complete a review of a test document with
  the reason you route on, then test the table on that document's key.

## Tests

A test is written in the cell syntax of DMN decision tables (S-FEEL unary tests).

| Test | Holds when the value … |
|---|---|
| `-` | Always (the condition is not used) |
| `"Invoice"` | equals the text `Invoice` (case-sensitive) |
| `"Invoice", "Credit-Note"` | equals one of the listed values |
| `not("Receipt")` | is not `Receipt` |
| `!= "Receipt"` | is not `Receipt` |
| `1000` or `= 1000` | equals 1000 |
| `> 1000`, `>= 1000`, `< 5`, `<= 5` | compares that way with the number |
| `[1..10]` | is from 1 to 10, both included |
| `(1..10)` | is between 1 and 10, both excluded |
| `[1000..5000)` | is at least 1000 and less than 5000 |
| `true`, `false` | is that boolean |
| `> date("2026-01-01")` | is a date after 1 January 2026 |
| `null` | is empty |

How values are compared:

- **Numbers** are compared exactly. An extracted value that is text holding a
  number (`"1250.00"`) is read as that number. A decimal value is read as it is
  written, so an extracted `field_value` of `0.8` does not satisfy `> 0.8` and does satisfy
  `>= 0.8`. A value that is not a number does not satisfy a numeric test, and is
  not an error.
- **Text** is compared as it is: `"invoice"` does not match `Invoice`.
- **Dates** are written `date("YYYY-MM-DD")` and compare with a value in ISO form
  (`2026-03-31`, or the date part of `2026-03-31T10:15:00Z`).
- **Booleans** are `true` and `false`, without quotes. A boolean is never read as
  a number.
- An **empty value** equals nothing, so `"Invoice"` does not hold for it, and
  `!= "Invoice"` and `not("Invoice")` do. A comparison (`<`, `>`, a range) with an
  empty value, or with a value of another type, holds neither way: `> 1000` does
  not hold, and neither does `not(> 1000)`. Use `null` to test for emptiness.

A test that cannot be read is refused when the profile is saved, with the routing
rule, the input and the position of the error. **Validate**, beside a test written
as an expression, runs the same check before you save (see
[Editing the table](#editing-the-table)).

## Inputs that are lists

`section_classes` and `field_value` have one value per section. For these the
condition also says how the test is applied (**Match**):

| Match | The condition holds when … |
|---|---|
| `any` | the test holds for at least one value |
| `all` | there is at least one value and the test holds for every one |
| `count` | the test holds for the **number** of values |

Examples: `section_classes`, any, `"Bank-checks"` (the package contains a bank
check); `field_value` `LineItems[0].Amount`, all, `<= 500`; `section_classes`,
count, `> 10` (more than ten sections of any class). For `field_value`, sections
in which the field has no value contribute no value.

## Outcomes

A routing rule's outcome is a list of **actions**: what happens to a document the
routing rule matches. An outcome holds at most one action. An empty list means the
document is not reviewed. The Routing Rules tab shows the list as one choice:

- **Send to a review queue** (`actions: [{type: review_queue, queue: <id>}]`). The
  document is placed in the queue the routing rule names and stops with status
  `HITL_IN_PROGRESS`. The queue is named by its id; create it first in **Review
  Studio › Review Management** (see
  [Review Queues](./review-queues.md#creating-a-queue)). A save is refused when a
  routing rule names a queue that does not exist.
- **No review** (`actions: []`). Processing continues with summarization.
- **Run again from a step** (`actions: [{type: run_from, start_at: <step>,
  profile: <name>, overrides: {<setting>: <value>}}]`). The run ends at the Review
  Routing step, or at the hook point of a [table there](#tables-at-hook-points), and
  the document runs again from `start_at`. It runs under the
  profile `profile`, with the settings in `overrides`, or both. See
  [Running a document again](#running-a-document-again).
  The routing rule dialog edits this action as **Run again from a step**.
- **Override settings** (`actions: [{type: override, overrides: {<setting>:
  <value>}}]`). At a [hook point](#tables-at-hook-points) only. The steps still to
  run in this run use the settings in `overrides`, and nothing runs again. See
  [Overriding settings in this run](#overriding-settings-in-this-run).

The **default outcome** is what a document that matches no routing rule gets. It
has the same two parts as a routing rule's, actions and a reason, and it is "No
review" unless you change it.

The document's review record keeps the routing rule that placed it, the queue, the
values the routing rule read, the [reason](#the-reason) and the
[failed policy rules](#failed-policy-rules). Reviewers see "Routed by rule:
*label*" with the reason in the item's **Review information** panel, the document page
shows **Review queue** (with the routing rule under the queue's name) and **Routing
reason**, and `review/status.json` carries `routed_by` (see
[Review status for downstream consumers](./review-queues.md#review-status-for-downstream-consumers)).

### Running a document again

A `run_from` action suits a document the first run handles poorly, such as a
low-quality scan that a larger model reads better. The action names another
profile (`profile`), settings to change for the run (`overrides`), or both. The
document keeps its id, its input file and its row in the document list.

A run under another profile uses that profile's models. A
[hook-only](./lambda-hook-inference.md#hook-only-profiles) profile can name one that
isn't hook-only, and the document's content then goes to the models that profile
calls.

`start_at` is the step the document runs again from:

| `start_at` | Kept from the first run | Done again |
|---|---|---|
| `classification` | OCR | Classification and the steps after it |
| `extraction` | OCR, classification | Extraction and the steps after it |
| `assessment` | OCR, classification, extraction | Assessment and the steps after it |
| `policy_rule_validation` | Everything before policy rule validation | Policy rule validation, Review Routing, summarization, evaluation |

In Blueprint mode `policy_rule_validation` is the one start, because one call does
OCR, classification and extraction.

What happens:

1. The Review Routing step checks that the document can run again there. A named
   profile must exist, process in the same mode (Pipeline or Blueprint) and have no
   preprocessing hook, which a later start would skip. The first run's output for
   the earlier steps must be there, and the overrides must pass the
   [save checks](#limits). A profile that selects Blueprint mode with no
   blueprint project linked processes in Pipeline mode, for this check, for the
   check when you save the routing rule, and for a run.
2. The run ends with status `QUEUED`. Summarization, evaluation, the postprocessing
   hook and the post-processing Lambda don't run on it.
3. The run that follows starts from `start_at`. With a profile, it runs under that
   profile at its published revision. Without one, it keeps the profile and
   revision it ran under. Its outputs from `start_at` on replace the first run's,
   and its Review Routing step routes the document with the table of the profile it
   runs under.

The document's token and page usage carries over, so the document's cost covers
both runs. The usage report counts a run's own usage once, by model, so the run
that follows shows the model it ran. The document's history gets **Run again by a
routing rule**, with the step, the profiles, the overrides and the routing rule.
The values the routing rule read are kept there, and stay out of the logs and the
Step Functions execution history. When the routing rule names a profile,
Document Details shows it as **Chosen by a routing rule**. The first run's version
is marked as run again by a routing rule, and the run that follows is recorded as
a `routing_rerun` run, unless it ends in a review, which labels it as a review's
run.

A document runs again once per chain, and a routing rule never starts a run that
would discard someone's edits or a finished review. Where `run_from` isn't allowed,
a routing rule with that action is skipped, and evaluation goes on to the next
routing rule. A default outcome whose action is `run_from` counts as no review
there.

| The run | Can a routing rule run the document again? |
|---|---|
| A new upload | Yes |
| A reprocess that starts at the beginning, classification or extraction | Yes. It starts a new chain |
| A reprocess that starts later, or that extracts only some sections | No. It keeps extracted values, which can hold edits |
| A review that was sent back | Yes. It starts a new chain, and the review's corrections were discarded |
| The run a `run_from` action asked for | No. The document already ran again |
| **Process Changes** | No. It would discard the edits |
| After a review was completed, rerouted, skipped or rejected | No |
| A restart of a failed run | No. The run doesn't record whether the document already ran again. To let the routing rule apply, reprocess the document from extraction or earlier |
| A run with no run plan, such as a message sent to the document queue by your own code | No |

In a new chain, each time a routing rule runs the document again, the document pays
for both runs again. Add `reviewed = false` to the routing rule, or a condition on
the profile's results, if a sent-back document should not run again.

When the check in step 1 fails, the document goes to the Default queue, and the
reviewer reads why (`rerun_unavailable`). This happens when the profile was deleted
or changed after the routing rule was saved.

When the run that follows isn't queued after all, the document doesn't stay
`QUEUED`:

| What happened after the run ended | The document ends as | Processing issue |
|---|---|---|
| The profile changed, or the overrides no longer apply, in the moment before the next run was queued | `FAILED` | `routing_rerun_refused`, with the reason |
| The request the run left can't be read, for example during a stack update | `FAILED` | `routing_rerun_unreadable` |
| You aborted the document | `ABORTED` | None. The abort stands and no run is queued |

In each case the document's history gets **Run again by a routing rule: not
started**, with the routing record and the reason, and a /Jobs API file ends with
the document's status, so its job can complete. The
[document status event](./document-status-events.md) is published with that status.
A run that fails or is aborted after its Review Routing step decided to run it
again gets the same history entry.
You can reprocess the document.

If the workflow tracker can't queue the run for another reason, such as a
throttled write, it retries the event. When its retries run out, the event goes to
the tracker's dead-letter queue (`WorkflowTrackerDLQAlarm`) and the document stays
`QUEUED`, unless you redrive the event. A `QUEUED` document can't be reprocessed, so
abort it first, then reprocess it. After that, redriving the event changes nothing:
your run stands.

A document submitted by a Test Studio run isn't run again, as it isn't held either.

#### Overriding settings for the run

`overrides` changes settings for the run that follows, and for no other run. Model
escalation is the usual case. Extraction runs on a small model, and a routing rule
runs the document again from extraction on a larger one when fields have
confidence alerts:

```yaml
- id: escalate-extraction
  label: Extract again with a larger model
  conditions:
    - input: confidence_alert_count
      test: "> 0"
  actions:
    - type: run_from
      start_at: extraction
      overrides:
        extraction.model: us.anthropic.claude-sonnet-4-6
```

On the run that follows, this routing rule is skipped, so the built-in confidence
rule after it holds the document for review if alerts remain.

The settings you can override:

| Settings | Step |
|---|---|
| `classification.combined.llm.model`, `.temperature`, `.top_p`, `.top_k`, `.max_tokens` | Classification |
| `extraction.model`, `.temperature`, `.top_p`, `.top_k` | Extraction |
| `extraction.confidence.model`, `.temperature`, `.top_p`, `.top_k` | Assessment |
| `summarization.model`, `.temperature`, `.top_p`, `.top_k`, `.max_tokens` | Summarization |
| `summarization.enabled` | Summarization |

A value is checked as the profile's own setting is. A model is a model id the
stack offers for that setting. `temperature` and `top_p` take 0 to 1, and `top_k`
takes 0 or more. `max_tokens` takes a whole number above 0, and
`summarization.enabled` takes `true` or `false`.

An override changes a step at or after `start_at`, as the run doesn't do the
earlier steps again. A save refuses `classification.combined.llm.model` on a run
that starts at extraction.

How the run uses them:

- The steps apply the overrides when they load the configuration, after the
  revision the document is pinned to. The stored profile doesn't change.
- `summarization.enabled: false` skips the summarization step, as a reprocess that
  skips it does. The summarization hook doesn't fire.
- A later run uses the profile's settings. That includes a reprocess, also of a
  run that failed with the overrides, and the run that finishes a review of the
  run that follows. A reprocess that extracts every section starts a new chain, so
  the routing rule can run the document again with its overrides.
- The document's row records the overrides of its current run (`ConfigOverrides`),
  and the run's record keeps them after a later run.
- Routing's log lines name the keys of the overrides, not their values. The values
  travel with the document, so the Step Functions execution history holds them, and so
  do the event and configuration lines the steps log at `INFO`.

Some settings decide whether an override has an effect:

- The `classification.combined.llm` settings apply when the profile classifies
  with the `combined` strategy. The `split_then_classify` strategy uses its own
  models.
- A class that names its own extraction model (`x-aws-idp-extraction-model`)
  keeps it.
- The `extraction.confidence` settings apply where confidence is scored in a
  separate pass. With confidence mode `integrated`, the extraction model scores
  it.

## Tables at hook points

A table can also run earlier in the pipeline, at a hook point, and run the document
again from there, under another profile, with settings overridden, or both. A poor scan is the usual case: an OCR
scoring hook grades the scan, and a table after OCR sends a poor one to a profile
with a stronger model before classification starts. A table there can also change
the settings of the steps still to run, without running anything again (see
[Overriding settings in this run](#overriding-settings-in-this-run)).

```yaml
routing:
  tables:
    - id: review-routing             # The Review Routing step's table
      rules: [...]
    - id: ocr-quality
      label: Poor scans
      stage: post_ocr
      order: 100                     # After the point's hooks with order 100 or lower
      rules:
        - id: poor-scan
          conditions:
            - input: hook_result
              path: ocr-scorer.ocr_quality
              test: '"LOW"'
          actions:
            - type: run_from
              start_at: classification
              profile: careful
      default_outcome:
        actions: []                  # Nothing happens: the run goes on
```

`stage` says where the table runs:

| `stage` | Where the table runs | `order` |
|---|---|---|
| `post_ocr` | Among the `ocr.postHook` hooks | Used |
| `post_classification` | Among the `classification.postHook` hooks | Used |
| `post_extraction` | Once per document, after the sections are extracted and assessed, and before policy rule validation | Ignored |
| `post_rule_validation` | Among the `rule_validation.postHook` hooks | Used |
| `after_policy_rule_validation` | The Review Routing step | Ignored |

How a table at a hook point runs:

- Lower `order` runs first. A table runs after the Lambda hooks of the same order.
  Without `order` a table has 100, as a hook does.
- The table runs in the Review Routing step's Lambda, so it has the same inputs,
  engines and routing record. The pipeline hooks dispatcher calls it among the
  hooks of its point. For `post_extraction` a state after the section map calls
  it.
- The tables are those of the configuration revision the document is processed
  with, as at the Review Routing step. A document pinned to an earlier revision
  runs that revision's tables, and a table you turn off or remove later stops only
  the documents that start after the save. A profile with no `routing` section
  takes the tables `default` holds. The Lambda hooks at a point are the profile's
  current ones, whatever revision the document is pinned to, because an extension
  installs its hook in the profile without saving a revision.
- An outcome runs the document again (`run_from`), overrides settings of the
  steps still to run (`override`), or does nothing (`actions: []`). A `run_from`
  outcome's `overrides` follow the rules of
  [Overriding settings for the run](#overriding-settings-for-the-run). It can't send the document to a review queue, as a person reviews it at
  the Review Routing step.
- A `run_from` outcome ends the run with status `QUEUED`, as at the Review Routing
  step. The hooks and tables after the table at that point don't run. The run that
  follows starts at `start_at`, under the profile and overrides the outcome names,
  and keeps the earlier output,
  so a document run again from `classification` after OCR keeps its OCR.
- Tables at `post_extraction` run in the order the `tables` list holds them. The
  `extraction.postHook` hooks run once per section, before them.
- A table at `post_ocr` that can run the document again can't come before the
  [PII tokenizer](./extensions/pii-anonymizer.md#tokenize-and-restore-mode). It would
  end the run before the tokenizer replaced the personal data, and the next run would
  read the original text. A save refuses it and names the order to use: the
  tokenizer's or higher. On the same order the tokenizer runs first.
- A table fails closed. When it can't be evaluated, a result it needs can't be
  read, the document can't run again where its outcome says, or its override doesn't
  apply, the document ends as `FAILED` with the reason. The document carries the
  reason as a processing issue (`routing_table_failed`), which the web UI shows and
  `idp-cli status` prints, and the execution history names the table too. A hook's
  `onError` setting doesn't apply to a table, and a hook that stops the hooks after
  it (`skip-remaining`) doesn't stop a table.
- When the table's engine can't answer for a moment (throttled, timed out, or its
  execution environment failed), or a section's result or the policy rule validation
  summary can't be read for a moment, the table is tried again before the document
  stops. [Engines](#engines) gives the tries. At the points other than
  `post_extraction`, the dispatcher makes them itself, so the point's Lambda hooks
  don't run again.
- A table that is off (`enabled: false`) is kept and not evaluated. A hook point
  with no table on runs nothing new. When every table at the Review Routing step is
  off, that step runs no routing rule, the built-in ones included.
- Each table a document runs is one call to the Review Routing step's Lambda. The
  document's usage counts it under `Routing`, whatever the table answers.
- A document runs again once per chain, and never when that would discard someone's
  edits or a finished review, as at the Review Routing step.
  The table in [Running a document again](#running-a-document-again) lists the runs.
- A run that starts at a later step doesn't pass the hook points before it. A run
  whose plan skips policy rule validation doesn't run the `post_rule_validation`
  tables.
- The tables run whether Review Routing is on or off, as they hold no document.
  They don't run for a document submitted by a Test Studio run.
- Blueprint mode does OCR, classification and extraction in one call, so its
  tables can be at `post_rule_validation` and at the Review Routing step. A save
  refuses a stage the profile's mode doesn't reach.

A `run_from` outcome can start the document at the steps whose inputs exist by its
stage:

| `stage` | `start_at` |
|---|---|
| `post_ocr` | `classification` |
| `post_classification` | `classification`, `extraction` |
| `post_extraction`, `post_rule_validation` | `classification`, `extraction`, `assessment`, `policy_rule_validation` |

The Routing Rules tab edits a table at a hook point as it edits the Review Routing
step's table (see [Editing the table](#editing-the-table)). At a hook point it
offers **Override settings**, with the settings of the steps after the table's
stage.

### Overriding settings in this run

An `override` outcome changes the settings of the steps still to run, in this run.
Nothing runs again. Choosing a larger model before a step runs is the usual case.
After classification, a table can send a long document to a larger extraction
model:

```yaml
- id: long-documents
  label: Long documents
  stage: post_classification
  rules:
    - id: long
      conditions:
        - input: page_count
          test: "> 20"
      actions:
        - type: override
          overrides:
            extraction.model: us.anthropic.claude-sonnet-4-6
  default_outcome:
    actions: []
```

The settings are the ones in
[Overriding settings for the run](#overriding-settings-for-the-run), with the same
checks. An override changes a step that runs after its table:

| `stage` | Steps an override can change |
|---|---|
| `post_ocr` | Classification, extraction, assessment, summarization |
| `post_classification` | Extraction, assessment, summarization |
| `post_extraction` | Summarization |
| `post_rule_validation` | Summarization |

A save refuses `extraction.model` at `post_extraction`, since extraction has run.
A `run_from` outcome runs it again instead.

How the run uses an override:

- The table puts the settings on the document (`config_overrides`). The next steps
  load their configuration with them. The stored profile doesn't change.
- A later override merges over an earlier one, key by key. The earlier one can be
  a `run_from` outcome's, which started this run, or a table's at an earlier point.
  At one point, tables run in their order.
- `summarization.enabled: false` skips the summarization step, as a reprocess that
  skips it does. The summarization hook doesn't fire. `summarization.enabled: true`
  summarizes the document in a profile that has summarization off.
- A `run_from` outcome after an override starts its run with its own overrides
  only. That run passes the hook points after its start again, so a table there
  applies its override again.
- A document held for review finishes in another run, which starts with the
  profile's settings. A `post_rule_validation` table runs again on that run. Put a
  summarization override there to reach a held document's summary.
- The document's history gets **Settings changed by a routing rule**, with the
  routing rule and the keys it changed. The document's row records the run's
  overrides (`ConfigOverrides`).
- An override that doesn't apply stops the document, as a table fails closed. A
  revision saved before a check existed can hold one.
- Routing's log lines name the keys of the overrides, not their values. The values
  travel with the document, so the Step Functions execution history holds them, and so
  do the event and configuration lines the steps log at `INFO`.

The Review Routing step takes no `override`. Only summarization runs after it, and
a table at `post_rule_validation`, which runs just before it, can override
summarization.

### Reading a hook's result

`hook_result` reads a value from the result of a hook that ran before the table.
Its path is the hook's `featureId`, a dot, and the key in the object the hook
returned: `ocr-scorer.ocr_quality`. More dots read a key inside an object, such as
`ocr-scorer.page.grade`.

- The table reads the hooks of its point with a lower or the same `order`, and the
  hooks of earlier points in this run. The points run in this order:
  `preprocessing`, `ocr.postHook`, `classification.postHook`,
  `rule_validation.postHook`. The `extraction.postHook` hooks run once per section,
  so a table doesn't read them.
- When two hooks have the same `featureId`, the later one's result is read.
- A value is text, a number or true/false. Anything else has no value, and so does
  text longer than 1 KB. [Tests](#tests) says how an empty value compares, and the
  log names the path as a stale reference.
- A save warns when no hook with that `featureId` runs before the table. It doesn't
  refuse it, so you can remove a hook a table reads.

A hook's result can be personal data. The value a table read is kept in the routing
record on the document's tracking row, as an extracted value is, and stays out of
the logs, the metrics and the Step Functions execution history. The hook's own
answer is in the execution history under `$.HookResults`, so a hook that returns
personal data puts it there itself. The state machine also logs each state's input
and output to CloudWatch Logs, in the `/aws/vendedlogs/states/<StackName>-PATTERNSTACK-<id>/workflow`
log group, so the hook's answer is there too.

### In a profile with the PII tokenizer

The [PII tokenizer](./extensions/pii-anonymizer.md) refuses an `ocr.postHook` hook
that runs before it. Its check reads the hooks, and not the routing tables. Give a
`post_ocr` table an `order` at or above the tokenizer's, so it runs on tokenized
text. A table that runs before the tokenizer and runs the document again sends
untokenized OCR output to the next run's classification.

## The reason

A routing rule that sends documents to a review queue can carry a **reason**: a
sentence or two, written for the reviewer, that say why the document is held and
what to check. The default outcome can carry one too, when it names a queue. A
reason is optional, and an outcome with no review has none.

A reason is text with **placeholders** in braces. When a document is placed in a
queue, each placeholder is replaced with that document's value:

| Placeholder | Replaced with |
|---|---|
| `{input}` | The value of an [input](#inputs) that takes no path: `{page_count}`, `{confidence_alert_count}`, `{document_class}` |
| `{input:path}` | The value of an input for a path, written as a condition writes it: `{field_value:Invoice:GrossTotal}`, `{policy_rule_verdict:invoice_controls.total_matches_lines}`, `{class_present:Bank-checks}`. Everything after the first colon is the path |
| `{condition_N.value}` | What the routing rule's N-th condition compares with: `1000` for the test `> 1000`, `1..10` for `[1..10]`. Not available in the default outcome's reason |
| `{confidence_threshold}` | The profile's confidence threshold (`hitl.confidence_threshold`) |
| `{{` and `}}` | A literal `{` and `}` |

For example, on a routing rule whose second condition is `field_value` path
`Invoice:GrossTotal` test `> 1000`:

```yaml
reason: "Invoice total {field_value:Invoice:GrossTotal} is over {condition_2.value}. Check the total against the line items."
```

A document with a gross total of 1250.00 is placed with the reason *Invoice total
1250.00 is over 1000. Check the total against the line items.*

How a value is written:

- A value the document does not have is written `(no value)`.
- A boolean is written `yes` or `no`, and a whole number without a fraction.
- A list (`section_classes`, `field_value`) is written as its values separated by
  commas. A long list shows its first five values, then `and N more`.
- A single value is cut to 200 bytes and the whole reason to 1000 bytes; a text that
  was cut ends with `…`.
- Values are filled in once. Braces inside an extracted value are text, and are
  never read as a placeholder.

A reason is checked when the profile is saved: its length, that its outcome names a
review queue, and that every placeholder names an input, with the path that input
needs (a field of the class schema, a policy rule or policy type of the Policy
Schema, a class of the profile) or a condition the routing rule has. See
[Limits](#limits).

**A routing rule with no reason gets a generated one.** It is built, in English,
from the routing rule's label and its conditions, with the value the document had:

| What placed the document | Generated reason |
|---|---|
| A routing rule with conditions | `Invoices over 1000: Reviewed false (found no); Field value Invoice:GrossTotal > 1000 (found 1250.00)` |
| A routing rule with no conditions | `<label>: this routing rule applies to every document` |
| The default outcome | `No routing rule matched.` |
| The table could not be evaluated | `The routing rules could not be evaluated, so the document is in the Default queue.` |

The generated reason is also used when a reason cannot be filled in for a document.
The record says which one a document got: `reason_source` is `admin` for the
reason as written, and `fallback` for the generated one.

**Where the reason is shown and recorded.**

| Where | What it holds |
|---|---|
| The **Review information** panel of the queue item | The routing rule (**Routed by rule: …**) with the reason under it. A long reason shows its beginning, with **Show more** (see the [Annotator guide](./review-queues.md#annotator-guide)) |
| **Home › Tasks** and a queue's **Documents** table | The **Reason** column, shortened, with the whole text on request |
| The document page | **Review queue**, with the routing rule under the queue's name, and **Routing reason** |
| The review history (**Reports › History › Review Activity**) | **Routing rule: …** and **Routing reason: …**, on the entry written when the document is placed |
| `review/status.json` | `routed_by.reason` and `routed_by.reason_source` (see [Review status for downstream consumers](./review-queues.md#review-status-for-downstream-consumers)) |
| The document's status | `idp-cli status` prints `Reason:`, and its JSON form has `routing_reason`; the SDK has `status.review.reason` (see [IDP CLI](./idp-cli.md) and [IDP SDK](./idp-sdk.md)) |
| The [reporting database](./reporting-database.md#document-reviews-table) | `document_reviews.routing_reason`: the reason **as written**, with its placeholders unfilled |

A reason filled in for a document can hold extracted values, so it is stored with
the review and never written to the logs. The reporting database gets the reason as
written for the same cause: it is read across profiles.

## Failed policy rules

When a document is placed in a review queue and policy rule validation gave it
failed policy rules, the placement records them, whichever routing rule placed the
document and whether or not that routing rule reads a policy rule result. Nothing
has to be written for it in the reason.

Each failed policy rule is recorded with its id (`policy_type.rule_key`), its
policy, its name, the explanation policy rule validation gave (as one line) and the
page numbers that explanation cites. The record holds the first ten in the order of
the Policy Rule Validation Summary, and the number of failed policy rules in all.

| Where | What it holds |
|---|---|
| The **Review information** panel of the queue item | **Failed policy rules (n)**: the first three, each with its name, its policy and the explanation, and **Show all n failed policy rules** for the rest of those recorded. **Reports › Policy Rule Validation Summary** on the edit page has the whole report |
| **Home › Tasks** and a queue's **Documents** table | The number of failed policy rules, after the reason |
| `review/status.json` | `routed_by.policy_failures` and `routed_by.policy_failure_count` |
| The document's status | `idp-cli status` prints `Failed policy rules:` with the number, and its JSON form has `policy_failures` and `policy_failure_count`; the SDK has `status.review.policy_failures` and `status.review.policy_failure_count` |

A document has failed policy rules to record only when policy rule validation runs
for its profile (see
[Policy rule verdicts in routing rules](#policy-rule-verdicts-in-routing-rules)).

## When the queue cannot take the document

The Review Routing step never drops a document that a routing rule sent to review:

| Situation | What happens | Recorded as |
|---|---|---|
| The routing rule's queue has been deleted | The document goes to the Default queue | `queue_missing` |
| The routing rule's queue is disabled | The document goes to the Default queue | `queue_disabled` |
| The table or the document's results could not be evaluated | A document that has not been reviewed goes to the Default queue | `evaluation_error` |
| A `run_from` outcome names a profile or overrides the document can't run again with | The document goes to the Default queue | `rerun_unavailable` |

The reviewer sees why the document is in the Default queue. **Routing rules that
use this queue** on a queue's page, and the confirmation dialog when you delete a
queue, show which profiles' routing rules send documents to it.

## Reviewed documents and the placement limit

When a review is completed, the document runs again from the point where the
review's changes are applied: policy rule validation runs on the corrected
values, and the routing table is evaluated again. This lets a routing rule send a
corrected document to a second queue, for example a "Compliance" routing rule that
reads a policy rule verdict which only fails after the correction.

Two things keep this from looping:

- The input `reviewed` is true for a document whose review was completed. The
  built-in routing rules test `reviewed = false`, so they do not hold a reviewed
  document again. Add the same condition to your own routing rules unless you
  intend a second review.
- **Maximum placements in a row** (`routing.max_consecutive_placements`, from 1
  to 10, default 3) limits how many times in a row a document can be placed: the
  first time, and each time a routing rule sends the reviewed document to a queue
  again. Above the limit the document continues without another review, and the
  event is recorded in its document history. A reroute that a routing rule holds
  again counts toward the limit like any other placement (see
  [Routing on a review's result](#routing-on-a-reviews-result)).

**A review completed after the page grouping was changed.** When the reviewer added
a section or changed a section's pages, the run after the review extracts those
sections again before it applies the review (see
[Regrouping pages in a review](./review-queues.md#regrouping-pages-in-a-review)).
Their new values are not confirmed by a reviewer, so `reviewed` is false for that
document, and the alerts, missing required fields and failed extractions of those
sections count again.
The built-in routing rules can therefore hold the document a second time, and that
placement counts toward the limit.

A review that ends in **Reject** ends the document as `REJECTED` and evaluates
nothing. A review an Admin skips (**Skip review**, **Skip All Reviews**) lets the
document continue without being held again. A **rerouted** review is evaluated like
a completed one: when no routing rule holds it, the document ends `COMPLETED`
with `review_result: rerouted` and the reroute's `review_target` published, so a
downstream team can act on it. A document that is **sent back** is processed
again from classification (from the beginning in Blueprint mode) and is routed as an
unreviewed document when its new run reaches the Review Routing step: `reviewed` is
false, its placements are counted from one again, and a `run_from` routing rule can
run it again (see
[Running a document again](#running-a-document-again)).

## Editing the table

The **Routing Rules** tab edits the profile's routing tables: the Review Routing
step's, and those at [hook points](#tables-at-hook-points). A save from it loses no
table.

Open **Configuration**, choose the profile, and open the **Routing Rules** tab,
after **Policy Schema**. It shows one box per table, in the order the tables run. A
table that is off keeps its place, and the tables stay where they are while you type
an order.
A table's header holds its label, **Runs after**, its **Order** at a hook point
that reads one, and an on and off switch. **Add routing table** adds one. The
hook lists of OCR, Classification, Extraction and Policy rule validation in
Processing Settings show the tables that run there, and **Open in Routing Rules**
opens one.

A table lists its routing rules in the order they are tried, with each one's id,
label, conditions, outcome and **Enabled** switch. A routing rule's label opens
it: to edit it for an Admin, to read it for anyone else. **Default outcome** and
its reason are under the table, and **Maximum placements in a row** under the
Review Routing step's.

**Add routing rule** opens the routing rule dialog, which has these groups:

- **Routing rule**: the **Routing rule id**, the **Label** and **Enabled**.
- **Conditions**: the conditions, up to the [limit](#limits), each in a box of its
  own titled with its number (**Condition 1**, **Condition 2**, …), which is the
  number a [placeholder](#the-reason) such as `{condition_1.value}` names. The first
  line of a condition chooses the **Input**, from those the table's stage has a
  value for (see [Inputs by stage](#inputs-by-stage)); for an input that takes a path, the
  **Field**, **Policy rule**, **Policy type** or **Class** it reads, from the
  profile's own; and for an input that is a list, the **Match**. The second line
  is the test, entered with guided controls:
  - a yes or no input: **Yes** or **No** (**Present** or **Missing** for *Class is
    present*);
  - a text input: **Is one of** or **Is none of**, and the values. Classes, policy
    rule verdicts and processing modes are chosen from a list; other values are
    typed;
  - a number: a comparison (**Equals**, **Does not equal**, **Greater than**, **At
    least**, **Less than**, **At most**, **Between**) and the number.

  **Edit as expression** shows the value as a [test](#tests) to type, for a test the
  controls do not offer, and **Use guided controls** goes back when the controls can
  show what was typed. Beside the expression, a link opens the explanation of
  [tests](#tests), and an Admin's **Validate** asks the server to check the
  expression with the check a save runs, using the profile's classes and policy
  rules as they are in the editor, unsaved changes included. It shows **Valid**, or
  the message the save would refuse the profile with, and the position of the error
  in the test. Nothing is saved; a check that cannot reach the server shows an
  error, never **Valid**. **Validate** does not check a **Hook result** condition:
  saving the profile checks it. A date field, and a field whose type the schema does not
  state, are entered as an expression. The menu at the top right of a condition has
  **Duplicate**, **Move up**, **Move down** and **Remove**.
- **Outcome and reason**: at the Review Routing step, **Send to a review queue**,
  with the **Review queue**, **No review** or **Run again from a step**. At a hook
  point, **No action**, **Run again from a step** or **Override settings**. **Run
  again from a step** takes the step to start at, from those the table's stage
  allows, the profile and the settings to override. In Blueprint mode the step is
  policy rule validation. **Override settings** takes the settings of the steps
  after the table's stage.
  In a [hook-only](./lambda-hook-inference.md#hook-only-profiles) profile, a model
  setting takes **LambdaHook** only, unless the run uses another profile.
  With a queue, **Reason for the reviewer (optional)** takes the
  [reason](#the-reason). **Insert value** puts a placeholder where the cursor is:
  what each of this routing rule's conditions reads and compares with, then every
  input that takes no path and the confidence threshold. The field shows how many
  of its bytes are used.

On the table:

- A routing rule's **Actions** menu has **Edit**, **Duplicate** (a copy under a new
  id, right after it), **Move up**, **Move down** and **Delete**, which asks before
  it removes the routing rule. Dragging a routing rule by its handle reorders too.
- With no table at the Review Routing step, the tab says that the step uses the
  [built-in routing rules](#the-built-in-routing-rules), and saves no table for them.
- An empty table at that step replaces the built-in routing rules, so every document
  gets the default outcome. **Restore built-in routing rules** puts them in the table.
- **More actions** has **Import DMN**, **Export DMN 1.5**, **Export DMN 1.3** (see
  [DMN XML export and import](#dmn-xml-export-and-import)) and **Restore built-in
  routing rules**.
- The tab warns when the routing rules are not evaluated, or cannot do what they
  say (see [Warnings](#warnings)).
- Nothing takes effect until you **save the configuration**. New documents use
  the table once the saved revision is the one the profile processes with (see
  [Configuration Profiles](./configuration-profiles.md)).

**Only Admins can change routing rules.** Authors and Viewers see the table
read-only, and can open a routing rule to read it. An Author's save that would
change the `routing` section is refused, and so is one that would change the `hitl`
section or another Admin-only setting (see
[Routing rules and other Admin-only settings](./rbac.md#routing-rules-and-other-admin-only-settings));
the same Author can still save every other section. A configuration uploaded with the CLI or the SDK is not
role-checked; it is authorised by the caller's AWS credentials, as every upload is.

The checks that run on save are the same on every path: the table's
[limits](#limits), that every input exists and has the path it needs, that every
test can be read and fits the input's type, that a field path exists in the class
schema, a policy rule in the Policy Schema and a `class_present` class among the
profile's classes, that every outcome's actions and reason are valid, and, on a
stack that has review queues, that every queue a routing rule names exists.

These checks run when a save writes the routing table. A save that changes
something else, such as the classes, can leave a routing rule that names a class
the profile no longer has. **Create profile** still copies that profile: when the
copy's routing rules are the source's, unchanged, a failed check is a warning and
the copy is saved.

## Warnings

**On the Routing Rules tab.**

| Warning | Shown when | Shown to |
|---|---|---|
| *Review Routing is off for this profile, so no document is held for review and these routing rules are not evaluated.*, with **Open Processing Settings** | The profile's [Review Routing switch](#the-review-routing-switch) is off | Everyone |
| *The Default review queue is off, so routing rules are not evaluated and documents use the document-page review flow.*, with a link to **Review Management** | The Default queue is disabled (see [When the Default queue is off](./human-review.md#when-the-default-queue-is-off)) | Admins |
| *Tests a policy rule result; policy rule validation is off*, on a routing rule | A condition or the reason of that routing rule reads a policy rule result, and policy rule validation is off for the profile or the profile has no policies | Everyone |
| **Routing rules that can never match** | A routing rule comes after one that matches every document it would match, other than one that runs the document again | Everyone |
| **Routing rules that cannot run at this step** | A routing rule reads an input that has no value at its table's step, or has an outcome a table there cannot take, as after a table is moved to another step | Everyone |
| *No table runs at the Review Routing step, so that step uses the built-in routing rules.* | The profile has no table, or every table runs at another step | Everyone |
| *This profile uses Blueprint mode, which does not reach …* | A table, on or off, is set to run after OCR, classification or extraction in a Blueprint mode profile, which the server refuses | Everyone |
| **Queues that do not exist** | A routing rule or the default outcome names a queue that is not a review queue | Admins |

**When a profile is saved.** A save is accepted, with a warning, when it leaves a
routing rule that reads a policy rule result in a profile where policy rule
validation does not run (it is off, or the profile has no policies). There is one
warning for each enabled routing rule whose conditions test a policy rule result,
one for each whose reason only shows one, and one for a default outcome's reason
that does:

```
Routing table 'review-routing', rule 'compliance-check': this routing rule tests a policy rule result (failed_policy_rule_count), and policy rule validation is off for this profile or it has no policies, so the routing rule never matches.
```

A save also warns about an outcome that overrides a setting this profile doesn't use,
so the override would change nothing (see
[Overriding settings for the run](#overriding-settings-for-the-run)):

```
Routing table 'ocr-quality', rule 'low': the override of classification.combined.llm.model has no effect, because this profile classifies with split_then_classify, which uses its own models.
```

The other cases are `extraction.confidence` settings when confidence is off or a
decision model scores it, and `summarization` settings when summarization is off and no
override turns it on. An outcome that runs the document again under another profile
isn't checked.

Every save is checked, not only a save that changes the routing table, because
turning policy rule validation off is what makes such a routing rule stop
matching. The web UI shows the warnings with the confirmation that the
configuration was saved, `idp-cli config-upload` prints them in its `Warnings:`
block on standard output, after any validation warnings (see
[config-upload](./idp-cli.md#config-upload)), and the SDK returns them in
`ConfigUploadResult.warnings`.

A **Create profile** copy is also accepted with a warning when the routing rules it
copies unchanged from the source profile do not pass the save checks (see
[Editing the table](#editing-the-table)). The warning names the source profile and the check
that failed:

```
The routing rules copied unchanged from 'source-profile' do not pass the save checks: ...
```

## Testing a table

**Test on a document** on the Routing Rules tab runs the Review Routing step's
table, as it is shown on the tab including unsaved changes, on a document that has
already been processed. A table that is off is tested as if it were on, so you can
try a table before you switch it on. A table at a hook point has no test.
Enter the document's key and choose **Test**. The result shows:

- the decision (**Held for review** or **No review: processing continues**). For
  a `run_from` outcome it is shown as the table's **Outcome** column shows it: the
  step, the profile, and the keys of the settings it overrides;
- the matched routing rule, or that the default outcome applied;
- the review queue, and why the Default queue would be used instead when the
  routing rule's queue is missing or disabled. A `run_from` outcome names no
  queue, as the document goes to none;
- the values of the inputs the table read;
- anything the table refers to that the document does not have (a class, a
  policy rule result).

A test reads the document's stored results and changes nothing: no review is
created and the document's status does not change. For a document whose latest
review was completed, the test also reads that review's `review_result` and
`review_reason`, as the run after the review reads them (see
[Routing on a review's result](#routing-on-a-reviews-result)). The answer is about the table
only. Whether a run reaches the table (Review Routing on, the Default queue
enabled, not a Test Studio document) is not part of the test. Testing is available
to Admins.

## DMN XML export and import

A routing table can be exported as a DMN decision table and imported from one, so
it can be reviewed or edited in a DMN modeler and kept in version control.

- **Web UI (Admins):** **More actions** on the Routing Rules tab has **Export DMN
  1.5**, **Export DMN 1.3** (the version Camunda Modeler opens) and **Import DMN**.
  An import asks before it replaces every routing rule in the table, and is saved
  only when you save the configuration.
- **CLI:** `idp-cli config-routing-export --config-file config.yaml --output
  routing.dmn [--dmn-version 1.3] [--table-id <id>]` and `idp-cli
  config-routing-import --dmn-file routing.dmn --output routing.yaml [--table-id
  <id>] [--config-file config.yaml]`. Both convert local files and call no AWS
  service; upload the result with `idp-cli config-upload`.
- **SDK:** `client.config.routing_to_dmn(config, table_id=None)` and
  `client.config.routing_from_dmn(xml, table_id=None, into=None)`.

A file holds one table. An export writes the Review Routing step's table, or the
table `--table-id` names. An import keeps the id in the file, or takes the one
`--table-id` gives. An upload replaces the profile's whole `routing` section, so
pass the profile's configuration with `--config-file` to keep its other tables:
the imported table replaces the one with its id, or is added. Without it, uploading a
table at a hook point leaves the profile no table at the Review Routing step, so the
built-in routing rules run there.

The file holds one decision with one decision table, hit policy `FIRST`. Each
input column is one input of this page written as a call (`reviewed`,
`field_value("Invoice:GrossTotal","any")`, `class_present("Bank-checks")`), and
each row is a routing rule. The table's stage and engine are attributes of the
decision table, with its label, order and `enabled: false` when it has them. The
outputs are `outcome` (`queue`, `no_review`, `run_from` or `override`), `queue`
(the queue id) and `reason` (the reason as written, with its placeholders), and an
export writes these three. A table with a `run_from` or an `override` action
has two more outputs, `start_at` and `profile`, which are empty for the other
outcomes. A table with an `override` action, or a `run_from` action that has
overrides, has a sixth output, `overrides`, with the overrides as a JSON object in
a string. It's empty for the other outcomes. A disabled routing rule is kept
in the file and marked. Exporting a table and importing the file gives the same
routing rules, in the same order. `max_consecutive_placements` is not part of the
table and is not in the file.

When the file names an engine, the table takes it. When it names none, as a file drawn
in a modeler does, the table it replaces keeps its engine.

An import accepts DMN 1.3, 1.4 and 1.5 files. A file whose outputs are `outcome`
and `queue` alone is accepted too, and its routing rules get no reason. An import
refuses, naming the construct:

- more than one decision, or a decision that depends on another decision or on a
  business knowledge model;
- decision logic that is not a decision table (a literal expression, a context,
  an invocation, a relation, a list, a function);
- a hit policy other than `FIRST`, or an aggregation;
- an input expression that is not one of the [inputs](#inputs);
- outputs other than `outcome`, `queue` and `reason` in that order, those three
  then `start_at` and `profile`, those five then `overrides`, or `outcome` and
  `queue` alone;
- an `outcome` other than `"queue"`, `"no_review"`, `"run_from"` and `"override"`,
  a `"run_from"` row with a queue or without the `start_at` and `profile` outputs,
  an `"override"` row with a queue, a start or a profile, or without the
  `overrides` output, and a `start_at`, `profile` or `overrides` on another
  outcome;
- an `overrides` entry that isn't a JSON object in a string;
- a cell that is not one of the [tests](#tests) of this page;
- a file with a DTD or an entity declaration, a file larger than 512 KB, or more
  routing rules than a table can hold.

Item definitions, input data, allowed-value lists, diagram information and other
vendors' attributes are ignored. The DMN reader is checked against the decision
tables of the DMN Technology Compatibility Kit that use the supported features.

## Engines

A routing table's `engine` says what evaluates it.

| `engine` | What evaluates the table |
|---|---|
| `builtin` (the default) | The Review Routing step itself, in Python |
| `kie` | The DMN engine, Apache KIE Drools DMN in a Java Lambda with SnapStart |

To use the DMN engine, set `engine: kie` on the table in the profile's YAML. The
Routing Rules tab keeps the value when you edit the table. The engine is part of
the stack whether or not `EnableWorkflows` is on, so no stack setting is needed. A
headless stack has no review queues and no engine. There, `idp-cli config-upload`
and the SDK refuse a table at a hook point that names `kie`, because a table there
stops a document it can't evaluate, and it would stop every document. In Asia
Pacific (New Zealand) and Asia Pacific (Taipei), where Lambda has no SnapStart, the
engine runs without it, so the first call after a quiet spell takes longer.

The two engines route a document alike. The DMN engine reads a value as `builtin`
does: a numeric text such as `"1500.75"` as its number, an ISO date-time as its
date, a decimal number as the digits the document wrote, and a value of another
type than the test's as no match. The
[tests](#tests), `any`, `all` and `count` mean the same on both. A test of the
table on a document (**Test on a document**) uses the table's engine, as a run
does.

With `kie`, the Review Routing step's Lambda calls the engine's Lambda once per
table it evaluates. When the engine can't answer for a moment, the table is tried
again first: the call to the engine's Lambda failed, or the Lambda's execution
environment did (the **Retried** column below). It is tried up to 5 more times,
waiting 10 seconds and then 2.5 times longer each time, about 11 minutes in all. The
document keeps its place among the documents being processed at the same time while
it waits:

- At the Review Routing step, the step raises `TransientError`, and the state
  machine runs it again.
- At `post_extraction`, the `PostExtractionRoutingStep` state is run again the same
  way.
- At the other hook points, the pipeline hooks dispatcher calls the table again
  itself, so the point's Lambda hooks don't run twice. It stops sooner when its own
  15-minute limit is near.

When the engine still can't answer after the last try, or answered with a refusal
or an error of its own, the table can't be evaluated:

- At the Review Routing step, the document goes to the Default queue with the
  reason `evaluation_error`, as for a table that can't be evaluated. On the run
  after a completed review, the document continues instead, so it isn't held for a
  second review because the table couldn't be read.
- At a hook point, the document ends as `FAILED`, because a table there fails
  closed (see [Tables at hook points](#tables-at-hook-points)).

A try that fails is logged with `cause=engine` and a `code`, and the
`RoutingEngineErrors` metric counts it, so one document whose engine was throttled
can count several times (see [Logs and metrics](#logs-and-metrics)):

| `code` | Meaning | Retried |
|---|---|---|
| `NOT_CONFIGURED` | The routing function has no engine to call (`IDP_DMN_ENGINE_FUNCTION` is not set) | No |
| `INVOKE_FAILED` | The call to the engine's Lambda failed | When the cause passes by itself: throttled, timed out, a dropped connection, or a function a stack update is still creating. Not for a missing permission, a KMS key Lambda can't use, or a request that is invalid or too large |
| `ENGINE_ERROR` | The engine's Lambda failed: an unhandled error, a timeout or out of memory | Only when its execution environment failed (an `errorType` starting `Runtime.`, such as a process that exited) |
| `MODEL_REFUSED`, `COMPILE_FAILED`, `BAD_REQUEST` | The engine refused the table | No |
| `EVALUATION_FAILED` | The engine compiled the table and did not evaluate it | No |

The engine's own alarms, on its Lambda's errors and throttles, notify the stack's
alerts topic.

## Limits

Checked when a profile is saved:

| Item | Limit |
|---|---|
| Routing tables per profile | 20, with unique ids |
| Enabled tables at the Review Routing step | 1 |
| Table id | As a routing rule id |
| Table label | 200 bytes |
| Routing rules per table | 100 |
| Conditions per routing rule | 8 |
| Routing rule id | 1 to 64 characters: lower-case letters, digits, `-`, `.`, `_`, starting with a letter or a digit |
| Label | 200 bytes |
| Path | 128 bytes |
| Test | 256 bytes |
| Actions per outcome | 1, of type `review_queue`, `run_from` or `override` |
| Overrides per `run_from` or `override` action | 20 |
| A model id in an override | 256 bytes |
| Reason, as written | 500 bytes |
| Placeholders in a reason | 10 |
| The `routing` section | 64 KB |
| A `hook_result` path | A `featureId` and one to four keys |
| A `hook_result` text value | 1 KB; a longer one has no value |

A table's `stage` is one of `post_ocr`, `post_classification`, `post_extraction`,
`post_rule_validation` and `after_policy_rule_validation`, its hit policy `FIRST`
and its engine `builtin` or `kie` (see [Engines](#engines)); other values are
refused. In Blueprint
mode the stage is `post_rule_validation` or `after_policy_rule_validation`. A
condition is refused on an input its table's stage doesn't have (see
[Inputs by stage](#inputs-by-stage)). A reason on an outcome that names no review
queue is refused, since nobody would read it. At a hook stage a `review_queue`
action is refused, and at the Review Routing step an `override` action. A
disabled table is checked like one that is on.

A `run_from` action is refused when:

- it names neither a profile nor overrides, or names the profile it is saved in;
- the profile doesn't exist, or is outside your configuration scope;
- the profile processes in the other mode, or has a preprocessing hook (a
  profile that selects Blueprint mode with no blueprint project linked processes in
  Pipeline mode, and so does the profile you save);
- `start_at` isn't `classification`, `extraction`, `assessment` or
  `policy_rule_validation`, or isn't a step of this profile's mode, or needs the
  output of a step that hasn't run by the table's stage;
- it names a queue.

Its `overrides` are refused when:

- a key isn't one of the [settings you can override](#overriding-settings-for-the-run);
- a key is a setting of a step before `start_at`;
- a value has the wrong type, or is out of range for its setting;
- a model reached end of life, or isn't one the stack offers for that setting;
- the run's profile is [hook-only](./lambda-hook-inference.md#hook-only-profiles)
  and a value would make it call a model without its hook;
- the action has more than 20 of them.

An `override` action is refused when it names a queue, a start step or a profile,
or no setting. Its `overrides` are refused as a `run_from` action's are, and when a
key is a setting of a step that has run by the table's stage (see
[Overriding settings in this run](#overriding-settings-in-this-run)).

A save checks a model against the model list of the stack's configuration schema,
the list the profile editor offers. On a stack whose schema has no list for the
setting, the save checks the form of the model id.

At the Review Routing step a `run_from` action needs the same conditions as a hold
(see [When a document is held](#when-a-document-is-held)). A document runs again at
most once per chain.

Applied when a document is placed, so that the review record stays small:

| Item | Limit |
|---|---|
| A reason, with its values filled in | 1000 bytes |
| One value in a reason | 200 bytes |
| A list value in a reason | Its first 5 values, then how many more there are |
| Failed policy rules recorded | The first 10, and the number of them in all |
| The explanation of a failed policy rule | 500 bytes |
| Page numbers of a failed policy rule | 10 |
| Input values recorded | 20, each cut to 200 bytes |

## Policy rule verdicts in routing rules

Policy rule validation gives each policy rule a verdict that routing can test:

| Verdict | The policy rule's recommendation |
|---|---|
| `pass` | Pass |
| `fail` | Fail |
| `not_found` | Information Not Found |
| `unknown` | anything else |

Two things to know before routing on them:

- **Verdicts come from a model's reading of the document and can differ between
  runs** of the same document. A routing rule such as
  "any failed policy rule → Compliance" can therefore hold a document in one run
  and not in the next. Test the table on several processed documents before
  relying on a single policy rule.
- **Custom recommendation labels read as `unknown`.** A configuration whose
  policy rule prompt asks for labels other than Pass, Fail and Information Not
  Found still works for the Policy Rule Validation Summary, and a routing rule
  sees `unknown` for those. `failed_policy_rule_count` counts `fail` only.

Policy rule validation must run for the profile for these inputs to have values:
it is on (`rule_validation.enabled: true`, in **Configuration → Processing Settings
→ Policy Rule Validation (Optional)**) and the profile has at least one policy.
When it does not run, `policy_rule_verdict` is empty and
`failed_policy_rule_count` is 0, and saving the profile gives a
[warning](#warnings) for each routing rule that reads one of them.

## The showcase preset

`config_library/unified/review-routing-showcase` is a ready-made configuration
that routes four sample documents of this repository to four queues: a lending
package with a bank check to **Specialist**, a bank statement that is meant to
show failed policy rules to **Compliance**, an invoice over 1000 to **Approvals**,
and a W-2 to **Default**. Each sample reaches its queue through a routing rule that
does not read a confidence score, which comes from a model and differs between
runs. Every routing rule of the preset carries a reason with placeholders, and one
tests for a class the document lacks (`class_present`). Its
[README](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/config_library/unified/review-routing-showcase/README.md)
lists the queues to create first and the commands to upload it.

**The scenario documents.** `samples/review-routing/` holds synthetic invoices with
one, two and three known problems: a vendor that is not on the approved list, a net
amount that does not add up, missing payment terms, and an invoice that names a
purchase order the document does not contain. Uploaded under the showcase profile,
each returns to review once for each problem that remains: the first routing rule
that matches places it and gives its reason, the reviewer corrects that problem and
completes the review, and Review Routing runs again on the corrected data. The
routing rules for problems a reviewer cannot correct (a missing class, a policy rule
that reads the page text) apply only before the first review. The preset's README
lists the routing rule, the queue and the correction of every round.

## Configuration reference

```yaml
hitl:
  enabled: true                      # Review Routing is on for this profile
  confidence_threshold: 0.8          # For a field with no threshold of its own
  route_missing_required_fields: true

routing:
  max_consecutive_placements: 3      # 1 to 10
  tables:                            # Up to 20, with unique ids
    - id: review-routing
      label: Review routing          # Optional; the id is shown without one
      enabled: true                  # An off table is kept and not evaluated
      stage: after_policy_rule_validation   # The Review Routing step; at most one enabled table here
      hit_policy: FIRST
      engine: builtin                # builtin | kie; see Engines
      rules:
        - id: approvals-high-value
          label: Invoices over 1000
          enabled: true
          conditions:                # All must hold
            - input: reviewed
              test: "false"
            - input: field_value
              path: "Invoice:GrossTotal"
              aggregate: any         # any | all | count, for inputs that are lists
              test: "> 1000"
          actions:                   # What happens to a matching document; [] = not reviewed
            - type: review_queue     # review_queue | run_from (override at a hook point)
              queue: approvals       # A review queue id
          reason: "Invoice total {field_value:Invoice:GrossTotal} is over {condition_2.value}. Check the total against the line items."
        - id: packages-without-a-check
          label: Lending package with no bank check
          enabled: true
          conditions:
            - input: reviewed
              test: "false"
            - input: class_present
              path: "Bank-checks"    # A document class of the profile
              test: "false"
          actions:
            - type: review_queue
              queue: specialist
          reason: "The package has no bank check. Ask the applicant for one."
        - id: rescan-with-a-larger-model
          label: Many confidence alerts
          enabled: true
          conditions:
            - input: confidence_alert_count
              test: "> 5"
          actions:
            - type: run_from         # End this run and run the document again
              start_at: extraction   # classification | extraction | assessment | policy_rule_validation
              profile: careful       # Another profile of the same processing mode
        - id: escalate-extraction
          label: Extract again with a larger model
          enabled: true
          conditions:
            - input: confidence_alert_count
              test: "> 0"
          actions:
            - type: run_from
              start_at: extraction
              overrides:             # Settings changed for the run that follows; up to 20
                extraction.model: us.anthropic.claude-sonnet-4-6
        - id: builtin-extraction-failed
          label: Failed extractions
          enabled: true
          conditions:
            - input: reviewed
              test: "false"
            - input: extraction_failed_count
              test: "> 0"
          actions:
            - type: review_queue
              queue: default
          reason: "Sections whose extraction failed: {extraction_failed_count}. They have no extracted values: enter them from the document."
        - id: builtin-confidence-alerts
          label: Confidence alerts
          enabled: true
          conditions:
            - input: reviewed
              test: "false"
            - input: confidence_alert_count
              test: "> 0"
          actions:
            - type: review_queue
              queue: default
          reason: "Fields below the confidence threshold: {confidence_alert_count}. Check the highlighted fields and correct them."
      default_outcome:
        actions: []                  # No review
        reason: ""                   # Used only when the default outcome names a review queue
    - id: ocr-quality                # A table at a hook point
      label: Poor scans
      stage: post_ocr                # post_ocr | post_classification | post_extraction | post_rule_validation
      order: 100                     # Among the point's hooks, lower first; 100 when not set
      hit_policy: FIRST
      engine: builtin
      rules:
        - id: poor-scan
          conditions:
            - input: hook_result     # A value an earlier hook returned
              path: ocr-scorer.ocr_quality   # featureId.key
              test: '"LOW"'
          actions:
            - type: run_from         # run_from or override at a hook point
              start_at: classification
              profile: careful
      default_outcome:
        actions: []                  # Nothing happens: the run goes on
    - id: long-documents
      stage: post_classification
      rules:
        - id: long
          conditions:
            - input: page_count
              test: "> 20"
          actions:
            - type: override         # Change later steps in this run; up to 20 settings
              overrides:
                extraction.model: us.anthropic.claude-sonnet-4-6
                summarization.enabled: false
      default_outcome:
        actions: []
```

A test is YAML text, so quote it: `"false"`, `"> 0"`, `'"Bank-checks"'` (a text
value keeps its own double quotes inside the YAML quotes). Quote a reason too: a
brace or a colon in it can be read as YAML syntax otherwise.

An outcome is always written as `actions`. A routing rule that holds an `outcome`
key, and a `default_outcome` that holds `kind` or `queue`, are refused when the
profile is saved, with the form to write instead.

## Logs and metrics

The Review Routing step is the `RoutingFunction` Lambda. Its log group is
`/<StackName>-PATTERNSTACK-<id>/lambda/RoutingFunction`: the name comes from the
nested pattern stack, so list on the `/<StackName>-PATTERNSTACK` prefix to find
it. At `LogLevel` `INFO` or `DEBUG` it writes one line per decision. The stack's
default `LogLevel` is `WARN`, which doesn't write these lines (see
[Monitoring](./monitoring.md#loglevel--what-warn-turns-off)). At `WARN`, the
`RoutingDecisions` metric counts decisions, and a document's decision is
`$.RoutingResult` in its Step Functions execution history.

```
event=routing_decision decision=hold reason=rule rule=approvals-high-value queue=approvals reason_source=admin
```

`reason` says why the step decided as it did:

| `reason` | Decision | Meaning |
|---|---|---|
| `rule` | `hold`, `continue` or `rerun` | A routing rule matched; `rule` names it |
| `default_outcome` | `hold`, `continue` or `rerun` | No routing rule matched |
| `test_studio` | `continue` | The document belongs to a Test Studio run |
| `no_review_store` | `continue` | The stack has no review queues (a headless deployment) |
| `hitl_off` | `continue` | Review Routing is off for the profile |
| `default_queue_off` | `continue` | The Default queue is missing or disabled |
| `review_skipped` | `continue` | The run follows a review that was skipped or removed |
| `review_rejected` | `rejected` | The run follows a rejected review |
| `unplanned_finalize` | `continue` | The run follows a completed review and carries no run plan |
| `placement_limit` | `continue` | The document reached **Maximum placements in a row** |
| `evaluation_error` | `hold` or `continue` | The table or the document's results could not be evaluated, or the table's engine could not answer |
| `rerun_unavailable` | `hold` | A `run_from` outcome named a profile or overrides the document can't run again with |
| `table_off` | `continue` | The profile's table at the Review Routing step is off |

A `rerun` line also names the step and the profile (`start_at=`, `profile=`). With
overrides it names their keys (`overrides=`), not their values.
A `run_from` outcome the step refuses is also logged at `WARNING`, as
`event=routing_rerun_refused` with the table, the rule, the step, the profile and the override keys.
The workflow tracker logs a routing record whose run wasn't queued as
`event=routing_rerun_not_run` with the reason, at `WARNING`.

A table that could not be evaluated is logged as `event=routing_evaluation_failed`
with the table and the error. When its engine could not answer, the line carries
`cause=engine`, `engine` and `code` (see [Engines](#engines)), and `error_hash`, a
digest of the engine's message, in place of the message: an engine's message can
quote a value the table read. Two lines with the same `error_hash` report the same
failure. `retry=true` says the step raised for the state machine to retry it, and
`retry=false` that the document went to the Default queue or continued.

A table at a hook point logs its decision in the same log group, with its stage and
table:

```
event=routing_decision stage=post_ocr table=ocr-quality decision=rerun reason=rule rule=poor-scan start_at=classification profile=careful
```

Its `reason` is `rule`, `default_outcome`, `test_studio`, or `no_table` when the
revision the document is processed with has no table on with that id. At
`post_extraction` one call evaluates every table there, and each table writes its
own line and counts its own decision. The call's answer, `$.RoutingResult` in the
execution, lists each table's decision under `tables`. When no table runs the
document again, the answer names no table. A table that
can't be evaluated logs `event=routing_table_evaluation_failed` with the kind of
error. When its engine couldn't answer, the line says `cause=engine` with the
engine and the reason, and `RoutingEngineErrors` counts it, as at the Review
Routing step. An engine that couldn't answer for a moment is tried again before the
document stops (see [Engines](#engines)), and a try that fails is logged and
counted. A table whose `run_from` the document can't follow logs
`event=routing_table_rerun_refused`, with the keys of its overrides. The document then ends as `FAILED`, with the reason
in a `routing_table_failed` processing issue, and the execution history names the
table and the reason. The pipeline hooks dispatcher
records the table's decision in the point's `$.HookResults` entry, with no value the
table read.

An `override` outcome logs `decision=continue` with the keys it set:

```
event=routing_decision stage=post_classification table=long-documents decision=continue reason=rule rule=long overrides=extraction.model
```

The point's `$.HookResults` entry lists the same keys (`override_keys`) and says
the document was updated. At `post_extraction`, `$.RoutingResult` lists them on the
table that set them, in `tables`, and the keys of all the tables at the top of the
answer. An override that doesn't apply logs
`event=routing_table_override_refused`, with its keys, and the document ends as
`FAILED`.

`reason_source` says where a held document's reason for the reviewer came from:
`admin` or `fallback`. The reason itself is never logged. A reason that could not
be filled in is logged as `event=routing_reason_render_failed` with the routing
rule's id and the kind of error.

| Metric | Meaning |
|---|---|
| `RoutingDecisions` (dimension `Decision`) | Decisions made, by decision: `hold`, `continue`, `rejected` or `rerun` |
| `RoutingDecisions` (dimensions `Decision`, `Stage`) | Decisions of tables at hook points, one per table evaluated, by decision (`continue` or `rerun`) and stage |
| `RoutingRerunRefused` | The workflow tracker could not queue the run a `run_from` outcome asked for, because the profile changed after the Review Routing step checked it, or the overrides don't apply. The document ends as `FAILED` |
| `RoutingRerunUnreadable` | The workflow tracker could not read the request a run left for a `run_from` outcome, so it queued nothing. The document ends as `FAILED` |
| `RoutingStaleReference` | A routing rule referred to something that could not be read for the document (a class the profile no longer has, a policy rule result when policy rule validation left no summary, a section result that could not be read). Each table counts the references its own conditions read |
| `RoutingPlacementLimit` | A document reached the placement limit and continued without another review |
| `RoutingReasonFallback` (dimension `Cause`) | A generated reason was used: `no_reason` when the routing rule has none, `render_error` when its reason could not be filled in |
| `RoutingEngineErrors` (dimensions `Engine`, `Code`) | A table's engine could not answer one try. The table was tried again, or, after the last try, the document went to the Default queue (or continued after a review) at the Review Routing step and stopped at a hook point. One document whose engine was throttled can count several times. `Code` says why (see [Engines](#engines)) |

The metrics are in the stack's own namespace; see [Monitoring](./monitoring.md#review-routing).
