
---
title: "Quick Start"
description: "Cold-start configuration authoring for new deployments (chat widget + `idp-cli bootstrap`)"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Quick Start

**Quick Start** sets the application up for a new kind of document. It helps a
first-time user go from a plain-language description of their document type to a
working, active IDP configuration — entirely through
conversation, with no manual schema editing. It solves the "cold-start" problem:
a fresh deployment has no configuration tuned to *your* documents, and writing
one by hand means learning the [JSON-Schema document-class format](json-schema-migration.md)
first.

A conversational agent:

1. **Understands your document type** from a natural-language description (asking
   brief clarifying questions when needed).
2. **Reuses an existing template** when one fits — it searches the document
   classes already in your configuration profiles and adapts a close match rather
   than starting from scratch.
3. **Authors an extraction schema** and shows you the fields in readable form for
   review; you refine it in chat until it's right.
4. **Creates a configuration profile and makes it active**, so you can upload a
   document and start processing immediately — no trip to the Configuration page
   required. When the stack already has a profile in use, it asks before
   replacing it. It also chooses how files are split into documents, whether
   long tables need the advanced extraction engine, and whether each document
   is summarized, from what you've told it.

For the **highest-fidelity** result, you can attach your own example documents in
the chat; they run through [Discovery](discovery.md), which infers schemas from
the *real* documents instead of a prompt-only draft, and saves them into a new
configuration profile of their own.

Quick Start is available two ways:

- **Web UI** — a Quick Start chat you open from the side navigation, the Welcome
  page or the end of the guided tour (gated by the `EnableQuickStartWidget`
  parameter, default `true`).
- **CLI** — `idp-cli bootstrap`, for scripted or headless cold-start.

> **Related:** Quick Start handles *setup* (schema + config). For questions about
> your processed documents, analytics, errors, or the codebase, use the
> [Agent Companion Chat](agent-companion-chat.md). To infer a config directly from
> real documents, see [Discovery](discovery.md). To improve an existing config's
> accuracy/cost, see the [Auto Optimizer](extensions/auto-optimizer.md) extension on
> the Extensions page.




https://github.com/user-attachments/assets/7096c812-08be-4716-ad37-7ae4f3797fa7



---

## Web UI

Quick Start is for **Admins**: it creates, and can activate, a configuration profile,
which through Quick Start only an Admin may do (see [Role-based access control](rbac.md#permission-matrix)).
An Author may create a profile within their scope from the Configuration Profiles page instead.
Other roles are not offered it, and the chat routes refuse a Quick Start message
from them.

When `EnableQuickStartWidget=true` (the default), an Admin can open Quick Start from:

- **The side navigation** — the **Quick Start** button at the top, on every page.
- **The Welcome page** — new users land on a Welcome screen with a **Quick Start**
  button (alongside *Take the tour* and *Enter IDP Console*). It explains the
  three common starting points: no config yet → Quick Start; already have a config
  → Configuration › View/Edit Configuration; want to test a document → Upload
  Documents.
- **The guided tour** — its last step points at the Quick Start button, and
  **Finish** opens it.

Quick Start opens as a floating panel. Pinned to a right corner (where it opens) on a
window wide enough to leave a usable page beside it, it keeps that room, and the page
reflows beside the panel rather than under it; pinned to a left corner, or on a narrower
window, it floats over the page you are on, and can be moved, resized or minimized. **Minimize** keeps
the conversation and leaves a round launcher in the corner to reopen it; **Close**
ends the conversation.

![Quick Start panel with suggested starting prompts and a message box that accepts example documents](../images/quick-start-panel.png)

### A typical conversation

1. **Describe your document.** For example: *"I process bank statements and
   need the account number, statement period, closing balance, and every
   transaction."*
2. **Review the draft schema.** The agent checks for a matching template, drafts a
   document-class schema, and lists the fields for you to confirm or change.
   Refining is cheap — iterate freely ("add the issuing state", "make expiration a
   date", "remove the address").
3. **(Optional) Start from a bundled sample.** If a curated
   [sample document](web-ui.md#upload-documents) of the same type exists, the
   agent links it inline so you can open the real document as a reference.
4. **(Optional) Attach an example document.** Use the upload control in the chat to
   attach your own document(s): PDF, PNG, JPEG, TIFF or WebP files, or a zip of
   them. One document runs through single-document Discovery and several, or a
   zip, through multi-document Discovery, in the background; the agent
   summarizes the discovered document types when they're ready. A schema inferred
   from a real document is higher-fidelity than a prompt-only draft.

   Discovery saves what it finds into a **new** profile named
   `quickstart-<date>-<time>-<code>` (UTC, with a short random code), one per
   conversation; documents you attach later in the same conversation go into that
   same profile. On a stack that has no profile of its own yet — `default` is
   active, and the only other profiles are the stack-managed presets it was
   deployed with — it becomes active straight away. Otherwise the agent asks
   before making it the active profile, because the active profile is what every
   new document on the stack is processed with.

   While `default` is [hook-only](lambda-hook-inference.md#hook-only-profiles),
   attaching several files or a zip is refused, even when the active profile is
   not hook-only, because the new `quickstart-…` profile has nothing stored yet and
   so follows `default`. A single attached document is not refused when it starts.
5. **Save and choose processing options.** When you approve the schema, the agent
   saves it as a new configuration profile. For that profile it then decides three
   things from your description and any examples, and tells you in one sentence
   what it chose:

   | What the agent decides | Its choices | The setting it writes |
   |---|---|---|
   | How many documents a file holds | one (an invoice, a W-2, a statement) · several (a loan packet, a bundle of forms) · one per page (a stack of scanned receipts) | **Section splitting** under Classification › *Advanced - known document shape*: `disabled`, `llm_determined` or `page` |
   | Whether a document can hold a long table | yes (a bank statement, a transaction log, an invoice with pages of line items) · no | **Extraction mode** under Extraction: `advanced` or `simple` |
   | Whether to summarize each document | off unless you ask for summaries | **Enabled** under *Summarization (Optional)*: `true` or `false` |

   It asks one plain question only when it can't tell, such as *"Does each file
   hold one invoice, or can one file hold several documents?"* Simple extraction
   reads a document in one pass and can stop partway through a long list of rows.
   In the [v0.6.16 benchmarks](benchmarking/config-guidance.md#3-scaling-limits-by-document-size),
   advanced extraction kept every row through the largest tested table of 3,200
   rows, and was the cheaper mode from about 100 rows. Those figures were
   measured with Claude Sonnet 4.6, the benchmark's control model, not the
   shipped default. On short documents advanced extraction is slower and costs
   more, so Quick Start uses simple extraction for short documents and forms.
   If processed documents come out split wrongly or with rows missing, or you
   change your mind about summaries, tell Quick Start and it changes the setting.
   Then process the documents again. Other extraction settings, such as models
   and prompts, are not something Quick Start changes: they're under
   **Extraction** on the Configuration page.
6. **Activate.** The agent then **activates** the new profile and confirms it's
   ready. As with attached documents, it
   activates straight away only on a stack with no profile of its own yet;
   otherwise it names the profile in use and asks first. Quick Start does not
   activate `default` or a stack-managed profile; you activate those yourself from
   **Configuration › View/Edit Configuration**. Upload a document from
   **Upload Documents** in the side navigation and it's processed with your new
   configuration. The new profile takes its **Review Routing** setting from
   `default`, and a new stack has it on. A document the built-in routing rules
   hold, such as one with a field under its confidence threshold, then waits in
   the **Default** [review queue](review-queues.md) instead of completing. Review
   it there, or turn Review Routing off in the profile (see
   [The Review Routing switch](review-routing.md#the-review-routing-switch)).

The agent's own writes, processing options included, refuse `default` and
stack-managed profiles (presets the stack deployed, which a stack update replaces).
Documents you attach never reach an existing profile, because the panel always sends
them to the new one it named. The agent is instructed to add a class to another
existing profile only when you name that profile and ask it to; the refusal of
`default` and stack-managed profiles is what the code enforces.

You can review or switch configurations at any time from
**Configuration › View/Edit Configuration** (see
[Configuration Profiles](configuration-profiles.md)).

### In French (Canada) or Korean

Quick Start answers in the language the web UI is in (see
[Interface language](web-ui.md#interface-language)), and names screens, menu items,
settings and extensions as that language shows them. In French (Canada), for
example, it points to **Configuration › Afficher/modifier la configuration**, to
**Studio de test › Jeux de tests** for a generated test set, and to the
**Générateur de jeux de tests** extension. Where the UI still shows a label in English,
because its text is not yet in the message catalog or because an extension's catalog
entry has no name in that language, Quick Start uses the English label too. Names
that come from your work, such as profile, document class, field and sample names,
are kept as they are. If you ask it to use another
language, it does.

The panel sends the UI's language with each message. The agent uses it only when it
is exactly one of the languages the UI ships translated; any other value is treated
as English, and in English the agent's instructions are unchanged. The labels the
agent is given are read from the UI's own message catalogs and from the extension
catalog's translations when the release is built, so they match what the screens
show.

### Turning Quick Start off

Set `EnableQuickStartWidget=false` at deploy time to turn Quick Start off in the
web UI (for example, on a mature deployment where every user already has a tuned
configuration). The UI hides the side navigation button, the Welcome page's button
and its mention, the guided tour's last step, and the floating panel, and both chat
routes refuse a Quick Start message, so it cannot be reached by calling the API
directly either. `idp-cli bootstrap` does not go through the chat routes and still
works.

Quick Start is also off while the active configuration profile is hook-only
(`model_routing.require_lambda_hook: true`), because its agent calls Bedrock
directly and cannot use a LambdaHook. The UI hides it in the same places, and both
chat routes refuse a Quick Start message with a reply saying the active profile is
hook-only. Activating a profile that is not hook-only brings it back. `idp-cli
bootstrap --model-lambda-hook-arn` still works, since it sends its model calls to
the hook. See [Hook-only profiles](lambda-hook-inference.md#hook-only-profiles).

---

## CLI: `idp-cli bootstrap`

`idp-cli bootstrap` is the scriptable, headless equivalent. It authors a
document-class schema from your prompt (reusing a catalog match when one fits),
creates a configuration profile, and — when the optional document generator is
available — generates a small labeled synthetic **test set** attached to that
profile.

```bash
idp-cli bootstrap \
    --prompt "Invoices with vendor name, invoice number, date, and total amount" \
    --stack-name my-idp-stack
```

On success it prints the created configuration profile, the resolution tier
(`catalog_adapt` when it adapted a template, `pure_llm` when authored from
scratch), any catalog match, and — if the generator is installed — the test set id
and document count.

### Local mode (no save)

Omit `--stack-name` to author and **print** the schema as JSON without touching any
stack — useful for previewing what the agent would create before committing:

```bash
idp-cli bootstrap --prompt "Bank statements with account holder and transactions"
```

### Options

| Option | Description |
|--------|-------------|
| `--prompt`, `-p` | **(required)** Natural-language description of the document type. |
| `--stack-name` | Target CloudFormation stack. **Omit for local mode** (print schema, no save). |
| `--class-name` | Document class name to use as the schema `$id` / document type. |
| `--field-hint` | A field the schema must include. Repeatable: `--field-hint X --field-hint Y`. |
| `--config-profile` (alias: `--config-version`) | Existing configuration profile whose classes are searched for a template to adapt. Nothing is written to it. |
| `--target-profile` (alias: `--target-version`) | Configuration profile to create, or to add the class to (default: `bootstrap-<class>`). `default` and stack-managed profiles are refused. |
| `--count`, `-c` | Number of synthetic documents to generate (default: `3`). |
| `--threshold` | Generation quality threshold, 1–10 (default: `7`). |
| `--augment` | Apply scan/fax-style image augmentation to generated documents. |
| `--model-id` | Bedrock model id override for schema authoring / generation. |
| `--region` | AWS region (optional). |

> **Note:** Unlike the web UI, `idp-cli bootstrap` does not activate the created
> profile. Activate it from **Configuration › View/Edit Configuration** in the UI,
> or with the SDK, when you're ready to process documents with it.

---

## Synthetic document generation (optional)

Beyond authoring a config, Quick Start can generate a small **labeled synthetic
test set** — realistic sample documents plus ground-truth `result.json` — so you
can evaluate the configuration before you have real documents.

This capability is **optional and degrades gracefully**: schema authoring, config
creation, and activation always work. Only document generation requires the
generator, which is provided by the **Test Set Generator** extension. When it isn't
installed, the CLI and agent tell you so and continue without a test set — you can
upload your own documents instead.

- **In a deployed stack**, install the **Test Set Generator** extension from the
  **Extensions** page (Feature Platform). The Quick Start agent discovers it at
  runtime and offers generation only when it's present.
- **Locally**, `pip install -e "lib/idp_common_pkg[synthesis]"` installs what
  schema authoring and config and test-set creation need, but not the generator.
  Local document generation also needs the separate `seed-data` package, which the
  library does not install because it needs a numpy and a Pillow that conflict with
  the library's pins (the extension installs it in its own container). When it is
  missing, the CLI and the agent say so and suggest `pip install seed-data`.

Generation is slow (minutes) and costs money — roughly a few dollars and several
minutes per document at the default quality threshold, more at higher thresholds
— so the agent always confirms with a cost/time estimate before starting.

---

## How schema resolution works

1. **Catalog match.** Your existing configuration profiles' document classes are
   indexed and an LLM picks the single best match for your description (only when
   its confidence clears a threshold). A match seeds the authored schema; no match
   just means authoring from scratch.
2. **Authoring.** The schema is authored from your prompt (plus any `--field-hint`
   fields and the seed), producing a JSON-Schema document class in the standard
   IDP format.
3. **Configuration profile.** The new class is merged into the target profile (creating it
   if needed; default name `bootstrap-<class>`), replacing any class with the same
   id. `default` and stack-managed profiles are refused as targets. In the UI, the
   agent then activates the profile.
4. **(Optional) Test set.** If the generator is available, N documents are
   generated, their field names validated against the schema (extras pruned), and
   the packet is registered as a [test set](creating-custom-test-sets.md) named for
   the configuration profile.

---

## Requirements

- **Bedrock model access.** Schema authoring and catalog matching use a Claude
  model on Amazon Bedrock; request access before use (see
  [AWS Service Requirements](../README.md)).
- **Synthetic generation** additionally requires the Test Set Generator extension
  (deployed stack) or, locally, the separate `seed-data` package alongside
  `idp_common[synthesis]`, as above.
