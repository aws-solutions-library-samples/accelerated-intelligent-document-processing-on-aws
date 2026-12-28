---
title: "PII Anonymization"
description: "Experimental PII redaction as a preprocessing hook"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# PII Anonymization

:::caution[Experimental]
PII Anonymization is an **experimental, unproven** feature. Try it and tell us
what works and what's missing — but **validate the redacted output yourself** and
do not rely on it as your sole PII control. LLM-based detection is probabilistic;
missed PII is possible. See [Feedback](#feedback).
:::

**PII Anonymization** is a bundled [Extension Feature](../feature-platform.md)
that detects and redacts personally identifiable information (PII) from documents
**before** the accelerator's classification and extraction models see them — so
the processing pipeline (its prompts, logs, and stored extraction results)
operates only on de-identified content. Note the boundary precisely: the
redaction step itself sends each page to a Bedrock model to *detect* the PII,
so PII does transit that single detection call; what the feature prevents is
PII flowing through the rest of the pipeline and into its stored outputs. It
is the reference example of the
standalone **`preprocessing`**
[pipeline-hook point](../feature-platform.md#pipeline-hooks), which runs first
in the workflow (before the BDA/pipeline routing).

It integrates the detection/redaction library from the AWS Labs
**[pii-anonymizer](https://github.com/awslabs/pii-anonymizer)** project
(Apache-2.0). That code is *vendored* into this feature (copied, security-scanned,
and shipped as part of the accelerator) rather than deployed as a separate stack —
see the feature's `hook/vendor/PROVENANCE.md` and the `sync-pii-anonymizer` skill
for how it is kept in sync with upstream.

## Why use it

- **Unblocks GenAI adoption in regulated settings.** Healthcare, finance,
  insurance, and government teams that can't let raw PII reach a model can redact
  first, then extract from the de-identified copy.
- **De-identified datasets as a deliverable** — safe for analytics, ML training,
  or third-party sharing.
- **Dual-track access** — process both an original and a redacted copy and scope
  each to different users via the existing configuration-profile RBAC.
- **Structure-preserving synthetic redaction** keeps downstream extraction
  accuracy intact (unlike a plain blackout).

## How it works

1. A document is uploaded under a configuration profile that carries a `preprocessing`
   hook (created by the **Config Pairing** wizard).
2. The preprocessing hook runs first. It detects and redacts PII, then writes a
   **de-identified copy** into the Input bucket **beside the original with a
   `(REDACTED)` marker** in its name (e.g. `report(REDACTED).pdf`), tagged with S3
   metadata pointing at a **companion** configuration profile. When the original
   carries [document attributes](../document-attributes.md#where-attributes-appear),
   the copy carries the same attributes, as a sidecar beside the copy, or as
   inline metadata when a sidecar cannot be used (the copy's key is not printable
   ASCII, or the sidecar cannot be written) and the set fits there. Inline metadata
   cannot hold a value's leading, trailing or repeated whitespace, so on that route
   such a value arrives with its whitespace collapsed. This is best-effort: a set
   that fits neither is dropped, and the Redaction Report shows both (see below).
3. That upload re-triggers processing: the redacted copy is processed under the
   companion profile (which has preprocessing switched off, so it is not
   redacted again). If the hook does run on a copy, it recognises the copy by
   metadata it wrote on it and skips it, so there is no loop. A file name does not
   exempt a document: an upload named `report(REDACTED).pdf` under the initiating
   profile is redacted like any other, and its copy is named
   `report(REDACTED)(REDACTED).pdf`.
4. Depending on the **mode**, the original is either deleted or also processed.

⚠️ **Document attributes are not redacted.** They are identifiers the producer
attaches at upload (an account id, a claim number), not document content, so the
redacted copy's results carry them unchanged, including in the mode that deletes
the original. Where the redacted copy is the de-identified deliverable, do not put
personal data in attributes.

### Modes

| Mode | Original document | Redacted copy | When to use |
|------|-------------------|---------------|-------------|
| **Redact copy and stop** | **Deleted** (S3, every version, + tracking) so it no longer appears | Processed | PII must never reach the model, and the original should not be retained |
| **Redact copy and continue** | Processed normally | Processed | You need two result sets; scope each to different users |
| **Tokenize and restore** | Processed once, as tokens; restored results written at the end | None | No original content may reach a model, and the real values are needed in the results. See [Tokenize and restore mode](#tokenize-and-restore-mode) |

### Formats

PDFs are **redacted PDF-in / PDF-out**: every PDF goes through the image path
(pages rasterized, PII boxed/replaced, flattened) so the redacted copy is a real
PDF with **no leaked text layer**. Images (JPG/PNG/TIFF/BMP/WEBP), TXT, and CSV
are also supported. Office formats (DOCX/XLSX/XLS) are processed but lower-fidelity;
audio is out of scope in v1.

**A document in any other format cannot be redacted**, and what happens to it
depends on the mode. In **Redact copy and stop** the document fails with a message
naming its extension and the supported types, so it is not processed unredacted, and
the original is kept rather than deleted. In **Redact copy and continue** the original
is processed as that mode always does, no redacted copy is made, and the hook's log
records a warning. Legacy binary Word (`.doc`) cannot be redacted either; re-save it
as `.docx`. The stop-mode failure relies on the hook's **On error** setting being
`fail`, which the Config Pairing wizard and the shipped preset both set for that mode.

The input bucket is versioned, so deleting the original purges every version and
delete marker of its key: the un-redacted upload is not kept as a noncurrent version
until the bucket's lifecycle rule expires it. If that purge fails (for example because a
customised role lacks `s3:DeleteObjectVersion` on the input bucket), the WorkflowTracker
function's log records the error and the original's versions remain.

## Tokenize and restore mode

**Tokenize and restore** is a third mode, for deployments where original document
content and PII must not reach a generative model at all. It differs from the two
redaction modes in three ways:

- **Detection runs after OCR and needs no LLM.** PII is detected in the Textract
  output with Amazon Comprehend, regex patterns, or both, and an LLM is used only if
  you select it. No page image is sent to any model by default.
- **Values are replaced by tokens, not synthetic values.** Each value becomes a
  token such as `[PII_NAME_0001]`, and the token-to-value mapping is kept in a vault.
- **One pass produces two results.** Only the tokenized content goes through the
  pipeline. At the end, a restored copy of each section's extraction result is
  written with the original values put back. Summaries, reporting tables, chat and
  the review screens keep the tokens.

The demo below builds a tokenize profile with the Config Pairing wizard, then
reviews a tokenized document, first as tokens and then with real values
(about two minutes):

https://github.com/user-attachments/assets/5a960ce9-ec3d-4cdf-a452-ca84321c8618

### What runs where

| Hook point | What the tokenizer does |
|---|---|
| `preprocessing` | Refuses the document if it cannot be protected: Blueprint mode, an OCR backend other than Textract, or a profile whose `preprocessing`, `ocr.postHook` or `postprocessing` entry does not run the tokenizer with `onError: fail`, or one where another `ocr.postHook` entry sorts ahead of the tokenizer (hooks run by `order`, then `featureId`) and would read untokenized text, or one where a routing table at `post_ocr` with a lower `order` than the tokenizer's can run the document again. The refusal stops the document only when the `preprocessing` entry itself declares `onError: fail`; with any other value it is logged and the document goes on, which is why the profile must set it. |
| `postOcr` (`ocr.postHook`) | Detects PII on every page, replaces each value with its token in all four OCR artifacts (`result.json`, `textConfidence.json`, `pageData.json`, `rawText.json`), and replaces the page image (see below). It then checks every artifact for each detected value and fails the document if one survives. The confidence scores in `textConfidence.json` are numbers the tokenizer writes itself, so that check reads its text column and not the scores: a detected value such as `93` does not fail the page because another line's score is `93.0`. A detection can cover only part of a number; that part becomes the token in the page text, so models read, for example, `9061.[PII_PIN_0001]`, and restoring the extraction result puts the original digits back. An address or phone number Amazon Comprehend reports inside a number is not tokenized at all (see **Addresses Comprehend reports in numbers** and **Phone numbers Comprehend reports in amounts** below). If tokenizing fails, the document's page artifacts, with the versions this run wrote, are deleted from the Output bucket (see **When tokenizing fails** below). |
| `postprocessing` | Writes a restored copy of each section's `result.json` to the extension's restricted bucket. A section with no extraction result is skipped, logged and listed as `skippedSections` in the hook's output. |

All three are registered with `onError: fail`, so a tokenizer failure stops the
document instead of letting it continue. If the hook dispatcher itself times out or
fails at one of these points, the document fails as well (see
[pipeline hooks](../feature-platform.md#pipeline-hooks)).

A [routing table at `post_ocr`](../review-routing.md#tables-at-hook-points) runs
among the `ocr.postHook` hooks. If it can run the document again, give it the
tokenizer's `order` or a higher one: 100, unless you set the tokenizer's. A table that
ran first would send untokenized OCR output to the next run, so saving such a profile
is refused, and the `preprocessing` check refuses its documents. Both read the
profile's current settings. A document pinned to an older revision runs that
revision's tables, so after you add the tokenizer to a profile, process documents with
its latest revision.

**When tokenizing fails.** The OCR step writes each page's artifacts (the four
files above and the page image) to the host's Output bucket before the tokenizer
runs. When `postOcr` fails for any reason it can catch (a residual value, a detector
or S3 error, a refused setting), the tokenizer deletes every artifact under the
document's `pages/` path in the Output bucket, tokenized pages included, with every
version of it this run wrote, and then fails the document, so no untokenized page
artifact stays there. For a page the tokenizer had not yet rewritten, the versions
an earlier run of the same document wrote, which that run's manifest keeps for
`download_version`, are left as they are; a page it rewrote had its earlier versions
deleted by the rewrite, as on a run that succeeds. When the document passed to the hook
cannot be read, its pages are found from the document id in the reference the host
passed; its start time is unknown then, so every version and delete marker under its
`pages/` path is deleted, an earlier run's included. The cleanup lists the document's
pages once and deletes them a thousand objects per call. The tokenizer also stops 90
seconds before its Lambda timeout, so a document too large to finish in time is
cleaned up instead of being left by the timeout. Only the document's own page
artifacts, `<input key>/pages/<page id>/<file>`, are deleted: a document uploaded
beneath its key (`<input key>/pages/<name>`) keeps its outputs, which sit deeper
under the same path.

Nothing is kept for a retry because none is needed: reprocessing the document from
the beginning (or with `resume`, which starts it there) runs OCR and the tokenizer
again from the uploaded file, and starting it at a later step is refused because its
pages have no text (the reprocess check answers `OUTPUT_MISSING`, "the document has no page
text and images; start at the beginning"). The original page images of pages already protected stay in the
extension's restricted bucket until `TokenizeRetentionDays`, as they do for a document
that succeeds. Two failures happen outside the tokenizer and leave the artifacts in
place: the hook dispatcher failing to invoke it at all, and the tokenizer's process
ending before it can run its cleanup (out of memory, for instance). The document fails
in both cases.

### Tokens

- **One token per value per upload.** The same value gets the same token on every
  page and in every section of one uploaded file. Comparison ignores case,
  whitespace and punctuation, so `Alex`, `ALEX` and `alex` share a token, and so do
  `Jane Smith`, `JANE  SMITH` and `Jane-Smith`. Treating a hyphen as a space also
  merges hyphenated surnames that really are different from the spaced form.
- **A value detected on one page is replaced on every page.** Tokenization runs in
  two passes, so a spelling another page's detection missed is still replaced.
- **Token equality is value equality.** A rule can confirm that the name on a proof
  matches the name in a letter by comparing tokens, without seeing either name.
- **Addresses are split into components.** An address becomes separate street,
  city, state and ZIP tokens (`[PII_ADDRESS_0001], [PII_CITY_0001], [PII_STATE_0001]
  [PII_ZIP_0001]`), so a schema that extracts those as separate fields can still
  fill and restore each one. A ZIP on a part of its own, and a two-letter state code
  just before it, are recognised as such. A part that is a city, a capitalised state
  code and a ZIP (`West Raymond NV 44735-6958`), or a city and state code just before a
  ZIP, becomes city, state and ZIP tokens even when the detector reports it apart from
  the street, as it does on a form that puts the street and the city on lines with
  other boxes between them. A detector can report each line of an
  address as an address of its own, as it does for a handwritten address read line
  by line. Such lines are joined into one address when they read as one: they sit on
  consecutive lines, and the last part (after the last comma or line break) is a ZIP,
  a state and ZIP, or a capitalised state code on its own. An address is complete
  once it ends in a ZIP or a state, and a line opening with a house number starts a
  new one, so two separate addresses on adjacent lines are kept apart. A line that is
  only a ZIP still continues an address that has none yet. A capitalised word at the
  end of a street, such as `NE` in `Main Street NE`, is not taken for a state, and an
  address never grows past six parts.
- **Models are told what a token is.** Each tokenized page's text opens with a
  one-line note saying a token stands for one real value and should be copied
  exactly. Without it, a model treats a token as redacted data and leaves the
  field empty.
- **Bounding boxes still work.** The token replaces the value's first word in the
  OCR geometry, so a field holding a token is placed where the value was.

### Restoring values

Restoring replaces each token in the section's extraction result with the spelling
seen on the page the field was extracted from, or the first spelling seen if that
page is not known. A token a model returned without its brackets is restored too.
Anything that still looks like part of a token, such as a token split across two
fields or a number that is not in the vault, is left as it is and listed in the
restored result's `detokenization` block with its field path. Nothing is guessed.

The restored results are written to
`detokenized/<document>/sections/<section>/result.json` in the extension's
restricted bucket, to which no role other than the extension's is granted access (an account principal with broad S3 read permissions, such as an administrator, can still read it). They are not
in the host's Output bucket, because the host scopes Output-bucket reads only for
callers whose `allowedConfigVersions` is set; for an unscoped caller, which is the
default, any Output-bucket key is readable by anyone holding a role.

### Page images

In both modes reviewers see the **tokenized page image**: the original page with each
tokenized value whited out and its token, such as `[PII_NAME_0001]`, drawn in its
place, and every Textract signature and layout figure blacked out, placed with the
OCR geometry. A value spanning several words gets one box. A word with no box of its
own is covered by its line's box, and a page with a tokenized word that has neither
is never drawn with it showing (see the end of this section). Signatures and figures are covered only
where Textract reports them, which needs the `SIGNATURES` and `LAYOUT` OCR features.
The Config Pairing wizard turns them on in both modes, and they add Textract's
per-page charge for those features; a profile written by hand without them leaves
signatures and figures uncovered on the image reviewers see, in either mode. What differs is what models receive:

| `image_mode` | What models receive | What reviewers see |
|---|---|---|
| `text_only` (default) | A plain placeholder image. No page pixels reach any model. | The tokenized page image, written beside the page image as `review-image.jpg` and named on the page as its review image. |
| `masked` | The tokenized page image. | The same image. |

In `text_only` mode the review images reach the review screens through the
document the hook hands back to the pipeline. The pipeline accepts that document
only up to 5 MB, so for a larger one the tokenizer still writes every
`review-image.jpg` but does not record them on the pages: reviewers then see the
placeholder, and the hook's result carries `reviewImagesNotRecorded` with the
reason, which its Lambda also logs as a warning.

A page holding a tokenized word Textract gave no bounding box cannot be fully
covered. In `masked` mode the hook refuses that document, because models would
read the uncovered word. In `text_only` mode it writes no review image for that
page, so reviewers see the placeholder, and the hook's result lists the page under
`reviewImagesSkipped`.

⚠️ **Anything the tokenized image does not cover is visible.** That includes a value
no detection method found, text inside a figure Textract did not report, and
content OCR did not read, such as handwriting Textract missed or a stamp. In
`masked` mode models see it; in `text_only` mode models do not, but reviewers
without permission to see real values do. Use `text_only` when no page pixels may
reach a model.

The original page images are kept in the restricted bucket under
`originals/<document>/pages/<page>/image.jpg`. Uninstalling the extension keeps that
bucket, and its lifecycle rule goes on expiring every object after the retention
period.

The host's Output bucket is versioned, so the tokenizer also deletes the earlier
versions of every artifact and image it rewrites. Otherwise the originals would
stay as noncurrent versions for the bucket's whole retention period.

⚠️ **Reprocessing a tokenized document removes its earlier runs' pages from its
version history.** [Document Versions](../document-versions.md) pins the S3 version
of every output object in a per-run manifest, and the web UI shows a past run by
those pinned versions. The deletion above also removes the versions that earlier
runs pin, so after a reprocess that runs OCR again the version view of an earlier
run can no longer show
its page images or OCR text; the page viewer says so in place of each page image. The
current results are unaffected. The tokenizer keeps this behaviour on purpose: keeping
those versions would conflict with keeping no untokenized original, for example when a
later run finds a value an earlier run missed
([issue #2869](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2869)).

### Settings

The tokenizer reads its settings from the `args` of its `ocr.postHook` entry:

| Key | Values | Default |
|---|---|---|
| `detection_methods` | Comma list of `comprehend`, `regex`, `llm` | `comprehend,regex` |
| `comprehend_entity_types` | Comma list of Comprehend PII entity types, or `default` | `default`: every type except `DATE_TIME` |
| `comprehend_min_score` | Number from 0 to 1 | `0.5` |
| `language_code` | `en` or `es` (the languages Comprehend PII detection supports) | `en` |
| `builtin_patterns` | Comma list of `email`, `us_phone`, `us_ssn`, `card_number` (Luhn-checked), `dob_labelled`; or `all` or `none` | `all` |
| `custom_patterns` | JSON list of `{"name", "pattern", "entityType"}`; a named group `value` limits the token to that group | none; requires `regex` in `detection_methods`, and is refused otherwise |
| `llm_model_id` | Bedrock model id, required when `llm` is selected | none |
| `image_mode` | `text_only` or `masked` | `text_only` |
| `detect_on_parsed_text` | `true` or `false` | `false` |
| `detect_on_confidence_text` | `true` or `false` | `false` |
| `match_misread_names` | `true` or `false` | `false` |

**Dates.** Statement and transaction dates are not tokenized by default, so date
extraction, date rules and date-based classification keep working. Dates of birth
are tokenized by the `dob_labelled` pattern, which matches a date after a label
such as `DOB`, `Date of birth` or `Born`. Add `DATE_TIME` to
`comprehend_entity_types` to tokenize every date.

**Custom patterns** are checked before they are used: a pattern that does not
compile, matches the empty string, nests a quantifier inside a quantified group, or
takes too long on adversarial test input is refused, and the document fails with
the reason. At run time each pattern has a time limit per page, and exceeding it
fails the document rather than hanging the hook.

**A value no selected method detects is not tokenized.** Add a custom pattern for
an identifier format the other methods miss.

**Addresses Comprehend reports in numbers.** Comprehend reads a form's text out of
its layout, and on a W-2 it reports many numbers as addresses: box numbers (`12`,
`14`), box 12 amounts (`8500`), state ID numbers (`786-41-049`) and the dollars or
cents of an amount (the `93` of `9061.93`). Tokenized, they replace values the
extraction model needs, and their tokens sit beside the real ones, so a field can be
filled from the wrong token. An `ADDRESS` from Comprehend is therefore dropped, not
tokenized, when it holds no letter at all and is not a whole US ZIP or ZIP+4 code.
Every address with a letter in it (a street, a city and state, a Canadian postal
code, `PO Box 12`) and every whole ZIP is tokenized as before, and nothing other
methods detect is affected. On the sample W-2s in `samples/w2/` this drops every such
span and leaves every employee and employer street, city and ZIP tokenized.
A postal code written with digits only that is not a US ZIP (a four-digit code, for
instance), or a house number on a line of its own, is not tokenized when Comprehend
reports it as an address by itself; the street, city and state beside it still are.
Add a custom pattern if your documents carry such values and they must be tokenized.

**Names Comprehend reports as addresses.** On a W-2, Comprehend also reports the
employee's and employer's names as addresses (`April Hensley`, `Mitchell`,
`Richardson-Brown PLC`), so they were tokenized as `[PII_ADDRESS_0001]` and the
extraction model often read the name as an address. An `ADDRESS` from Comprehend is
typed `NAME` when it has no digit, no street type or unit word (`Road`, `Circles`,
`Suite`, `Apt`, `PO Box`), no two-letter state code in capitals, does not end in a US
state name, and has no address around it: no state code or ZIP on one of the three
lines after it, and no street line (a house number, then a street type or unit word)
on one of the three lines before it. It is still tokenized; only the token's type
changes. With `comprehend_entity_types` set to a list without `NAME`, it keeps the
`ADDRESS` type. A city on its own line with its state below it, or below its street, stays an
address. On the sample W-2s in `samples/w2/` (cached Textract and Comprehend output)
every employee name is now a `NAME` token (5 of 20 before), and one city whose state
is more than three lines away became a `NAME` token too.

**Phone numbers Comprehend reports in amounts.** Comprehend also reports pieces of a
form's amounts as phone numbers (the `48` of `109979.48`, the `8178` of `8178.06`).
A `PHONE` from Comprehend is dropped when it has fewer than seven digits, or when it
is an amount or part of one (a number written with cents or thousands commas).
Every other phone number is tokenized as before, including one with dashes, dots,
brackets, a country code or an extension, and a slice of a longer number that is not
an amount, such as an unspaced phone number.

**Detecting on more than one rendering of the page.** By default the detectors
read the page's Textract lines, one line per line. That rendering breaks a table row
apart, so a name in a table cell can end up split over lines with other cells
between them, and Comprehend's result depends on the surrounding text: it can miss a
name in that shape that it finds whole when the row stays together. Two settings
send the detectors the same page in another shape as well, and tokenize every value
either finds:

- `detect_on_parsed_text` reads the page's `result.json` text, Textract's markdown,
  where a table row stays on one line.
- `detect_on_confidence_text` reads the page's `textConfidence.json`, one table row
  per Textract line.

Handwriting markers (`(HANDWRITING)`) are removed from that text before detection,
so a detected value never carries one. A multi-word name found this way is also
tokenized line by line where whole lines hold its words in order, so the line-based
artifacts lose it too. A line that holds anything besides those words is left alone.
Each setting adds one detector call per page.

The markdown joins consecutive lines into one paragraph, so an address printed on
several lines reads there as one run with no comma or line break, and two street
lines one above the other read as one address. An address found this way that spans
several Textract lines is tokenized as those lines, each split into street, city,
state and ZIP as the line-based detection splits them, and never as one token for
the whole run.

**Handwriting misreads.** OCR misreads handwriting ("Vacentine" for "Valentine"),
and a detector does not flag the misspelling as a name even when it found the right
spelling elsewhere. With `match_misread_names: true`, a word Textract typed as
handwriting is tokenized when it has at least six letters, starts with the same
letter as a word of a name already detected in the document, and is one edit from
it (two for a word of nine letters or more). It gets its own token, so restoring it
returns the spelling OCR read. Printed words are never matched this way.

**One-character values are not tokenized.** A detector can return a single letter,
such as the `S` of `U.S.`, and its pattern would match every standalone letter on
the page. A value needs at least two letters or digits.

### Retention

The stack parameter `TokenizeRetentionDays` (default 30) sets how long the vault,
the original page images and the restored results are kept. One value applies to
all three so none outlives the others, for data written after its last change:
changing it re-times the bucket's existing originals and restored results at once,
while vault items keep the expiry they were written with, so a document tokenized
before a raise still loses its vault on the old date. The vault has no point-in-time recovery, so
expired values cannot be restored from a backup. The original uploaded file stays
in the Input bucket under the host's own retention.

Set it longer than the longest time a document waits in human review or may be
reprocessed. After it the real values cannot be restored: a document reprocessed
later keeps the tokens in its restored results, still completes, and the hook logs an
error naming it.

### Setting up a profile

The **Config Pairing** wizard builds it: choose a base profile and the mode **Tokenize
and restore**, the detection methods, the page-image mode and any custom patterns. When
the methods include **LLM**, the wizard also asks for the detection model and writes it
as the tokenizer's `llm_model_id` argument, which the tokenizer requires for that method.
It creates one non-active profile, `<base>__pii_tokens`, with no companion. The wizard
checks custom patterns as you type: invalid JSON, a missing name, an over-long pattern
or a nested quantifier blocks saving, and a pattern the browser cannot compile is only a
warning, because the tokenizer's regex engine accepts syntax JavaScript does not. The
tokenizer checks every pattern again, with timing probes, when a document is processed. It warns about what it overrides in the base: Blueprint mode, another OCR backend,
another feature's `preprocessing` or `postprocessing` hook. Other post-OCR hooks are kept
and run after the tokenizer, so they see tokens only.

A profile runs one mode: its `preprocessing` section holds a single hook, which in this
mode is the tokenizer. To build the profile by hand instead, it needs the entries below.

A tokenize-mode profile needs three hook entries, each with the tokenizer
function's ARN (the feature stack's `PiiTokenizerFunctionArn` output),
`featureId: pii-anonymizer` and `onError: fail`. The `preprocessing` check recognises
an entry by its ARN, so the redaction hook's entry does not count even though it
carries the same `featureId`:

```yaml
preprocessing:
  enabled: true
  arn: <PiiTokenizerFunctionArn>
  featureId: pii-anonymizer
  onError: fail
ocr:
  backend: textract
  postHook:
    - arn: <PiiTokenizerFunctionArn>
      featureId: pii-anonymizer
      onError: fail
      args:
        - { key: detection_methods, value: "comprehend,regex" }
        - { key: image_mode, value: text_only }
postprocessing:
  enabled: true
  arn: <PiiTokenizerFunctionArn>
  featureId: pii-anonymizer
  onError: fail
value_protection:
  enabled: true
  arn: <PiiTokenizerFunctionArn>
  featureId: pii-anonymizer
```

The profile must use Pipeline mode (`use_bda: false`) and the Textract OCR backend.
In `text_only` mode, remove `{DOCUMENT_IMAGE}` from the classification, extraction
and confidence prompts and set classification `modality.images: false`: the models
would receive only the placeholder image, which costs tokens and tells them nothing.
The Config Pairing wizard sets the classification half and warns about the prompts.

### Reviewing with real values

The review screens read the host's results, so by default every reviewer sees tokens
and the protected page image. A reviewer in the
[`PiiRevealer`](../rbac.md#piirevealer-real-values-in-place-of-pii-tokens) group, who
also holds a review role, gets a **Show real values** toggle in the section editor on
any section that holds a token:

- **The fields show the real values,** with the spelling from the page the field was
  extracted from, and the page pane shows the **original page images** (for at most 200 pages; the view says how many more have none).
- **Edits are converted back to tokens.** An edit made in this view is sent to the
  tokenizer, which returns the vault's token for a value it already holds or mints a new
  one, and only the token is written into the section. A correction that changes only case, spacing or separators keeps the value's token and is the spelling restored from then on. If the conversion fails for a reason a retry can fix (the call was throttled or failed), the edits stay in the view and **Apply edits** can be pressed again; if it cannot succeed (retention passed, nothing is stored, value protection is not set up, or a value the view cannot turn back into a token), the view closes and says the edits were not applied. That happens when you choose
  **Apply edits** or turn the view off. The draft that is saved, and autosaved, never
  holds a real value. An edit to a field that held no token is applied as typed. An
  edited field that holds text around tokens becomes one new token as a whole, because
  text typed beside a restored value may itself be personal data.
- **Rows holding tokens cannot be added or removed in this view.** The edits are then
  not applied, and the editor says so. Add or remove rows with real values turned off.
- **Every opening is recorded** in the extension's `RevealAuditTable`, with the
  document, the reviewer's Cognito `sub`, the action and counts (pages and the distinct tokens a reveal asked for), and no values. Records
  are kept for a year.
- **After the retention period** the toggle shows a warning instead of values, and edits not yet applied in the view are refused with the same warning rather than saved as tokens nothing can restore.
- **The JSON tab is read-only** while real values are shown.

The toggle needs the profile's `value_protection` section to name the tokenizer. The
`preprocessing` check does not require it, because leaving it out withholds real values
rather than exposing them: without it, turning the toggle on says real values are not
set up for the profile, withdraws the toggle, and reviewers see tokens only. A document
with no stored real values at all (past retention with every record removed, or never
stored) shows a "not available" warning; the two cases cannot be told apart once the
records are gone.

```yaml
value_protection:
  enabled: true
  arn: <PiiTokenizerFunctionArn>
  featureId: pii-anonymizer
```

### Limits

- **Evaluation compares tokens with your baseline.** A baseline holding real values
  does not match the tokenized results; compare against the restored results
  instead.
- **The original file is kept in the Input bucket**, where host operations that read
  the Input bucket can reach it.
- **A document is tokenized in one invocation** of the tokenizer function, which has
  870 seconds and 2 GB, of which the last 90 seconds are kept for removing the page
  artifacts of a document that fails (see **When tokenizing fails**). Its time grows
  with the number of pages and with the number of distinct PII values, because every
  page is checked against every value found in the document; with `onError: fail`, a
  document that runs out of either fails. No supported
  page count has been measured yet, so try the mode on your longest documents first.

## Use cases

- **De-identified extraction** — redact-and-stop so extraction runs only on
  synthetic data; the real document is not retained by the pipeline.
- **Two-tier review** — redact-and-continue, granting a small privileged group
  the original's configuration profile and everyone else only the redacted companion.
- **Safe data products** — export the redacted copies and (optionally) the
  extraction results as a shareable, de-identified dataset.

## Enabling it — the Config Pairing wizard

Install the feature from **Extensions → Browse catalog**, then open its page. The
**Config Pairing** tab is the primary way to turn redaction on. The steps below are for
the two redaction modes; for **Tokenize and restore**, which builds a single profile with
no companion, see [Setting up a profile](#setting-up-a-profile).

1. Pick one of your **existing** configuration profiles as the base (your real
   extraction settings are preserved).
2. Choose a mode, a PII-detection model (Claude Haiku is the default — dense
   forms like W2s need a large output budget; Nova Lite is cheaper but can
   truncate and fail closed), a redaction style, and whether to store the PII
   mapping (see below). The models are offered through the inference profile of
   the stack's Region: `eu.` in an EU Region, `ca.` for Nova Lite in Canada, and
   `us.` elsewhere. The `pii-anonymizer` preset the feature installs is translated
   the same way when it is applied.
3. Click **Save config pair**. The wizard creates two **non-active** profiles:
   - `<base>__pii_stop` or `<base>__pii_go` — the *initiating* profile, carrying
     the generic preprocessing hook with its args.
   - `<base>__pii_target` — the *companion*, which processes the redacted copy.
     Its preprocessing is switched off explicitly, since a profile that leaves the
     section out inherits the `default` profile's.

   Both start as a copy of the base's configuration. If the base
   cannot be read, the wizard shows the error and saves nothing. If the host
   saves a profile but warns that part of its configuration will not take
   effect (for example a routing rule that can never match), the wizard lists
   those warnings under the created pair.
4. Click **Activate** to make the initiating profile active. Activation does not
   reach every document; see [Which documents are redacted](#which-documents-are-redacted).

The preprocessing step is **generic** — a Lambda ARN plus key/value args — so the
`preprocessing` section in **View/Edit Configuration** works for any preprocessing
job, not just PII. This feature's settings (mode, model, redaction, companion,
store_mapping) live in that hook's `args`.

⚠️ **A hook-only base profile does not cover this feature's model calls.** In both
redaction modes the detection pass calls Amazon Bedrock directly with the
PII-detection model, without going through the profile's `LambdaHook`, while a
profile derived from a hook-only base still reports itself as hook-only. When the
chosen base is hook-only, the wizard shows a warning before you save and lists it
again with the saved profiles. Where IAM denies Bedrock to the extension, detection
fails: under **Redact copy and stop** (`onError: fail`) every document processed
under the profile fails, and under **Redact copy and continue** the original is
processed with no redacted copy written. A tokenize profile is warned about only
when its detection methods include **LLM**: the tokenizer then calls Bedrock directly
with the chosen model, and because its hooks run with `onError: fail`, a denied call
fails every document processed under the profile. Comprehend and regex call no model.
See
[the hook-only profile rules](../lambda-hook-inference.md#features-turned-off-while-the-active-profile-is-hook-only).

### Which documents are redacted

⚠️ **Redaction follows the profile a document is processed under, not the active
profile.** The preprocessing hook belongs to the initiating profile, so a document is
redacted only when it resolves to that profile. Activating it sets only the fallback,
the profile a document gets when nothing else chooses one. Each of these chooses a
profile ahead of the active one, and a document it routes to any other profile is
**not redacted**:

- its upload names a profile, for example with the profile selector in **Upload
  Documents** or `--config-profile` in the CLI;
- a [prefix mapping](../configuration-profiles.md#prefix-mappings-assigning-a-profile-by-where-a-document-lands)
  governs its key;
- an [attribute mapping](../configuration-profiles.md#attribute-mappings-assigning-a-profile-by-a-document-attribute)
  matches its attributes;
- a Test Studio run submits it under the profile the run selects; or
- it is [reprocessed](../configuration-profiles.md#reprocessing) under another
  profile.

A route that chooses the initiating profile runs the redaction hook, subject to the
[supported formats](#formats). So to redact everything that lands under a prefix, point
that prefix's mapping at the initiating profile rather than relying on activation.

**A reprocess request that names no profile keeps a document on its own profile.**
Such a request, from the SDK, `idp-cli reprocess` without `--config-profile`, or the
MCP `reprocess` tool, runs each document under the profile it was last processed
under, for every caller. So activating the initiating profile does not pull earlier
documents onto it: a document that ran under **another** profile is not redacted, or
in **Redact copy and stop** mode deleted, by such a reprocess. A document already on
the initiating profile keeps it and runs the hook again, even if the hook did not
redact it the first time (an unsupported [format](#formats), or a hook added in a
later revision), because the reprocess runs the profile's published revision, not the
one the document ran under. A document with no recorded profile is assigned one the
way a new upload is.

⚠️ **The Reprocess dialog always names a profile.** It preselects the first selected
document's profile, or the active profile when that one is not listed, or else the
first profile you may use, and applies the choice to **every** selected document. A
reprocess that names the initiating profile runs the hook, with the same effect as an
upload naming it. A named profile is also subject to any
[prefix mapping](../configuration-profiles.md#reprocessing) that governs the
document's key: under **Mapping wins**, a mapping that points at the initiating
profile moves the document onto it whatever the dialog shows. So when the initiating
profile is in Redact copy and stop mode, check the profile in the dialog and the
mappings for the documents' prefixes before you confirm, and do not reprocess
documents from several profiles in one selection. A reprocess from a later step does not run preprocessing, so it neither
redacts a document nor deletes one. A document's **Config source** shows which route chose its
profile.

## RBAC — how access works

Access follows the accelerator's existing **configuration-profile scoping**
(`allowedConfigVersions` per user, assigned in User Management):

- **Two-tier documents** — in *redact copy and continue* mode, the original is
  processed under the initiating profile and the redacted copy under
  `<base>__pii_target`. Grant privileged reviewers the initiating profile and
  everyone else `<base>__pii_target`. Users only see documents whose
  configuration profile is in their allowed set.
- **PII mapping (re-identification key)** — when synthetic redaction is used you
  can optionally store the original→synthetic value map. **It contains real PII.**
  It lives in a feature-owned, KMS-encrypted DynamoDB table — deliberately *not*
  in any host bucket, so the host's generic file-contents API can never serve it —
  and the only read path is the feature API's `GET /report/{docId}/mapping`
  route. That route applies the same configuration-profile scoping as every other
  consumer: a caller **restricted** to a set of Configuration Profiles gets the
  mapping only if the **original** document's profile is in that set, an Admin always
  passes, and — deliberately — so does a caller carrying **no** restriction at all,
  which is the default for a user with no User Management record. The exception is a
  host with `TenantIsolationMode=Strict`, or whose `TenantGrantSource` is `IdpClaim`
  or `Api`: there a non-Admin caller with no restriction is denied (see
  [Who grants a tenant](../multi-tenancy.md#who-grants-a-tenant)). Scoping is opt-in
  per user across the whole product and this route is not an exception to it; if the
  mapping should be reachable by fewer people than that, scope them. It **fails
  closed** where the scope cannot be *evaluated*: a lookup that errors for any reason
  denies (403) rather than being read as unrestricted. A document the caller's scope
  does not cover answers exactly as one that does not exist, so the route does not
  report which documents have a redaction record. The Redaction Report *list* is
  filtered by the same scoping, and audit rows carry only a stored-yes/no flag —
  never the mapping itself or its location. Off by default; enable per-pair with
  the wizard's "Store PII mapping" toggle.

## Redaction Report

The **Redaction Report** tab shows a metadata-only audit (no PII by default):
per-document PII count, mode, whether the original's document attributes reached
the redacted copy (**Attributes**: *Carried*; *Carried, trimmed* when a value's surrounding or
repeated whitespace was collapsed on the inline route; *Dropped*; or — when the original
had none or the row was recorded before this column existed), companion profile, redacted-copy location, and timestamp. In
*redact copy and stop* mode a *Dropped* copy is the only record left of the
document, so look up its attributes from the producer. When a mapping was stored, a **View mapping** action opens the
original→synthetic table — subject to the RBAC gate above.

## Cost and latency

Redaction adds a detection pass per page **before** processing. Because PDFs use
the image path, expect a Textract + vision pass per page; *redact copy and
continue* on scanned PDFs runs roughly the whole pipeline twice. Choose the
detection model deliberately (Haiku for dense forms, Nova Lite for lighter docs).

## Feedback

This feature is experimental and we want your input — accuracy gaps, missing
formats, and the use cases you need. Please open an issue on the accelerator's
GitHub repository:
**https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues**.
Upstream detection/redaction issues can also be raised at
[awslabs/pii-anonymizer](https://github.com/awslabs/pii-anonymizer).

## See also

- [Feature Platform](../feature-platform.md) — how extensions work.
- [Feature Platform → Pipeline hooks](../feature-platform.md#pipeline-hooks) —
  the generic `preprocessing` hook contract this feature builds on.
- [Feature Platform developer guide](../feature-platform-developer-guide.md).
- Upstream: [awslabs/pii-anonymizer](https://github.com/awslabs/pii-anonymizer).
