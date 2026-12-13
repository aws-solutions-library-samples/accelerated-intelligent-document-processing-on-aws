---
title: "PII Anonymization"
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

## Use cases

- **De-identified extraction** — redact-and-stop so extraction runs only on
  synthetic data; the real document is not retained by the pipeline.
- **Two-tier review** — redact-and-continue, granting a small privileged group
  the original's configuration profile and everyone else only the redacted companion.
- **Safe data products** — export the redacted copies and (optionally) the
  extraction results as a shareable, de-identified dataset.

## Enabling it — the Config Pairing wizard

Install the feature from **Extensions → Browse catalog**, then open its page. The
**Config Pairing** tab is the primary way to turn redaction on:

1. Pick one of your **existing** configuration profiles as the base (your real
   extraction settings are preserved).
2. Choose a mode, a PII-detection model (Claude Haiku is the default — dense
   forms like W2s need a large output budget; Nova Lite is cheaper but can
   truncate and fail closed), a redaction style, and whether to store the PII
   mapping (see below). The models are offered through the inference profile of
   the stack's Region: `eu.` in an EU Region, `ca.` for Nova Lite in Canada, and
   `us.` elsewhere. The `pii-anonymizer` preset the feature installs is translated
   the same way when it is applied.
3. Click **Create config pair**. The wizard creates two **non-active** profiles:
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
  which is the default for a user with no User Management record. Scoping is opt-in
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
