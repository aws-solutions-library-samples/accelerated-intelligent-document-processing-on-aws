---
title: "Configuration and Customization"
description: "Configuration and customization options"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Configuration and Customization

The GenAIIDP solution provides multiple configuration approaches to customize document processing behavior to suit your specific needs.

> **📝 Note:** Starting with version 0.3.21, document class definitions use **JSON Schema** format instead of the legacy custom format. See [json-schema-migration.md](json-schema-migration.md) for migration details and format comparison. Legacy configurations are automatically migrated on first use.

## Pattern Configuration via Web UI

The web interface allows real-time configuration updates without stack redeployment:

- **Document Classes**: Define and modify document categories and their descriptions (using JSON Schema format). Choose from **35+ pre-built standard classes** (Invoice, Receipt, W-2, Bank Statement, etc.) or create custom classes from scratch.
- **Extraction Attributes**: Configure fields to extract for each document class (defined as JSON Schema properties)
- **Few Shot Examples**: Upload and configure example documents to improve accuracy (pipeline mode only — Blueprint mode does not run the LLM classification and extraction calls they feed)
- **Model Selection**: Choose between available Bedrock models for classification and extraction
  > **💡 Cost Attribution Tip:** You can replace standard model IDs with [Bedrock Application Inference Profile](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-profiles-create.html) ARNs to enable cost-allocation tagging (e.g., for MAP migration tracking). This is a configuration-only change — no code modifications required. See [Cost Attribution with Application Inference Profiles](./cost-calculator.md#cost-attribution-with-bedrock-application-inference-profiles) for step-by-step instructions.
  > **🤖 OpenAI GPT-6 Astra:** `us.openai.gpt-6-astra` (US regions) and `global.openai.gpt-6-astra` (every region, and cheaper) are selectable for OCR, classification, extraction — **including agentic extraction** — assessment, summarization, evaluation, and chat. Astra runs on the standard Converse API (**not** the bedrock-mantle path the GPT-5.x models use), has a 1.05M context window with automatic prompt caching, and is tuned via `reasoning_effort` (`none`/`low`/`medium`/`high`/`xhigh`/`max`) instead of temperature/top_p, which it rejects. It is **not** supported for Discovery or Policy Discovery. Note input above 272K tokens bills at roughly double the rate recorded in `pricing.yaml`. See [OpenAI Models](./openai-models.md#gpt-6-astra-converse) for the full support matrix and caveats.
  > **🤖 OpenAI GPT-5.x:** `openai.gpt-5.4`, `openai.gpt-5.5`, and the GPT-5.6 family (`openai.gpt-5.6-sol` / `-terra` / `-luna`) are selectable for OCR, classification, extraction, assessment, summarization, evaluation, and chat (US regions only), and are tuned via a `reasoning_effort` field instead of temperature/top_p. They are **not** supported for agentic extraction or Discovery. See [OpenAI GPT-5.x Models](./openai-models.md) for the full support matrix and caveats.
  > **🤖 xAI Grok:** `us.xai.grok-4.6` (US regions) and `global.xai.grok-4.6` (EU/APAC too, and cheaper) are selectable for OCR, classification, extraction — **including agentic extraction** — assessment, summarization, evaluation, chat, and the rule-validation/agent paths. Grok runs on the standard Converse API, is tuned via `reasoning_effort` (`none`/`low`/`medium`/`high`/`xhigh`) instead of temperature/top_p, and is **not** supported for Discovery or Policy Discovery. Flex/Priority tiers and prompt caching do **not** work despite being advertised. See [xAI Grok Models](./grok-models.md) for the full support matrix and caveats.
- **Prompt Engineering**: Customize system and task prompts for optimal results
- **OCR Features**: Configure Textract features (TABLES, FORMS, SIGNATURES, LAYOUT) for enhanced data capture
- **Evaluation Methods**: Set evaluation methods and thresholds for each attribute
- **Summarization**: Configure model, prompts, parameters, and enable/disable document summarization via the `enabled` property

### Configuration Profiles

The solution supports **multiple named configuration profiles**, enabling you to maintain independent configurations for A/B testing and environment separation — all without redeploying the stack. Each profile stores a complete, self-contained configuration, and every save of a profile records an immutable **revision**, so iterative prompt tuning happens inside one profile rather than across a series of new names. The active profile determines which configuration is used for new document processing.

**Configuration › View/Edit Configuration** opens the **Configuration Profiles** page,
which lists the profiles; each profile is edited on its own page, **Configuration:
<profile>** (see
[Managing Profiles via Web UI](configuration-profiles.md#managing-profiles-via-web-ui)).

Key capabilities:
- **Create, edit, and delete** configuration profiles with unique names and descriptions
- **Activate** any profile to make it the default for new processing, on the Configuration Profiles page
- **Compare** profiles side-by-side to see differences (exportable as CSV/JSON)
- **Revision history** — view, compare, label and restore earlier revisions of a profile; restoring is forward-only, so no save is ever lost
- **Track** which profile (and revision) was used for each processed document and test run
- **Select** a specific profile when uploading documents, running tests, or using the CLI (`--config-profile`, with `--config-revision` to pin a revision)

A pinned revision is filled from the current `default` profile exactly as the profile itself is: every setting the revision holds is used as saved (an empty one included), and a setting it lacks, such as one added by a later release, takes `default`'s value. The stored revision is not changed. See [Selecting a revision for processing or testing](configuration-profiles.md#selecting-a-revision-for-processing-or-testing).

#### Managed Configuration Profiles

The stack automatically deploys **managed configuration profiles** for each pre-deployed test set (`fake-w2`, `docsplit`, `ocr-benchmark`, `realkie-fcc-verified`), and three for comparing the processing modes on the lending package sample (`samples/lending_package.pdf`):

| Profile | Processing |
|---|---|
| `lending-package-pipeline` | Pipeline mode: Textract OCR, then classification and extraction with Bedrock models |
| `lending-package-bda` | Blueprint mode on Amazon Bedrock Data Automation |
| `lending-package-textract-insights` | Blueprint mode on [Amazon Textract Insights](./textract-insights.md), in the Regions it serves |

The three have the same classes as the `lending-package-sample` preset; only the mode differs. They are deployed in the commercial partition only: they name commercial model IDs, and Textract Insights is not offered in AWS GovCloud (US), whose stacks use the `lending-package-sample-govcloud` preset instead. Before processing with either Blueprint mode profile, an Admin chooses **Sync blueprints** on it, which creates its blueprint project; as with any stack-managed profile, only an Admin can write it. Until it is synced, a document processed with it runs in Pipeline mode instead, and its details record why. A stack update that changes the preset's classes marks these two profiles as needing sync, and the profile page then shows a warning until an Admin syncs again. Processing the same document under each profile shows how the modes differ in confidence, speed and cost; no ground truth ships for this sample, so compare the extracted values by eye or against results you have checked.

A test set turned off with its stack parameter (see [Choosing which test sets a stack deploys](test-studio.md#choosing-which-test-sets-a-stack-deploys)) has no managed profile loaded; the three lending profiles have no test set and are always loaded.

Managed profiles are marked with `managed: true` and have the following behavior:

- **Overwritten on stack updates** — always reflect the latest defaults shipped with the solution (each update that changes one is recorded as a new revision)
- **Save disabled** — the Save button is disabled and an info banner explains the config is stack-managed
- **Delete disabled** — managed profiles cannot be deleted in the UI or via the API
- **Editable copies** — use **Create profile** on the Configuration Profiles page to create a custom, editable copy
- **Not importable** — managed configs are stored separately (`config_library/managed_config/`) and do not appear in the configuration import browser
- **Test Studio integration** — when a test set is selected, the matching managed configuration profile is auto-selected

For comprehensive documentation, see [configuration-profiles.md](configuration-profiles.md).

### Configuration Management Features

- **Save Changes**: Save your current configuration changes. The button is **enabled only when you have unsaved changes** (comparing your edits against the last saved configuration); when it's disabled on a stack-managed profile, hovering it explains why. After a successful save, a confirmation banner **and** a brief success toast (top-right notification area) are shown. Less-frequent actions (Export, Save as default, Restore default (All), Save current edits as new profile, and BDA sync) are grouped under an **Actions** menu next to Save changes, on the profile's page. To create a new profile from an existing one's *saved* state, use **Create profile** on the Configuration Profiles page instead.
- **View**: The **View** drop-down in the profile page's header switches the editor between **Form View** (the default), **JSON View** and **YAML View**.
- **Unsaved Changes Indicator**: Individual fields with unsaved edits display an orange dot next to the field label, and an info banner with a "Discard changes" button appears when the configuration form has unsaved edits (shown on all profiles, including the stack-managed `default`).
- **Browser Navigation Guard**: The browser warns before leaving the page when unsaved configuration changes exist (on browser close/refresh, on navigation within the app and on the browser's Back button).
- **Save as Default**: Save the current profile's configuration as the new `default` baseline. The configuration it replaces is kept in `default`'s revision history. Stack upgrades also write to `default` (each as a new revision), so keep long-lived customizations in a custom profile rather than in `default`.
- **Restore Default (All)**: Reset the current profile's configuration back to the default values, replacing all customizations. The save is recorded as a revision, so the customizations can be restored from **Configuration revisions…**.
- **Refresh**: Reload the configuration from the server. Use this to sync your view with the latest saved configuration, discard unsaved local changes, or verify your configuration after external updates.
- **Export Configuration**: Download your current configuration to local files in JSON or YAML format with customizable filenames. Use this to backup configurations before upgrades or share configurations between environments.
- **Import Configuration** (**Import** on the Configuration Profiles page, Admin only): Create a **new profile** from a configuration file on your local machine OR from the Configuration Library:
  - **From Local File**: Upload configuration files from your computer in JSON or YAML format with automatic format detection and validation
  - **From Configuration Library**: Browse and import pre-configured document processing workflows from the solution's built-in configuration library
    - **Library Scope**: Shows the configurations under `config_library/unified/`, which cover both processing modes
    - **Dual Format Support**: Automatically detects and imports both `config.yaml` and `config.json` formats
    - **README Preview**: View markdown-formatted documentation before importing to understand configuration purpose and features
    - **Format Indicators**: Visual badges show file format (YAML/JSON) and README availability
    - **Library Contents**: Includes sample configurations like bank-statement-sample and rvl-cdip. The lending package preset (`lending-package-sample`) is not listed, because every stack already has it as the stack-managed `lending-package-pipeline`, `lending-package-bda` and `lending-package-textract-insights` profiles; to edit one, use **Create profile** on it
  - **Existing profiles are untouched**: the imported configuration becomes a new profile you name in the import dialog.

Configuration changes are validated and applied immediately; to roll back a save, restore an earlier revision from **Configuration revisions…**. See [web-ui.md](web-ui.md) for details on using the administration interface.

### Configuration Management via CLI

The IDP CLI provides command-line tools for configuration management:

- **`idp-cli config-create`**: Generate configuration templates from system defaults
- **`idp-cli config-validate`**: Validate configuration files against schemas
- **`idp-cli config-download`**: Download configuration from deployed stacks
- **`idp-cli config-upload`**: Upload configuration to deployed stacks

See [idp-cli.md](idp-cli.md#config-create) for complete command documentation.

## Custom Configuration Path

The solution now supports specifying a custom configuration file location via the `CustomConfigPath` CloudFormation parameter. This allows you to use your own configuration files stored in S3 instead of the default configuration library.

### Usage

When deploying the stack, you can specify a custom configuration file:

```yaml
CustomConfigPath: "s3://my-bucket/custom-config/config.yaml"
```

**Key Features:**
- **Override Default Configuration**: When specified, your custom configuration completely replaces the default pattern configuration
- **S3 URI Format**: Accepts standard S3 URI format (e.g., `s3://my-bucket/custom-config/config.yaml`)
- **Least-Privilege Security**: IAM permissions are conditionally granted only to the specific S3 bucket and object you specify
- **Both Processing Modes Supported**: Works whether the configuration selects Blueprint mode or pipeline mode (`use_aws_blueprints`)

**Security Benefits:**
- Eliminates wildcard S3 permissions (`arn:aws:s3:::*/*`)
- Conditional IAM access only when CustomConfigPath is specified
- Proper S3 URI to ARN conversion for least-privilege compliance
- Passes security scans with minimal required permissions

**Configuration File Requirements:**
- Must be valid YAML format
- Only needs to include `notes`, `classes`, and any settings that differ from system defaults (see "System Defaults and Configuration Inheritance" below)
- Follow the same structure as the configuration files in the `config_library` directory

Leave the `CustomConfigPath` parameter empty (default) to use the standard configuration library included with the solution.

## System Defaults and Configuration Inheritance

The GenAI IDP Accelerator uses a **system defaults** architecture where configurations inherit from pattern-specific default files. This means user configurations only need to specify differences from the defaults, making them simpler and more maintainable.

### How It Works

1. **System defaults** are loaded first from `lib/idp_common_pkg/idp_common/config/system_defaults/`:
   - `pattern-1.yaml` - Blueprint mode defaults
   - `pattern-2.yaml` - Pipeline mode defaults

   Which of the two is used comes from the caller's explicit pattern argument. Where
   that is omitted, the tools that auto-detect it (the SDK's config download, upload
   and validate, so `idp-cli config-download`, `config-upload` and `config-validate`,
   `deploy --custom-config`, and the `update_configuration` Lambda) read the top-level
   **`use_aws_blueprints`**
   flag: `pattern-1.yaml` when it is set, `pattern-2.yaml` otherwise. That is the same
   flag that routes the workflow at run time, so the defaults merged underneath a
   configuration match the branch it will actually take. In Blueprint mode,
   **`blueprint_service`** chooses the managed service the profile runs on:
   `bedrock-data-automation` (the default) or `textract-insights` (see
   [Amazon Textract Insights](./textract-insights.md)).

   > **Note**: `use_bda`, the flag's earlier name, is still accepted and is read as
   > `use_aws_blueprints`, with a deprecation warning. Existing configuration files
   > keep working unchanged.

2. **User configurations** are merged on top, overriding only the specified values

3. **Result**: A complete configuration with user customizations applied to system defaults

### Minimal Configuration Example

A user configuration only needs:

```yaml
notes: "My document processing configuration"

classes:
  - $schema: https://json-schema.org/draft/2020-12/schema
    $id: Invoice
    type: object
    x-aws-idp-document-type: Invoice
    description: "A billing document"
    properties:
      invoice_number:
        type: string
        description: "Unique invoice identifier"
```

All other settings (OCR, classification, extraction, assessment, evaluation, summarization, discovery, agents) are inherited from the pattern's system defaults.

### The system defaults are the canonical list of every setting

This page is organized by topic and covers the settings people ask about most — it is
**not** an exhaustive key reference, and a newly added option may not be described here
yet. The authoritative enumeration is the `system_defaults/` directory itself:

| file | covers |
|---|---|
| `base.yaml` | top-level keys shared by every pattern |
| `base-ocr.yaml` | OCR backends and image handling |
| `base-classification.yaml` | classification: strategy, the combined and split-then-classify calls, `document_shape`; its default prompts are files under `prompts/classification/` ([Default prompts](./classification.md#default-prompts)) |
| `base-extraction.yaml` | extraction, `agentic.*`, `forced_tool.*`, `structured_output.*`, `multi_instance_detection.*` |
| `base-confidence.yaml` | assessment / confidence |
| `base-routing.yaml` | Review Routing: the routing table and its built-in routing rules (see [Review Routing](./review-routing.md)) |
| `base-evaluation.yaml`, `base-summarization.yaml`, `base-discovery.yaml`, `base-agents.yaml`, `base-chat.yaml`, `base-geometry.yaml`, `base-rule-validation.yaml`, `base-rule-discovery.yaml`, `base-classes.yaml`, `base-notes.yaml` | the remaining stages |
| `pattern-1.yaml` / `pattern-2.yaml` | which of the above compose for Blueprint vs Pipeline mode |

Every key in those files carries its shipped default and an inline comment explaining
what it does, when to change it, and — where it has been measured — the evidence. Reading
them is the reliable way to find out what is tunable; they are also what the **Web UI
shows** for `Config#default`, so what you read there is what the UI presents.

For **measured** guidance on which settings are worth changing — including the ones added
most recently — see the [Configuration Guidance paper](./benchmarking/config-guidance.md).
Its §7 covers the current release's options with the A/B numbers behind each
recommendation, and states plainly where a setting was measured to buy nothing.

### Override Example

To override specific settings while keeping others at defaults:

```yaml
notes: "Configuration that classifies a whole packet in one call"

# Override just the classification granularity
classification:
  combined:
    granularity: packet

# Override confidence to use integrated mode
extraction:
  confidence:
    mode: integrated

classes:
  # ... your document classes
```

### A key the solution does not recognise is reported, not applied

A configuration key whose name no setting matches is **ignored on load**, at every
level of the file. The configuration is still accepted and the run still completes —
what changes is that the shipped default stays in force, which looks exactly like a
working configuration. A misspelled `enabled` leaves a guard on; a mis-nested
`fail_action` leaves the default `warn` in place, and the conclusion a reader draws
is that escalation does not work.

Every such key is therefore named, with the full path to where it was written:

```
IDPConfig: Ignoring unknown nested fields (not defined in model, so the shipped
default stays in force): extraction.validation.enabld (did you mean
extraction.validation.enabled?), ocr.dpi (did you mean ocr.image.dpi?)
```

Two places to look for it:

- **Before you upload.** `idp-cli config-validate --config-file <file>` lists them
  as warnings, with the path. This is the cheap moment — the file is in front of
  you. `idp-cli config-upload` prints the same warnings under a `Warnings:`
  heading and still stores the configuration, because an ignored key does not make
  it invalid; the SDK's `config.upload()` returns them in
  `ConfigUploadResult.warnings`. See [config-upload](./idp-cli.md#config-upload).
  `config-validate --strict` turns a **top-level** extra into a non-zero exit; a nested one is
  reported but does not fail, so adding this flag to a pipeline cannot break a
  configuration that passes today.
- **On load, in CloudWatch.** The same finding appears at `WARNING` from the Lambda
  that loaded the configuration. Search the log group for `Ignoring` after changing
  a configuration — that matches the unknown-key line and the deprecated-key one.

⚠️ **A key at the wrong nesting level is the trap worth knowing about**, because the
name itself is valid. `dpi` is a real setting, under `ocr.image`. Written as
`ocr.dpi` it is ignored — and so is any bad *value* you gave it, because the check
that would have rejected it lives with the real key:

```yaml
ocr:
  dpi: 300          # ignored: no such setting at this level
  image:
    dpi: 300        # this is the one that takes effect
```

That is why the message offers the path the key belongs at. Since `ocr.backend` and
`ocr.model_id` genuinely are one level up, this is an easy mistake to make and a hard
one to see afterwards.

The same works the other way round: write `ocr.image.backend`, one level too deep,
and the message points you back at `ocr.backend`.

**A "did you mean" appears only when there is one answer.** Some setting names are
used in several places — `enabled` exists at eight different places one level under
`extraction` — and in that case the key is still reported but no path is suggested,
because a guess would send you to edit something that was already correct.

**The warning is not an error.** An unrecognised key does not stop a configuration
from being accepted or a deployment from loading it, so upgrading cannot break a
stored configuration on this account. It also means the only signal is the warning:
after changing a setting, confirm the value you set is the value in effect rather
than inferring it from the absence of an error.

Two kinds of key are deliberately *not* reported, because nothing is being dropped:
free-form content whose names are yours to choose — your document `classes`, a
pipeline hook's `args` — and the pipeline-hook blocks, which keep whatever they are
given.

#### Pricing and Model Limits records

The **Pricing** and **View / Edit Model Limits** panels edit their own records
rather than part of the configuration document, so the paragraphs above describe
them too but the message names the record instead of the configuration:

```
ModelConfigLimitsConfig: Ignoring unknown nested fields (not defined in model, so
the shipped default stays in force): model_limits[0].max_input_tokenz (did you mean
model_limits[0].max_input_tokens?)
```

The list index is part of the path, so the line tells you which row to fix. Two
things worth knowing about these two records specifically:

- **A stray key at the top of the record is refused outright**, with a validation
  error rather than a warning, because these records recognise only their own small
  set of top-level keys. The warning above is for a key *inside* a row, which is
  where the silent drop was: a row's own settings were accepted permissively, so a
  misspelled `max_input_tokens` left the shipped context window for that model
  family in force while the save reported success.
- **A price belongs to a unit, not to the entry.** Writing `price` alongside `name`
  and `units` on a pricing entry is the mis-nesting equivalent of `ocr.dpi`: it is
  ignored, the shipped rate stays in force, and the cost figures carry on looking
  plausible. The warning names `pricing[<n>].price` and points at
  `pricing[].units[].price`.

As with the configuration document, the finding appears at `WARNING` in the log
group of whichever function loaded or saved the record — so search for `Ignoring`
after editing either panel.

### Benefits

- **Simpler configs** - Only specify what makes your use case unique
- **Maintainable** - System default updates automatically apply to all configs
- **Focused** - Easy to see what customizations are active
- **Version-safe** - Defaults evolve with the solution while custom overrides remain stable

### Configuration Library

The `config_library/` directory contains example configurations demonstrating this inheritance pattern. Each config contains:
- `notes:` - Description of the configuration
- `classes:` - Document class definitions (JSON Schema format)
- **Overrides** - Only settings that differ from system defaults

See the [config_library README](../config_library/README.md) for available configurations and usage examples.

### Model IDs a Region cannot call

A cross-Region inference profile can be called only from its geography's Regions, so
a configuration that names `eu.amazon.nova-2-lite-v1:0` for a stack in `us-east-1`
fails every call with `ValidationException: The provided model identifier is
invalid`. In a `us-` Region only `us.` and `us-gov.` profiles pass, in an `eu-`
Region only `eu.` profiles, and in a `ca-` Region only `us.` and `ca.` profiles.
`global.` profiles and unprefixed model IDs are never judged, and neither is any
Region outside those three families. This is the same rule that decides which
models a stack's picklists offer, so in a GovCloud Region (`us-gov-*`) a `us.`
profile is not refused, although GovCloud cannot call one.

- `idp-cli config-validate --region <region>` and `client.config.validate(region=...)`
  report such an ID as an error. Without a Region the check does not run.
- `idp-cli config-upload` and `client.config.upload()` run it against the Region the
  stack is found in, so the file is refused before it is stored.
- A save from the web UI, or any other save through the configuration API, is
  accepted and returns a warning naming the field, because a Save as copies a whole
  profile and refusing would block copying one that already holds such an ID.

Only the model fields the file or save itself sets are checked, not the defaults
it inherits.

### Retired and legacy Bedrock models

Bedrock retires model versions over time. A retired model is removed from the
model picklists (the enums in `patterns/unified/template.yaml` and
`template.yaml`) but **keeps** its `config_library/pricing.yaml` entry, so a cost
report covering documents processed while it was still selectable resolves the
right rate. Model IDs in a
configuration are plain strings, not a closed enum, so **a stored configuration
that still names a retired model keeps loading** — it just fails at invoke time
with:

```
ResourceNotFoundException: This model version has reached the end of its life.
```

The failing stage's model is named in the Lambda log line and by the Error
Analyzer agent's `fetch_pipeline_configuration` tool. Repoint the stage at a
current model to fix it.

Two failure shapes to distinguish:

- **End of life** — the model is gone for everyone, in every region, and no
  account can invoke it. It is removed from the picklists.
  `us.amazon.nova-premier-v1:0` (end of life 2026-09-14) and
  `us.anthropic.claude-3-5-haiku-20241022-v1:0` are examples. You can confirm the
  state yourself: `aws bedrock get-foundation-model --model-identifier
  amazon.nova-premier-v1:0` answers `ResourceNotFoundException` with the
  end-of-life message, while a live model returns its details.
- **Provider-legacy, account-scoped** — the model still exists and existing users
  can still invoke it, but access is withdrawn per account after inactivity:
  `ResourceNotFoundException: Access denied. This Model is marked by provider as
  Legacy and you have not been actively using the model in the last 30 days.`
  Such models stay selectable, because they work for accounts that have used
  them recently — if you hit this error, either pick a current model or request
  access again in the Bedrock console.

  `us.anthropic.claude-sonnet-4-5-20250929-v1:0` is the selectable model closest
  to this state: an AWS Health notice puts it in legacy from 2026-10-08 with end
  of life on 2027-04-08, which `list-foundation-models` had not yet reflected
  when this page was written. `us.anthropic.claude-opus-4-1-20250805-v1:0` is
  the model the API does report as `LEGACY` (end of life 2027-01-08), and it is
  no longer in any picklist here, so you will meet it only in a configuration
  stored before it was removed. Read the state yourself rather than from this
  page:

  ```bash
  aws bedrock list-foundation-models --by-provider anthropic \
    --query 'modelSummaries[].{id:modelId,lifecycle:modelLifecycle}'
  ```

  A legacy model also receives no further Service Quota increases, so it is a
  poor choice for new work even while it answers. The GovCloud lending preset
  uses the Claude Sonnet 5.5 and Haiku 5.5 inference profiles described in the
  [GovCloud Deployment Guide](./govcloud-deployment.md#models-in-the-govcloud-preset).

A model removed from the picklists keeps its `pricing.yaml` entry, so cost
reports covering documents processed while it was selectable still resolve the
right rate.

**`config-validate` catches some of them before you deploy.** `idp-cli
config-validate` and `idp-cli config-upload` (unless you pass `--no-validate`)
reject a configuration that pins an end-of-life model, naming the date and the
command that confirms it, rather than letting the failure appear part-way through a
document. ⚠️ **The check reads a fixed list of model fields, not every model field
in the configuration**, so read a clean run as covering those and nothing else:

| Checked | Not checked |
|---|---|
| `ocr.model_id` | `extraction.confidence.model` |
| the model of each call the **active** classification strategy makes (`classification.combined.llm.model`, or both `split_then_classify` calls) | `extraction.validation.escalation_model`, and the per-class `x-aws-idp-extraction-escalation-model` override |
| `extraction.model` | the evaluation, rule-validation, discovery and chat models |
| `summarization.model` | |

A model on the right-hand column is accepted and fails at inference. The confidence
model is the one worth checking by hand, since
[Extraction & Confidence](extraction-and-confidence.md) documents a specific id for
it. The list also still names `assessment.model`, which can never fire: the v0.5 →
v0.6 migration removes the whole `assessment` block before the check runs.

⚠️ **Only the CLI and SDK run this check.** `idp-cli config-validate`,
`idp-cli config-upload` and the SDK's equivalent operation call it; the stack's own
configuration loader does not. So a `CustomConfigPath` that pins a retired model
deploys cleanly and surfaces per document as a Bedrock `ValidationException`. Run
`idp-cli config-validate` against the file before you point a stack at it.

Loading a stored configuration that still names a retired model is unaffected — the
model fields are plain strings and nothing revalidates a stored config — so an
existing deployment does not break on upgrade; it keeps failing at inference exactly
as it already was, until you repoint the stage.

**Upgrading a stack that selected a removed model.** `KnowledgeBaseModelId` is a
CloudFormation parameter, so if your stack's current value is a model that this
release removed from `AllowedValues`, the stack update is rejected with
`Parameter value ... does not match AllowedValues` rather than proceeding. Pass a
current model for that parameter in the same update. A removed model named in
your stored *configuration* (rather than a stack parameter) does not block the
update; repoint that stage in the Configuration editor.

## Summarization Configuration

### Enable/Disable Summarization

Summarization can be controlled via the configuration file rather than CloudFormation stack parameters. This provides more flexibility and eliminates the need for stack redeployment when changing summarization behavior.

**Configuration-based Control (Recommended):**
```yaml
summarization:
  enabled: true  # Set to false to disable summarization
  model: us.anthropic.claude-sonnet-4-5-20250929-v1:0
  temperature: 0.0
  # ... other summarization settings
```

**Key Benefits:**
- **Runtime Control**: Enable/disable without stack redeployment
- **Cost Optimization**: Zero LLM costs when disabled (`enabled: false`)
- **Simplified Architecture**: No conditional logic in state machines
- **Backward Compatible**: Defaults to `enabled: true` when property is missing

**Behavior When Disabled:**
- Summarization lambda is still called (minimal overhead)
- Service immediately returns with logging: "Summarization is disabled in configuration"
- No LLM API calls or S3 operations are performed
- Document processing continues to completion

**When a summary cannot be produced:** if Bedrock refuses the prompt as too long
for the summarization model's input window, or Bedrock's content filter withholds
the model's reply, the document still completes, with its extraction results intact.
The affected summary (one section's, or the whole document's when it has no
sections) is replaced by a *Summary Unavailable* note saying which of the two
happened; the other sections are summarized normally. Any other summarization model
error fails the document.

**Note:** Prior to v0.4.0, this feature was controlled by the `IsSummarizationEnabled` CloudFormation parameter. The configuration-based approach provides runtime control without requiring stack redeployment.

## Confidence (Assessment) Configuration

As of **config format 0.6**, per-field **confidence** and **geometry** are **outputs of
extraction**, configured under `extraction.confidence.*` and
`extraction.geometry.*` — there is no top-level `assessment.{model, geometry_mode,
...}` block anymore. Human-in-the-loop review is configured under the top-level
`hitl.*` block. See [Extraction & Confidence](./extraction-and-confidence.md) for
the full reference. Production [review queues](./review-queues.md) are not part of
the configuration: Admins manage them in Review Studio › Review Management.

### Enable/Disable Confidence

Confidence is controlled via the configuration file rather than CloudFormation
stack parameters. This provides runtime control without stack redeployment.

**Configuration-based Control (Recommended):**
```yaml
extraction:
  confidence:
    enabled: true             # false disables confidence entirely (zero LLM cost)
    mode: separate            # off | separate (default) | integrated
    model: us.amazon.nova-lite-v1:0
    temperature: 0.0
    list_batch_size: 25       # rows per assessment batch for large lists
    # ... other confidence settings
```

**Confidence modes** (`extraction.confidence.mode`):
- **`separate`** *(default)* — on the Simple path, confidence runs as the standalone Assessment step; on the Advanced (agentic) path it runs inside each extraction shard and the standalone step auto-skips.
- **`integrated`** — a single extraction inference returns values **and** inline confidence together (works on **both** the simple and agentic paths); the standalone Assessment step auto-skips.
- **`off`** — no confidence scoring (equivalent to `enabled: false`); zero LLM cost.

**Behavior When Disabled** (`enabled: false` or `mode: off`):
- Assessment lambda is still called (minimal overhead)
- Service immediately returns with logging: "Assessment is disabled via configuration"
- No LLM API calls or S3 operations are performed
- Document processing continues to completion

**Note:** Prior to v0.4.0, this feature was controlled by the `IsAssessmentEnabled` CloudFormation parameter. The configuration-based approach provides runtime control without requiring stack redeployment.

### Large lists (`list_batch_size`)

For complex documents with large lists (bank statements with hundreds of
transactions, line-item tables), the standalone Assessment step **batches large
lists automatically**: it slices the largest list field into
`extraction.confidence.list_batch_size` chunks (default **25**), scores each chunk
sequentially, then reconciles so every list cell gets its own confidence and
bounding box. A bounded missing-row retry re-scores any dropped rows so coverage
reaches 100%. `list_batch_size` is a ceiling on a derived size: lower it if a chunk
under-enumerates, but raising it does not cut
inference count.

```yaml
extraction:
  confidence:
    enabled: true
    mode: separate
    list_batch_size: 25       # rows per assessment batch for large lists
```

> **Granular assessment is retired.** The former "granular assessment" service
> (parallel thread-pool fan-out with DynamoDB caching, formerly `assessment.granular`
> / `extraction.confidence.granular` with `max_workers` / `simple_batch_size` / etc.)
> has been **retired and deleted**. Large-list batching is its full replacement and
> `list_batch_size` is the one knob. Any leftover `granular.*` keys still validate
> but are ignored — no config edit required.

**For sections that can hold more than about 400 list rows**, prefer **Advanced
(agentic) extraction** — it shards both extraction and confidence assessment, and on
the v0.6.16 benchmark it returned every row where Simple mode returned part of an
800-row list on 7 of 13 runs at the shipped default. On statements whose OCR carries
tables (Textract `TABLES` or BDA) it was also the cheaper mode from 100 rows upward
([config-guidance §5.5](./benchmarking/config-guidance.md#55-recommendations-by-document-profile)).

### Classification confidence (`classification.combined.llm.confidence.*`)

Separate from the extraction confidence above, and **on by default** — so an
existing deployment that never set it starts paying for it on upgrade.

```yaml
classification:
  combined:
    llm:
      confidence:
        mode: topk          # topk (default) | verbalized | off
        top_k_candidates: 3 # total ranked candidates, including the chosen class
```

⚠️ **This block belongs to the call that assigns the class, so under
`classification.strategy: split_then_classify` it is a different one.** The split-then-classify
equivalent is `classification.split_then_classify.section_classification.llm.confidence`,
and the `combined` block above is not read at all — editing it under split-then-classify
changes nothing and raises no error. The splitting call has no confidence block,
because it assigns no class. See [Classification
Configuration](#classification-configuration).

`top_k_candidates` is the size of the whole ranked list **including** the class
the model chose, which must be first — so `3` means the chosen class plus two
alternatives. It accepts 2 to 10, and is reduced automatically to the number of
configured classes when that is smaller.

**Why `topk` is the shipped mode rather than `off` or `verbalized`.** A single
self-reported number is usually poorly calibrated: small models answer ~0.95
almost everywhere, which is worse than no score because it invites escalation on
noise. Ranking alternatives against each other is what puts pressure on the
number, so `topk` is the mode that produces something worth thresholding on.
`off` is the right setting for a deployment that will not act on the score — it
is the only one that saves the tokens. The measurement behind that choice is in
the [classification confidence
study](./benchmarking/studies/classification-confidence.md).

**What the score is per.** Not always per page:

| Configuration | One score per |
|---|---|
| `combined`, `granularity: page` | page |
| `combined`, `granularity: packet` | segment the call returns |
| `split_then_classify` | section |

Only the first case multiplies by page count.

⚠️ **At page granularity it costs output tokens on every page.** Unlike
extraction confidence, which is per *section*, that case scales with page count.
Measured at roughly **+17% of the classification step**, which is a small share
of a typical bill because classification is cheap relative to extraction — but on
a page-heavy corpus it is not free. Set `mode: off` to ask for no confidence.

See [Classification](./classification.md) for the full reference, including how the
score reaches the UI and what a `None` confidence means.

### v0.5 → v0.6 config migration

- **Confidence and geometry moved under `extraction.*`** in v0.6: the former top-level `assessment.*` confidence settings are now `extraction.confidence.*`, and `assessment.geometry_mode` / `assessment.ground_geometry_in_ocr` are now `extraction.geometry.mode`. HITL moved to the top-level `hitl.*` block.
- **Migrate-on-read handles old configs automatically** — pre-v0.6 configurations are migrated transparently when loaded; **no manual edit is required**.
- **Granular assessment is retired** and its config keys are a **no-op**. `extraction.confidence.granular` and the legacy `assessment.granular` are **dropped by the loader** — they are not validated against anything, so a typo inside them is not reported either. Nothing is lost by deleting them from a stored configuration.
- **`list_batch_size`** is the knob for large lists; for large documents, Advanced (agentic) extraction is recommended.

See [Granular Assessment Retirement](./migration-granular-retirement.md) for details.

For detailed information, see [Extraction & Confidence](extraction-and-confidence.md).

## Inbox Message Retention

The [Inbox](web-ui.md#inbox) keeps each user's messages for a limited time and up to
a per-user cap. Both are configuration settings under `hitl.notifications`, shown in
the Web UI configuration editor as **Inbox messages** inside the
**Review Routing (Optional)** section of **Processing Settings**:

```yaml
hitl:
  enabled: false            # does not affect the Inbox settings below
  notifications:
    retention_days: 30      # 1-365: days a message is kept before it is removed automatically
    max_per_user: 50        # 1-200: messages kept per user
```

| Key | Default | Range | Meaning |
|---|---|---|---|
| `hitl.notifications.retention_days` | 30 | 1–365 | Days an Inbox message is kept. DynamoDB TTL removes it afterwards, and an expired message is never listed or counted, even before TTL deletes it. |
| `hitl.notifications.max_per_user` | 50 | 1–200 | Messages kept per user. When a new message takes a user over the cap, expired messages are removed first, then the oldest read messages, and the oldest unread message only when every message is unread. |

How the settings apply:

- They are read from the **active** [configuration profile](configuration-profiles.md).
- They are cached for about 60 seconds, so a change can take up to a minute to reach
  every writer.
- They apply to messages written after the change. Existing messages keep the
  expiry they were written with, and the cap is enforced the next time a message is
  written for that user.
- They apply whether or not Review Routing (`hitl.enabled`) is on.
- If the configuration cannot be read, the defaults apply.

For how platform components post messages, see the
[notifications module README](../lib/idp_common_pkg/idp_common/notifications/README.md).

## Bulk Skip All Reviews Limit

[Bulk Skip All Reviews](human-review.md#skip-all-reviews-for-many-documents) runs at
once for up to `hitl.bulk_skip_sync_limit` documents, and as a background job (Home ›
Jobs) above it. It is shown in the configuration editor as **Bulk skip synchronous
limit** in the **Review Routing (Optional)** section of **Processing Settings**:

```yaml
hitl:
  bulk_skip_sync_limit: 50  # 1-100: documents a bulk Skip All Reviews runs at once
```

| Key | Default | Range | Meaning |
|---|---|---|---|
| `hitl.bulk_skip_sync_limit` | 50 | 1–100 | Documents a bulk Skip All Reviews request handles immediately. A stored value outside the range is clamped to it, never rejected, and no value can raise the immediate path above 100. |

Like the Inbox settings, it is read from the **active** configuration profile, cached
for about 60 seconds, applies whether or not Review Routing (`hitl.enabled`) is on,
and falls back to the default if the configuration cannot be read.

## Routing rules

[Review Routing](./review-routing.md) decides, after policy rule validation, whether
a processed document is reviewed and in which review queue. A profile configures it
in two places:

| Section | In the Web UI | Holds |
|---|---|---|
| `hitl` | **Processing Settings → Review Routing (Optional)** | The **Review Routing** switch (`hitl.enabled`), the confidence threshold and **Review missing required fields**, which the built-in routing rules read, and the Inbox and bulk-skip settings above |
| `routing` | The **Routing Rules** tab (Admins only) | The routing table: the routing rules, the default outcome and the placement limit |

In **Processing Settings** the sections follow the order of the pipeline:
**Policy Rule Validation (Optional)** comes after **Extraction**, then **Review
Routing (Optional)**, then **Summarization (Optional)**.

The switch is off in the system defaults. A newly created stack turns it on in the
profiles it creates, and a stack update keeps the value each profile has; see
[The Review Routing switch](./review-routing.md#the-review-routing-switch) for the
cases and for how to turn it off for unattended processing.

The `routing` section is versioned with the profile like every other section:

```yaml
routing:
  max_consecutive_placements: 3     # 1-10: placements in a row before a document continues
  tables:
    - id: review-routing
      rules:
        - id: builtin-confidence-alerts
          label: Confidence alerts
          conditions:
            - input: reviewed
              test: "false"
            - input: confidence_alert_count
              test: "> 0"
          actions:                  # What happens to a matching document; [] = not reviewed
            - type: review_queue    # The only action type
              queue: default        # A review queue id
          reason: "Fields below the confidence threshold: {confidence_alert_count}. Check the highlighted fields and correct them."
      default_outcome:
        actions: []
        reason: ""
```

| Key | Default | Meaning |
|---|---|---|
| `routing.tables` | one table with the built-in routing rules | The routing table. A profile has exactly one |
| `routing.tables[].rules` | `builtin-extraction-failed`, `builtin-confidence-alerts`, `builtin-missing-required` | Tried in order; the first enabled routing rule whose conditions all hold decides |
| `routing.tables[].rules[].actions` | — | What happens to a document the routing rule matches: one `review_queue` action naming a queue, or an empty list for no review |
| `routing.tables[].rules[].reason` | — | What the reviewer is told. `{placeholders}` take the document's values; without a reason one is generated |
| `routing.tables[].default_outcome` | `actions: []` (no review) | What a document that matches no routing rule gets: `actions` and a `reason`, as on a routing rule |
| `routing.max_consecutive_placements` | 3 | How many times in a row a document can be placed in a review queue (1–10) |

A profile without a `routing` section uses the defaults, which hold a document when
a section's extraction failed, or when it has a confidence alert or a missing
required field. The section is checked when a
profile is saved (limits, inputs, tests, field paths, policy rule ids, classes,
actions, reason placeholders, and the queues the routing rules name), and in the web
UI only an Admin's save may change it. A save that is accepted can still
return warnings, for a routing rule that reads a policy rule result in a profile
where policy rule validation does not run. The inputs, the test syntax, the reason
and its placeholders, the limits, the warnings and DMN XML export and import are
described in [Review Routing](./review-routing.md).

## Stack Parameters

Key parameters that can be configured during CloudFormation deployment:

### General Parameters
- `AdminEmail`: Administrator email for web UI access
- `AllowedSignUpEmailDomain`: Optional domain(s) allowed for web UI user signup
- `CognitoEmailSesIdentityArn` and `CognitoEmailFromAddress`: Optional Amazon SES identity (and From address) that the user pool sends invitation, verification and password-reset emails through instead of Cognito's default email and its low daily quota (default: empty, Cognito's email). See [Sending Cognito's emails through Amazon SES](./deployment.md#sending-cognitos-emails-through-amazon-ses)
- `MaxConcurrentWorkflows`: Control concurrent document processing (default: 100)
- `DataRetentionInDays`: Set retention period for documents and tracking records (default: 365 days)
- `ErrorThreshold`: Number of workflow errors that trigger alerts (default: 1)
- `ExecutionTimeThresholdMs`: Maximum acceptable execution time before alerting (default: 300000 ms)
- `WorkflowExecutionTimeoutSeconds`: Execution-level bound on one document's workflow; an execution still running after it ends `TIMED_OUT`, releases its concurrency slot, and fires `WorkflowTimeoutsAlarm` (default: 21600 s, i.e. 6 hours). See [Monitoring](./monitoring.md#workflowexecutiontimeoutseconds--the-execution-level-bound)
- `BDACallbackTimeoutSeconds`: How long the BDA step waits for its asynchronous completion callback before failing (default: 7200 s); keep it below `WorkflowExecutionTimeoutSeconds`
- `QueueStalledAgeThresholdSeconds`: How long the oldest queued document may wait *with no queue progress at all* before `DocumentQueueStalledAlarm` fires (default: 1800 s). Not a backlog limit — see [Monitoring](./monitoring.md#documentqueuestalledalarm--why-it-is-not-a-queue-depth-alarm)
- `LogLevel`: Set logging level (DEBUG, INFO, WARN, ERROR; default: `WARN`). `WARN` is the default because `INFO` and `DEBUG` can emit sensitive values — document contents, PII and S3 presigned URLs — into CloudWatch. At `INFO` or `DEBUG`, access logging is also enabled on the web UI's REST API stage (request metadata only — no request/response bodies), capturing requests that fail before reaching a Lambda (e.g. authorizer 401/403s, WAF blocks); at the `WARN` default that access log is **not** configured, so raise `LogLevel` to `INFO` if you need that audit trail
- `ManageApiGatewayAccountSettings`: Whether this deployment sets the Region's API Gateway CloudWatch logging role, which REST API access logging at `LogLevel` `INFO` or `DEBUG` requires (default: `true`). It is one setting per account and Region, so let one deployment per Region manage it and set `false` on the others. See [Monitoring](./monitoring.md#manageapigatewayaccountsettings--one-deployment-per-region-owns-the-api-gateway-logging-role)
- `WAFAllowedIPv4Ranges`: IP restrictions for web UI access (default: allow all)
- `CloudFrontPriceClass`: Set CloudFront price class for UI distribution (CloudFront hosting only)
- `CloudFrontAllowedGeos`: Optional geographic restrictions for UI access (CloudFront hosting only)
- `WebUIHosting`: Select hosting mode — `CloudFront` (default) or `APIGateway` for VPC-based hosting (see [API Gateway Hosting](./apigateway-hosting.md))
- `TenantSelection`: Whether a user whom the identity provider grants two or more tenants chooses the active one (`UserSelect`) or is granted none (`Disabled`, the default). Requires `TenantGrantSource=IdpClaim`. See [Multi-Tenant Isolation](./multi-tenancy.md#letting-a-user-choose-among-their-tenants)
- `CustomerManagedKmsKeyArn`: Optional ARN of a symmetric customer managed KMS key in the stack's account and Region, used instead of the key the stack creates. It can be set only when the stack is created; an update that sets, clears or changes it is refused. See [Customer Managed KMS Key](./customer-managed-kms-key.md)
- `CustomConfigPath`: Optional S3 URI to a custom configuration file that overrides pattern presets. Leave blank to use selected pattern configuration. Example: s3://my-bucket/custom-config/config.yaml

### Integration and Tracing Parameters
- `EnableXRayTracing`: Enable X-Ray tracing for Lambda functions and Step Functions (default: true). Provides distributed tracing capabilities for debugging and performance analysis. It covers every traced Lambda function in the main stack, the unified pattern and the nested feature-platform stack, plus both state machines — so setting it to `false` turns tracing off, and stops the associated X-Ray charges, for everything the main stack creates. On `false` those functions run in `PassThrough` mode: they record nothing of their own and continue a trace only if a caller already sampled the request. It does **not** reach an extension you install from the Extensions catalog: each is a separate stack with its own parameters and traces unconditionally, and for those of its functions whose execution role can write a trace segment that means real X-Ray charges. See [monitoring.md](./monitoring.md#installed-extensions-trace-unconditionally).
- `EnableMCP`: Enable Model Context Protocol (MCP) integration for external application access via AWS Bedrock AgentCore Gateway (default: false). See [mcp-server.md](mcp-server.md) for details.
- `EnableECRImageScanning`: Enable automatic vulnerability scanning for the pattern stack's Lambda container images in ECR (default: false). Recommended for production deployments but may impact deployment reliability. See [troubleshooting.md](troubleshooting.md) for guidance.

### Processing Parameters
- **Configuration Preset**: `ConfigurationPreset` — Select from available presets (lending-package-sample, bank-statement-sample, etc.)
- **Custom Model ARNs**: Optional custom fine-tuned classification/extraction model ARNs

> **Note**: The processing mode (Blueprint vs Pipeline) is controlled by the `use_aws_blueprints` flag in the configuration, not by deployment parameters. See the [architecture docs](./architecture.md) for details.

### Optional Features
- `EvaluationBaselineBucketName`: Optional existing bucket for ground truth data
- `DocumentKnowledgeBase`: Enable document knowledge base functionality
- `KnowledgeBaseModelId`: Bedrock model for knowledge base queries
- `PostProcessingLambdaHookFunctionArn`: Optional Lambda ARN for custom post-processing (see [post-processing-lambda-hook.md](post-processing-lambda-hook.md) for detailed implementation guidance)
- `BedrockGuardrailId`: Optional Bedrock Guardrail ID to apply
- `BedrockGuardrailVersion`: Version of Bedrock Guardrail to use
- `MalwareScanning`: Hold each uploaded document at ingest until Amazon GuardDuty Malware Protection for S3 reports it clean — `DISABLED` (default), `GATE_ONLY` (gate on a plan managed elsewhere) or `CREATE_PLAN` (this stack creates the GuardDuty plan and role). See [malware-scanning.md](malware-scanning.md)
- `AllowUnscannableDocuments`: Whether a document GuardDuty could not scan (password-protected, over its quotas, SSE-C encrypted, scan error) may still be processed (default: `false`, so such documents stop in `MALWARE_SCAN_FAILED`). This is a ceiling over the per-configuration `malware_scanning.on_unscannable` setting, which is editable from the web UI — setting that to `allow` has no effect unless this is also `true`

For details on processing modes, see [architecture.md](architecture.md). For legacy pattern-specific references, see [pattern-1.md](pattern-1.md) (BDA) and [pattern-2.md](pattern-2.md) (Pipeline).

## High Volume Processing

### Request Service Quota Limits

For high-volume document processing, consider requesting increases for these service quotas:

- **Lambda Concurrent Executions**: Default 1,000 per region
- **Step Functions Executions**: Default 25,000 per second (Standard workflow)
- **Bedrock Model Invocations**: Varies by model and region
  - Claude models: Typically 5-20 requests per minute by default
  - Titan models: 15-30 requests per minute by default
- **SQS Message Rate**: Default 300 per second for FIFO queues
- **TextractLimitPage API**: 15 transactions per second by default
- **DynamoDB Read/Write Capacity**: Uses on-demand capacity by default

Use the AWS Service Quotas console to request increases before deploying for production workloads. See [monitoring.md](monitoring.md) for details on monitoring your resource usage and quotas.

### Cost Estimation

The solution provides built-in cost estimation capabilities:

- Real-time cost tracking for Bedrock model usage
- Per-document processing cost breakdown
- Historical cost analysis and trends
- Budget alerts and threshold monitoring

See [the cost considerations guide](./cost-calculator.md) for the cost drivers of each processing mode, the optimization levers, what the built-in estimate cannot express, and how to attribute Bedrock spend with an application inference profile.

## Bedrock Guardrail Integration

The solution supports Amazon Bedrock Guardrails for content safety and compliance on every Bedrock call it makes:

### How Guardrails Work

Guardrails provide:
- **Content Filtering**: Block harmful, inappropriate, or sensitive content
- **Topic Restrictions**: Prevent processing of specific topic areas
- **Data Protection**: Redact or block personally identifiable information (PII)
- **Automated Reasoning Checks**: Enable formal verification of model outputs against defined policies using [Automated Reasoning](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-automated-reasoning.html), ensuring factual consistency and logical correctness
- **Custom Filters**: Define organization-specific content policies

### Configuring Guardrails

Guardrails are configured with two CloudFormation parameters:
- `BedrockGuardrailId`: The ID (not name) of an existing Bedrock Guardrail
- `BedrockGuardrailVersion`: The version of the guardrail to use (e.g., "DRAFT" or "1")

This applies guardrails to all Bedrock model interactions, including:
- Document extraction (both processing modes)
- Document summarization (both processing modes)
- Document classification (pipeline mode only)
- Knowledge base queries (if enabled)

### Best Practices

1. **Test Thoroughly**: Validate guardrail behavior with representative documents
2. **Monitor Impact**: Track processing latency and accuracy changes
3. **Regular Updates**: Review and update guardrail policies as requirements evolve
4. **Compliance Alignment**: Ensure guardrails align with organizational compliance requirements

For more information on creating and managing Guardrails, see the [Amazon Bedrock documentation](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails.html).

⚠️ **Guardrails do not read the uploaded file.** They inspect the text sent to and
returned by the model, so a malicious PDF or Office document — whose payload is in
the file's structure, not its extracted text — is invisible to them. Scanning the
file itself is a separate, optional control: see
[Malware Scanning](#malware-scanning) below.

## Hook-only profiles

`model_routing.require_lambda_hook` (**Model routing** on the Configuration page,
default `false`) makes a profile hook-only: every model call it selects must go to a
[LambdaHook](lambda-hook-inference.md) rather than to Bedrock.

```yaml
model_routing:
  require_lambda_hook: true
```

With it on, the Configuration page offers only `LambdaHook` in model choices and
shows the options and class-schema overrides that have no hook path as disabled,
with the reason. A save that selects any of them is refused with a message naming
each setting, on every save path: the Configuration page, the API,
`idp-cli config-validate` and `idp-cli config-upload`. While the active profile is
hook-only, the features that cannot use a hook (Quick Start, the agent companion
chat, the error analyzer, multi-document discovery, the Knowledge Base query and
workflow agent steps) are not offered and their routes refuse. With it off, nothing
changes. The full rules are in
[Hook-only profiles](lambda-hook-inference.md#hook-only-profiles).

## Malware Scanning

Uploaded documents can be held at ingest until Amazon GuardDuty Malware
Protection for S3 reports them clean. Off by default.

### What is configured where

Enablement is **infrastructure** and lives in CloudFormation, because a GuardDuty
protection plan cannot be created by editing a configuration row:

- `MalwareScanning`: `DISABLED` (default) | `GATE_ONLY` | `CREATE_PLAN`
- `AllowUnscannableDocuments`: `false` (default) | `true`

Policy is **configuration** and lives in the `malware_scanning` section, editable
in the Visual Editor and versioned with the rest of the configuration:

```yaml
malware_scanning:
  # What to do with a document GuardDuty returned no verdict for — a
  # password-protected file, an object over its quotas, an SSE-C encrypted
  # object, or an internal scan error.
  on_unscannable: block    # block (default) | allow
  # Publish to the stack's SNS alerts topic when a document is refused.
  alert_on_block: true
```

⚠️ **`on_unscannable: allow` needs the stack parameter too.** The configuration is
editable by any Admin from the web UI, so `AllowUnscannableDocuments` acts as a
ceiling over it: with that parameter `false`, setting the configuration to `allow`
has no effect and the gate logs that it ignored it. Loosening the policy takes
both a configuration change and a stack update.

A document GuardDuty reports as **infected** is always refused. That is not
configurable and the schema offers no field for it.

### Statuses you will see

| Status | Meaning |
|---|---|
| `MALWARE_SCANNING` | Uploaded, waiting for the verdict. No workflow has started. |
| `QUARANTINED` | GuardDuty found malware. Not processed. |
| `MALWARE_SCAN_FAILED` | No verdict was obtainable and the policy fails closed. Not processed. |

For the design, the GuardDuty IAM and KMS prerequisites, the metrics and alarms,
the cost and quota figures, and what the gate does **not** cover, see
[malware-scanning.md](malware-scanning.md).

## Concurrency and Throttling Management

The solution implements sophisticated concurrency control and throttling management:

### Throttling and Retry (Bedrock, Textract, SageMaker)

- **Exponential Backoff**: Automatic retry with increasing delays
- **Jitter Addition**: Random delay variation to prevent thundering herd
- **Circuit Breaker**: Temporary halt on repeated failures
- **Rate Limiting**: Configurable request rate controls

Calls through the `idp_common` Bedrock client (Converse and embeddings) and agentic extraction's model calls retry an HTTP 500, 502, 503 or 504 whatever error code it carries, including a reply that names no error at all, which botocore reports with the bare status (`"500"`) as its code. A 429 reply that names no error type (code `"429"`) is retried too, as throttling. The Z3 rule translator keeps its own retry list and does not. See the [Bedrock module README](../lib/idp_common_pkg/idp_common/bedrock/README.md#resilience-features).

The solution tracks metrics for throttling events and successful retries, viewable in the CloudWatch dashboard.

Tracking-table writes, configuration reads and document payloads retry inside the call before a step sees an error: 6 attempts for DynamoDB and 5 for S3, in botocore's `standard` retry mode. That covers the `idp_common` clients named in `idp_common/aws_retry.py`; every other client, in the library and in individual Lambda functions, keeps botocore's default. That is set by the solution rather than left to botocore's default, which since botocore 1.44.0 gives DynamoDB 4 attempts and rides out a 5-second throttle burst far less often. A call that still fails is reported as transient, so the step is retried as described below. See the [DynamoDB module README](../lib/idp_common_pkg/idp_common/dynamodb/README.md#retries).

### Step Functions Retry Configuration

The state machine retries each processing task on **transient** failures only. Step
Functions matches the error *name* the Lambda reports (the Python exception class),
so each task lists the Lambda service errors and the Bedrock throttling /
availability codes. The OCR, classification, extraction, assessment, policy rule
validation, review, summarization and evaluation task states additionally list
`TransientError`: `OCRStep`, `ClassificationStep`, the extraction and assessment
states (`ExtractionStep`, `ExtractionPlanStep`, `ShardExtractionStep`,
`ExtractionMergeStep`, `AssessmentStep`), the policy rule validation states
(`PolicyClassificationStep`, `PolicyRuleValidationStep`,
`PolicyRuleConsolidationStep`), the two review states (`ApplyReviewChangesStep`,
`RoutingStep`), `SummarizationStep` and `EvaluationStep`. To list them from the
definition, search `patterns/unified/statemachine/workflow.asl.json` for the
retriers that name `TransientError`. That is the one name their handlers re-raise a
transient cause under when it arrives as an ordinary Python exception (a botocore
read or connect timeout, a dropped connection, a TLS session that broke, a Strands
wrapper around one). The transport failures it recognises are the ones the Bedrock
client's own retries catch, so one that outlasts those retries is retried by the
task as well. A failure that repeats on every attempt is not retried by the task:
a TLS certificate that fails verification, a TLS connection the server refuses to
negotiate (such as an `https` endpoint that serves plain HTTP), a CA bundle path that
names no file, or a request that cannot be sent as built (an invalid header value or
proxy URL). This
includes a failure the service records instead of raising: an OCR page whose
Textract or Bedrock call failed transiently, and a summarization section whose
model call did, now fail their step with `TransientError` and are retried, where
before the document failed with no retry. In `EvaluationStep` it is an LLM-judge
call that failed transiently (a throttle that outlasted the Bedrock client's
retries, a bare HTTP 5xx, a read timeout): the comparator raises it instead of
scoring the field 0.0, and the step is retried without a failed evaluation being
recorded first. A deterministic judge error still scores its field 0.0. The same
holds for the step's S3 reads: a throttled, 5xx or timed-out read of the document,
the baseline or a section's extraction result is retried, where before it scored
the section's fields as misses or failed the evaluation with no retry, and a
missing object keeps its existing outcome. If the retries run out, the step's Catch
records the evaluation as failed and the document continues.
`RecordEvaluationFailureStep` does not list `TransientError`, because it makes no
model call and never raises. Whether a failure is transient is decided in
`idp_common.utils.transient_errors`. It judges an exception by its own error
code first (a `ValidationException` is deterministic whatever its message says,
and a bare HTTP 500, 502, 503, 504 or 429 in place of a code is transient),
takes a decision-model failure's own `retry_later` verdict as final,
and looks through only explicit `raise ... from` wrappers, so a wrapper cannot
hide a transient root and a swallowed transient error cannot lend its transience
to an unrelated failure raised after it.

**Why the name rather than the codes.** A `Retry.ErrorEquals` entry can only match a
class name, so it matches a Bedrock throttle only because botocore names the
exception class after the modeled error code. Most transient failures do not arrive
that way — a read timeout is a `ReadTimeoutError`, a throttling code that is not
modeled on the operation arrives as a bare `ClientError`, and `ModelTimeoutException`
and `InternalServerException` are modeled but were never in the shorter lists. Listing
every such name in every state would be a second, drifting copy of the
classification, so the library answers the question once and reports the answer under
one name. A state whose handler does **not** re-raise that name must not list it, and
`patterns/unified/tests/test_workflow_transient_retry.py` checks both directions.

Deterministic failures — a malformed request (`ValidationException`), a schema
violation, an unparseable document, missing input — keep their own names and are
**not** retried: eight attempts at 2.5× backoff cannot make a document that fails the
same way every time succeed, they only multiply its cost and delay. No task retries
`States.TaskFailed` or `States.ALL` for that reason.

**A Lambda timeout is deterministic, so it gets its own retrier with
`MaxAttempts: 1`.** `Sandbox.Timedout` is Step Functions' name for a function that
hit its configured timeout, `States.Timeout` for a task that hit the state's own
bound, and `Lambda.Unknown` for an unhandled Lambda fault — a timeout is one cause
of it and an out-of-memory kill the other. In all three cases the document needs
more work than the function has room for, so each further attempt burns another
full timeout and fails identically. While these codes shared the transient ladder,
one such document held a workflow-concurrency slot for about 5.2 hours (8 attempts
of 900 s at 2.5× backoff) before failing anyway. Every Lambda task state now
carries the single-attempt timeout retrier, which previously only `EvaluationStep`
had. Throttling and Lambda service errors keep the full ladder — the split narrows
what is retried, it does not weaken retrying for genuinely transient faults.

`AssessmentStep` is the one exception, in both directions. Its timeout retrier has
`MaxAttempts: 0`, because the confidence pass saves nothing until it completes, so a
second attempt repeats the first one's whole run and its model calls. And it has a
Catch on the same three codes that routes to `RecordAssessmentTimeoutStep`, which
runs the Assessment function in a branch that makes no model call: it records the
error-severity `assessment_failed_confidence_unavailable` issue on the section and
the section completes with its extraction, so the document is not failed over the
missing confidence. The function also bounds itself: it gives the pass a deadline
45 s before its own and stops waiting for it then, taking the same degrade, so the Catch is the backstop
for a timeout the function could not avoid (for example an S3 or DynamoDB stall).

```json
{
  "Retry": [
    {
      "ErrorEquals": [
        "States.Timeout", "Lambda.Unknown", "Sandbox.Timedout"
      ],
      "IntervalSeconds": 5,
      "MaxAttempts": 1,
      "BackoffRate": 1.0
    },
    {
      "ErrorEquals": [
        "Lambda.ServiceException", "Lambda.AWSLambdaException",
        "Lambda.SdkClientException", "Lambda.TooManyRequestsException",
        "ThrottlingException", "ServiceUnavailableException",
        "InternalServerException", "TransientError"
      ],
      "IntervalSeconds": 10,
      "MaxAttempts": 8,
      "BackoffRate": 2.5
    }
  ]
}
```

Per-state values differ (the shard-plan and policy-classification states use shorter
intervals and 6 attempts on the transient ladder, and `Lambda.Unknown` appears only
where a state already listed it), but the shape above holds everywhere: one
single-attempt timeout retrier, one generous transient retrier, and no
`States.ALL`. `scripts/tests/test_state_machine_retry_policies.py` enumerates the
Lambda task states out of `workflow.asl.json` and asserts both halves, so a state
added later is covered without editing the test.

#### Adding a Lambda task state to the workflow

Because that test enumerates the definition rather than naming states, a new Lambda
task state inherits three requirements the moment it is added. Every existing state
complies; a new one that does not will fail `make test-packages-cicd` in both CIs,
naming the state. Its name must also follow the naming rules that
`patterns/unified/tests/test_state_names.py` enforces (a Lambda task is named
`…Step`, a hook `Pre…Hook` or `Post…Hook`, a Choice `Check…`):

1. **It must carry a transient retrier** — at least one of `ThrottlingException`,
   `Lambda.TooManyRequestsException`, `Lambda.ServiceException` or
   `ServiceUnavailableException`, with `MaxAttempts` of 3 or more. A state with no
   `Retry` block at all fails: one Bedrock or Textract throttle would otherwise lose
   the document. This is a repo-wide rule rather than a property of the states
   [#917](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/917)
   happened to touch, deliberately — #917 was originally fixed as a list of state
   names, which is exactly why eleven of the twelve task states then in the file kept
   the wrong ladder for a release.
2. **Timeout codes, if listed, go in their own retrier with `MaxAttempts: 1`.**
   Mixing them into the transient retrier fails a separate assertion, because the two
   budgets are different numbers and sharing one retrier means changing either changes
   both.
3. **No wildcard retrier.** `States.ALL` and `States.TaskFailed` in a `Retry` block put
   timeouts, unparseable documents and bad schemas on whatever ladder they carry, which
   would bypass both rules above without naming a timeout code.

If a future state genuinely must not retry — an idempotency hazard, for instance — add
it to a named, commented exemption set in that test file rather than deleting the
assertion.

#### The section Maps: inline for most documents, child executions for large ones

Two loops iterate a document's sections: extraction and assessment, and policy rule
validation. Each is a pair of Maps behind a size gate. A Pass state counts the
sections and a Choice routes on the count:

| Sections | Extraction and assessment | Policy rule validation |
|---|---|---|
| Up to 30, zero included | `ProcessSections` (INLINE) | `ValidatePolicyRulesBySection` (INLINE) |
| More than 30 | `ProcessSectionsDistributed` (DISTRIBUTED) | `ValidatePolicyRulesBySectionDistributed` (DISTRIBUTED) |

**Why there is a gate.** An INLINE Map spends two limits of the document's own
execution. Every iteration's events count toward its 25,000-event history, about 31
per section for extraction and assessment, and every result counts toward its 256 KiB
state, up to about 2 KB per section per loop, most of it the document
reference. With no gate, a document of about 800
sections failed with `States.Runtime: The execution reached the maximum number of
history events (25000)`
([#2498](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2498)),
and the result arrays would have passed the payload limit at a few hundred. In a
DISTRIBUTED Map each section is a **child execution** with a history of its own, and
the results go to the working bucket under `map_results/` (`ResultWriter`), so
neither limit grows with the section count. One section's child execution writes at
most a few hundred events, even with every retrier exhausted, because the shards of a
sharded section are child executions of a further Distributed Map (below).

**Why 30.** It is the largest round count that keeps the INLINE branch inside both
limits on the worst run the definition allows, and the bound covers exactly these
assumptions:

- **History:** every retrier on every section's longest path exhausted, about 290
  events for an extraction section and 50 for a rule-validation section (about 48 and
  9 with no retries), and every other state of the execution exhausted too, all of
  its exclusive branches counted.
- **Payload:** both result arrays at their largest at once. Every path out of a
  section returns only `{section_id, document}`, and the largest `document` is the
  reference the extraction and rule-validation skip branches return, which lists
  every section id. It is sized for a 63-character bucket name, a 200-character
  object key, a configuration mapping prefix as long as the key, the longest
  configuration source and the longest configuration profile name, and for the
  document identity the reference carries: the longest execution ARN, a 50-character
  test set id and the longest submission source. Half of the 256 KiB is kept for the
  rest of the state. Review result references, a few dozen bytes each on a run that
  follows a review, are not counted.

Those bounds come out at about 69 sections for the history and 31 for the payload.
`patterns/unified/tests/test_workflow_map_scaling.py` recomputes both from the
definition and fails if the threshold passes either.

The payload bound is the one that shrinks with the object key, by about one section
for every 25 characters past 200 under the same assumptions. Up to about 700
characters the 30 sections' results still fit in the whole 256 KiB, though they eat
into the half kept for the rest of the state. Past that, with every other assumption
at its worst at once, a document of 30 sections or fewer can pass the limit, and its
execution then fails with `States.DataLimitExceeded` rather than processing the
document. Keys that long are rare, since the key is the input object's path.

An ordinary document therefore runs as it always has: one execution history, no Map
Run, no S3 export. Both Maps of a pair run at most 10 sections at once, write their
result at the same path (`$.ExtractionResults`, `$.RuleValidationResults`) and go on
to the same step, which reads an inline list or an export the same way through
`idp_common.s3.read_map_results`. Neither retries as a whole, and a failed section
fails the document on both: the INLINE Map with the section's own error, the
DISTRIBUTED one (`ToleratedFailurePercentage` `0`) at `ProcessSectionsFailed` or
`ValidatePolicyRulesBySectionFailed`, whose cause gives the section count and the
Map's error.

Three things are particular to the DISTRIBUTED branch:

- **Its states carry the word `Child`.** A state machine may not hold two states of
  one name, so the DISTRIBUTED processor is the INLINE one with every state renamed
  (`ExtractionStep` is `ChildExtractionStep`, `PostExtractionHook` is
  `PostChildExtractionHook`). A Fail state's error code is not renamed, so a shard
  failure reports `ExtractionShardMapFailed` on both branches. The two processors are
  otherwise identical, and the test above fails if they drift: change one and make the
  same change to the other.
- **Inside a child execution, `$$.Execution` is the child's.** Its `Id` is the child's
  ARN and its `Input` is the section's input, so `ProcessSectionsDistributed` passes
  the document execution's ARN and input in each section's input as `execution_arn` and
  `execution_input`, and its states read `$$.Execution.Input.execution_arn` and
  `$$.Execution.Input.execution_input.runPlan` where the INLINE states read
  `$$.Execution.Id` and `$$.Execution.Input.runPlan`.
- **Open Map Runs are a per-account quota.** An account holds at most 1,000 open Map
  Runs in each Region, a hard quota; a Map Run past it waits at its `MapRunStarted`
  event until one closes. A document opens one Map Run for each section loop it runs
  on the DISTRIBUTED branch (`ProcessSectionsDistributed`, and
  `ValidatePolicyRulesBySectionDistributed` when it runs policy rule validation), plus
  one for each sharded section on either branch, because the shard Map is DISTRIBUTED
  in both processors (`ExtractionShardMap`, `ChildExtractionShardMap`); a document of
  30 sections or fewer therefore opens one per sharded section too. The two loops run
  one after the other, and each runs at most 10 sections at once, so one document holds
  at most 11 open Map Runs at a time: its extraction stage and the shard Map Runs of 10
  sharded sections. About 90 large documents with sharded extraction running at once,
  fewer than the default `MaxConcurrentWorkflows` of 100, can therefore fill the quota,
  and the section stages then hold their Map Runs open while their shards wait to
  start.

The failing step of a DISTRIBUTED section is in its child execution. The web UI's
flow view, the Error Analyzer, the monitoring timeline and the deployment test
harness read the child through `idp_common.stepfunctions_history` (`failed_child`,
`child_executions`); in the Step Functions console, open the **Map Run** from the
Map's entry in the document's execution history, then the failed child execution.

#### Sharded extraction: the shard Map, and the budget inside one shard

Advanced (agentic) extraction splits a section into shards and runs each in its own
Lambda invocation through a Distributed Map, `ExtractionShardMap`. The document shows
`EXTRACTING` while its shards run, as it does on the single-request path: the plan
step, `ExtractionPlanStep`, sets that status when it decides to shard a section.

**Rows several shards each extract.** A record that several shards each extract,
for example on detail pages and again on a summary page of the same records, is one
row per shard after the merge unless the list declares which field identifies a row.
Set `x-aws-idp-row-key` on the list (**Row key** in the schema editor) and the merge
combines the rows that share a key, field by field; without it the rows are kept and,
when rows from different shards look like the same record, the section carries an
`extraction_suspected_duplicate_rows` warning
([#2857](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2857)).

Three things about how that Map handles failure, because they interact:

**No shard failure is tolerated, on purpose.** The Map sets neither
`ToleratedFailurePercentage` nor `ToleratedFailureCount`, so Step Functions' default
of zero applies and one failed shard fails the Map. Raising the tolerance would let a
document *complete* with shards missing, and a document that reports success with
part of its data absent is worse than one that fails: nothing downstream — not
confidence scoring, not evaluation, not the UI — can tell that anything is gone.

**The Map itself is retried once.** Every shard persists its own result to S3 as soon
as it finishes, and a shard whose result is already there loads it instead of
re-inferring. So retrying the Map re-runs only the shards that did not complete,
which is what that persistence exists for.

Be clear about what that retry costs, because it is not one extra invocation. For a
shard that completed it costs nothing. For the shard that failed, the second Map pass
re-runs `ShardExtractionStep`'s **entire** retry ladder from the start:

| The failed shard hit | One Map pass | With the retry |
|---|---|---|
| `Sandbox.Timedout` (single-attempt timeout retrier) | 2 × 900 s | **4 × 900 s** |
| a transient error (8 attempts, 10 s at 2× = 2,550 s of backoff) | up to 9 × 900 s + 2,550 s | that again, bounded only by `WorkflowExecutionTimeoutSeconds` (21,600 s by default) |

That trade is deliberate: one duplicated ladder is worth not discarding a document's
completed shards. It is also why the count is one and stays one — at two or more, a
deterministic shard failure multiplies whole ladders rather than attempts.
`scripts/tests/test_state_machine_retry_policies.py` holds Map-level retriers to the
same single-attempt rule as the Lambda task states.

**A failed Map names the section and the cause.** The `Catch` on
`ExtractionShardMap` routes to a `Fail` state, so the section's child execution reports
`ExtractionShardMapFailed` with a cause carrying the section id and the Map's error
output rather than a bare `States.ExceedToleratedFailureThreshold`, and the document's
execution then fails with `ProcessSectionsFailed`. The failing shard's individual error
lives in the shard Map's **Map Run**, reachable from the `ExtractionShardMap` entry in
the section's child execution history — a Distributed Map records per-iteration
failures there rather than on the execution that holds it. The catcher names that one error rather than
`States.ALL`, because the Map's other failure modes (`States.DataLimitExceeded`,
`States.Runtime`) already report a specific and differently-actionable condition.

Inside one shard, several durations draw on the same invocation:

| | Value | What it bounds |
|---|---|---|
| Agentic `read_timeout` | 600 s | One socket read on the **streamed** extraction call — time to first response event, then each inter-event gap |
| Bedrock client `read_timeout` | 300 s | One socket read on the `BedrockClient` call. For a **non-streamed** `converse` (assessment, and confidence in `separate` mode, inside the shard invocation) that is the whole response. For simple-mode extraction, which **streams**, it is the time to the first event and then each gap between events, and the Lambda deadline bounds the call as a whole (the call stops `DEADLINE_RESERVE_SECONDS` before it, with a retryable error). A 22-page ExtractBench Pro document whose streamed call ran 324 s completed under it; the time to its first event was not measured |
| botocore attempts per call | 1 | botocore retries a read timeout *itself*, multiplying either timeout above inside a single call, where no deadline check can see it |
| Strands attempts per model call | 1 | Strands' default retry strategy sleeps up to 124 s on a throttle inside a single model call, and starts again after every successful one, where neither the allowance below nor the deadline can see it |
| Retry backoff allowance | 90 s | Total time the retry ladder around the agent call may spend asleep, across all attempts |
| Lambda `Timeout` | 900 s | The whole invocation — Lambda's maximum, so it cannot be widened |

With botocore held to one attempt, `BedrockClient`'s own ladder is what retries a
transient network failure on the non-streamed `converse` and on an embedding request:
every transport failure botocore's own retries treat as transient. That is a read or
connect timeout, a failed connection, a proxy failure, a TLS session that broke (an
`SSLError` such as an unexpected EOF), and a connection dropped before the response arrived
(`ConnectionClosedError`), including a connection reset or cut short while the
response body is being read, which botocore reports the same way. What fails the same
way every time is not retried, and fails the call on its first attempt: a TLS
certificate that fails verification, a TLS connection the server refuses to negotiate,
a CA bundle path that names no file, or a request that cannot be sent as built. These
are the failures the processing step does not retry either (see
[Step Functions retry configuration](#step-functions-retry-configuration)), and every
Bedrock retry ladder, including the agentic one below, applies the same rule.
The retry ladder around the agentic extraction call retries the same failures
when they happen before the response arrives, including when the Strands agent reports
one wrapped in its own exception, which it does for every model call after the first
tool use. Before, that ladder did not retry a dropped or failed connection at all, and
retried such a read timeout only on the first model call of each attempt. It also
retries a connection reset partway through a streamed response, which is safe because
the Strands agent keeps no part of a response it could not finish reading and runs no
tool from it. It is also the only thing that retries a throttle: the extraction's
Strands agent is built with its own throttle retries off, because with them on, persistent throttling
kept one call asleep for 834 s of a 900 s invocation, and a throttle met 30 s before
the deadline still slept 124 s. Throttling that outlasts the 90 s allowance is raised as
a transient error, which the extraction task's Step Functions retrier runs again,
rather than ending in a Lambda timeout. A streamed response that is reset partway is not metered: Bedrock reports a
response's token usage only at its end, so the interrupted response's tokens are
unknown. When the extraction then completes, every usage Bedrock did report is
metered, including that of the earlier model calls of the attempt the reset ended.
When the retry ladder gives up instead, nothing from that invocation is metered,
although Bedrock billed the model calls that completed; the task retrier then runs
the shard again. Throttling between 90 s and the length of the invocation now ends
that way, where before it was usually ridden out inside the invocation.

What keeps a shard inside its invocation is **not** that these numbers sum to less than
900 — they do not. It is that the retry ladder refuses to *begin* an attempt the size of
the one that just failed when the remaining invocation cannot hold it, and raises the
underlying error instead. That surfaces as a `ReadTimeoutError` the shard handler wraps
as `TransientError`, which `ShardExtractionStep` retries eight times against a
state-machine budget of 21,600 s. The alternative is that the invocation is killed at
900 s: Step Functions reports that as `Sandbox.Timedout`, which is deterministic and
retried once (see above), so the transient blip a retry would have cleared becomes the
failure that is not retried.

⚠️ **Do not lower the agentic `read_timeout` to make the table add up.** That is what
600 s → 180 s did, and it broke the largest-table extraction in this repository's own
integration suite for a week. The reasoning behind the cut — "the path streams, so a
healthy generation emits deltas continuously and three minutes of silence is a stall by
definition" — is wrong for an agent loop: a gap here also covers the whole wait between
submitting a tool result and the first event of the model's reply, on a request carrying
a large cached prefix and a dozen-plus page images. Measured on `samples/Nuveen.pdf`
(532 table rows, 17 pages) that gap exceeds 180 s reproducibly and fits inside 600 s.
Change the value only against a measurement of that gap
([#1310](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1310)).

The numbers live together in `idp_common.timeout_budget`, and
`lib/idp_common_pkg/tests/unit/extraction/test_shard_timeout_budget.py` asserts the
remaining arithmetic — one agentic stall plus all the backoff leaves room to return —
reading the resolved client configurations rather than the source, so botocore's own
attempt count is inside the bound, along with the ladder's stop behaviour and the Map's
`Retry`, `Catch` and zero tolerance.

**The `BedrockClient` ladder is bounded the same way, not by the table.** The client's
ladder, used for both its non-streamed and its streamed calls, makes 7 retries backing off 2 s doubling to 300 s, with
no cumulative allowance, so its own worst case is far outside one invocation whatever
the table says — eight attempts at a 300 s read timeout is 2,400 s, and three fill a
900 s function exactly. It consults the invocation deadline at every retry decision and
clamps every backoff to what remains
([#1362](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1362)),
which is what makes a request too slow for one read timeout fail in one attempt's time
as a retryable error, rather than consuming the invocation and being reported as
deterministic.

⚠️ **The bound is "no attempt begins that the remaining invocation cannot hold, given
what the ladder has already measured".** It is not "no attempt overruns". The check
compares what remains against the **costliest** attempt the ladder has measured so far
plus the backoff about to be slept, so what it cannot refuse is an attempt more
expensive than anything it has seen: a ladder's first attempt is unmeasured, and a
ladder whose attempts have all been cheap will begin one expensive attempt before the
figure reflects it. On the LambdaHook path, where one attempt may occupy 840 s of a
900 s caller, seven quick throttles followed by one real stall still ends past the wall.

Taking the cost from the configured `read_timeout` instead would close that and would
refuse requests that were going to complete — a read timeout is an upper bound on an
attempt, not its expected cost, so a hook that normally returns in 20 s would be refused
in all but the first 60 s of every invocation. What the gate does remove is the ladder
repeating an expense it has already proved, which is the shape both #1310 and #1362
reported. The residual that follows is that one full stall on each of the two clients can
still together exceed the invocation (600 + 300 + 90 is over 900), which is why the
arithmetic above is stated as what it is rather than as a guarantee.

⚠️ **Returning early is not the same as being retried.** Where the error that surfaces
is a read timeout the handlers wrap it as `TransientError` and the state machine retries
it; on two of the refusal paths — the OpenAI Responses HTTP-status branch and the
LambdaHook function-error branch — the ladder's own exhausted path raises a
`RuntimeError` that classification does not read as transient, and the gate raises the
same thing rather than inventing a different name. At those two the gain is the freed
invocation and the released concurrency slot, not a retry.

### Concurrency Control

- **Workflow Limits**: Maximum concurrent Step Function executions, controlled by `MaxConcurrentWorkflows` parameter
- **Lambda Concurrency**: Per-function concurrent execution limits
- **Review Management**: SQS visibility timeout (30 seconds) and message batching
- **Dynamic Scaling**: Automatic adjustment based on queue depth and in-flight workflows

## Document Status Tracking

The solution provides multiple ways to track document processing status:

### Using the Web UI

The web UI dashboard provides a real-time view of document processing status, including:
- Document status (queued, processing, completed, failed)
- Processing time
- Classification results
- Extraction results
- Error details (if applicable)

See [web-ui.md](web-ui.md) for details on using the dashboard.

### Using the Lookup Script

Use the included script to check document processing status via CLI:

```bash
bash scripts/lookup_file_status.sh <DOCUMENT_KEY> <STACK_NAME>
```

### Response Format

Status lookup returns comprehensive information:

```json
{
  "document_key": "example.pdf",
  "status": "COMPLETED",
  "workflow_arn": "arn:aws:states:...",
  "start_time": "2024-01-01T12:00:00Z",
  "end_time": "2024-01-01T12:05:30Z",
  "processing_time_seconds": 330,
  "pages_processed": 15,
  "document_class": "BankStatement",
  "attributes_found": 12,
  "output_location": "s3://output-bucket/results/example.json",
  "error_details": null
}
```

## Evaluation Extensions in JSON Schema

Document class schemas support evaluation-specific extensions for fine-grained control over accuracy assessment. These extensions work with the [Stickler](https://github.com/awslabs/stickler)-based evaluation framework to provide flexible, business-aligned evaluation capabilities.

### Available Extensions

- `x-aws-idp-evaluation-method`: Comparison method (EXACT, FUZZY, LEVENSHTEIN, NUMERIC_EXACT, SEMANTIC, DATE, LLM, HUNGARIAN)
- `x-aws-idp-evaluation-method-config`: Optional comparator config (used by DATE: `dayfirst`, `tolerance`, `range_mode`). A `threshold` key here sets the field's match threshold for every method except LLM and HUNGARIAN, and must be a number from 0.0-1.0; `x-aws-idp-evaluation-threshold` takes precedence when both are set, except on NUMERIC_EXACT, where it is the numeric tolerance
- `x-aws-idp-evaluation-threshold`: Minimum score to consider a match. The scale is 0.0-1.0, so `0.9` means 90% similarity
- `x-aws-idp-evaluation-weight`: Field importance for weighted scoring (default: 1.0, higher values = more important)
- `x-aws-idp-evaluation-clip-under-threshold`: When `true`, a field that scores below its threshold scores 0, and on a list of objects an item below its match threshold scores 0. On a list of objects it applies only when set to `true`

⚠️ **The 0.0-1.0 range is not enforced, so write the fraction and not the
percentage.** Nothing validates the value — `idp-cli config-validate` accepts `50`
and `-1` without an error or a warning, and they reach the comparator as given.
`50` is the mistake to watch for, because it reads as "50%": no comparison can
score above 1.0, so the field never matches and scores 0 on **every** document.
That looks exactly like an extraction failure on that field. If a single field
reports 0 accuracy across a whole evaluation while its extracted values look
right, check its threshold first.

### Example Configuration

```yaml
classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    x-aws-idp-document-type: "Invoice"
    x-aws-idp-evaluation-match-threshold: 0.8  # Class-level threshold
    properties:
      invoice_number:
        type: string
        x-aws-idp-evaluation-method: EXACT
        x-aws-idp-evaluation-weight: 2.0  # Critical field - double weight
      invoice_date:
        type: string
        x-aws-idp-evaluation-method: FUZZY
        x-aws-idp-evaluation-threshold: 0.9
        x-aws-idp-evaluation-weight: 1.5  # Important field
      vendor_name:
        type: string
        x-aws-idp-evaluation-method: FUZZY
        x-aws-idp-evaluation-threshold: 0.85
        x-aws-idp-evaluation-weight: 1.0  # Normal weight (default)
      vendor_notes:
        type: string
        x-aws-idp-evaluation-method: SEMANTIC
        x-aws-idp-evaluation-threshold: 0.7
        x-aws-idp-evaluation-weight: 0.5  # Less critical - half weight
```

### Stickler Backend Integration

The evaluation framework uses [Stickler](https://github.com/awslabs/stickler) as its evaluation engine. The `SticklerConfigMapper` automatically translates these IDP extensions to Stickler's native format, providing:

- **Field-level weighting** for business-critical attributes
- **Optimal list matching** using the Hungarian algorithm
- **Extensible comparator system** with exact, fuzzy, numeric, semantic, and LLM-based comparison
- **Native JSON Schema support** with $ref resolution

### Benefits

1. **Business Alignment**: Weight critical fields higher to ensure evaluation scores reflect business priorities
2. **Flexible Comparison**: Choose the right evaluation method for each field type
3. **Tunable Thresholds**: Set field-specific thresholds for matching sensitivity
4. **Dynamic Schema Generation**: Auto-generates evaluation schema from baseline data when configuration is missing (for development/prototyping)

For detailed evaluation capabilities and best practices, see [evaluation.md](evaluation.md).

## Classification Configuration

Every classification setting lives inside the model **call** that reads it, so
the first thing to settle is which calls you are making. That is
`classification.strategy`:

| `classification.strategy` | Web UI label | Calls it makes |
|---|---|---|
| `combined` (the default) | **Split and classify together (one call)** | One call per page, or per packet, returning the section boundaries and the classes together |
| `split_then_classify` | **Split first, then classify each section** | A *splitting* call that returns page ranges and is sent no class vocabulary, then one *section classification* call per range |

*Split and classify together (one call)* and *Split first, then classify each section*
are the labels the configuration editor's form view shows. The stored value is `combined` or `split_then_classify` — write that in the
editor's YAML or JSON view and in any file you upload, because the form labels
are not accepted as values and a save using one is refused.

### Where each setting lives

```yaml
classification:
  strategy: combined               # combined | split_then_classify
  fallback_class: unclassified     # the class assigned when none can be decided

  combined:                        # read only under strategy: combined
    granularity: page              # page | packet
    page:
      contextPagesCount: "0"       # neighbouring pages sent as context; each call carries up to 2k+1 pages
      system_prompt: ...
      task_prompt: ...             # must ask for class + document_boundary
    packet:
      window_pages: "20"           # most pages one packet call covers; 0 never windows
      overlap_pages: "2"           # pages repeated between adjacent windows; must be smaller
      system_prompt: ...
      task_prompt: ...             # must ask for a segments array
    llm:                           # the model block for this call
      model: us.amazon.nova-2-lite-v1:0
      temperature: "0.0"
      top_p: "0.0"
      top_k: "5"
      max_tokens: "10000"          # output cap; empty uses the model's maximum
      reasoning_effort: medium     # reasoning-capable models only; ignored by Nova
      model_lambda_hook_arn: ""    # used when model is 'LambdaHook'
      modality: {text: "", images: ""}
      image: {target_width: "", target_height: ""}
      validation:
        enforceValidClasses: true  # re-prompt on a class outside the vocabulary
        maxValidationRetries: "2"  # then assign fallback_class
      confidence: {mode: topk, top_k_candidates: "3"}

  split_then_classify:             # read only under strategy: split_then_classify
    splitting:                     # where each section starts; sent no class list
      method: llm
      llm:
        granularity: page          # this call's own granularity
        page: {contextPagesCount: "0", system_prompt: ..., task_prompt: ...}
        packet: {window_pages: "20", overlap_pages: "2", system_prompt: ..., task_prompt: ...}
        boundary_hints: none       # none | class_names — what {BOUNDARY_HINTS} renders
        model: us.amazon.nova-2-lite-v1:0
        # ...the same model settings as above, minus validation and confidence:
        # this call assigns no class
    section_classification:
      method: llm
      pages: first_k               # first | first_k | all — pages sent per section
      k: "2"                       # with first_k
      llm:
        model: us.amazon.nova-2-lite-v1:0
        system_prompt: ...
        task_prompt: ...
        # ...plus validation and confidence, as above

  document_shape:                  # applies under both strategies
    sectionSplitting: llm_determined
    maxPagesForClassification: ALL
    pageOrder: scan                # or printed_page_numbers; see classification.md#page-order
```

Four notes on reading that:

- **Only the active strategy's block is read.** A setting written in the inactive
  one validates, saves and does nothing. This is also why `granularity` appears
  twice: `combined.granularity` is the one in force under `combined`, and
  `split_then_classify.splitting.llm.granularity` under `split_then_classify`.
- **`reasoning_effort` and `model_lambda_hook_arn` are per call**, in each
  `llm` block, like the model and its parameters. `base-classification.yaml`
  writes both in all three `llm` blocks, at `medium` and `null`, and the
  configuration editor offers both on each call. `model_lambda_hook_arn` is used
  only when that call's `model` is `LambdaHook`. `reasoning_effort` is read only
  by models that have an effort control (Claude Sonnet/Opus/Fable, OpenAI GPT-5.x
  and GPT-6, xAI Grok — the legal tokens differ per family) and is ignored by the
  Nova family, including the shipped default model. The value is checked against
  one list shared by every family (`none`, `minimal`, `low`, `medium`, `high`,
  `xhigh`, `max`): anything outside it is replaced with `medium` and logged as a
  warning rather than refused. A value on that list that the selected model does
  not accept is not sent: the request goes without it, with a line in the log.
- **`validation` and `confidence` exist only on the two calls that assign a
  class** — `combined.llm` and `split_then_classify.section_classification.llm`.
  Their confidence prompts are spliced into the call's own task prompt.
  `combined.llm` carries four (`task_prompt_topk`, `task_prompt_verbalized`, and
  the `_packet` variants used at packet granularity). Section classification
  carries only `task_prompt_topk` and `task_prompt_verbalized`, because it is one
  call per section that always returns one class, so the per-segment `_packet`
  variants would never be read.
- **`fallback_class` should be `unclassified` or one of your classes.** The
  built-in value is `unclassified`. Any other string is stored as written, and a
  page given it has no extraction schema, so nothing is extracted from it;
  `idp-cli config-validate` warns when the fallback names no configured class
  (comparing names exactly, and suggesting the nearest class name), without
  failing validation, so the configuration still uploads. Pointing it at one of your own
  classes is supported and means extraction then runs that class's schema over a
  document whose class could not actually be decided — which may be what you
  want, or may not.

For how to **choose** between the strategies, the granularities,
`boundary_hints`, the window settings and `pages`/`k` — with the measured cost
and accuracy figures behind each — see
[Classification](./classification.md#choosing-granularity-modality-and-strategy).
The authoritative list of every key with its shipped default and an inline
rationale is
`lib/idp_common_pkg/idp_common/config/system_defaults/base-classification.yaml`;
for the prompts it holds a reference to each prompt's own file, listed under
[Default prompts](./classification.md#default-prompts).

## Section Splitting

Pipeline mode offers three values for how classified pages are grouped into document sections. They are set with the `classification.document_shape.sectionSplitting` configuration field, which applies identically under both classification strategies:

### Available Values

- **`disabled`**: Treats the entire document as a single section. At **either**
  granularity its class comes from a page-weighted vote across the segments that
  were detected — each segment casts one vote per page it covers — counting only
  segments carrying a class the configuration defines. A tie goes to the earliest
  segment carrying a tied class, and the first segment's class is used only when
  no segment carries a configured class at all. Simplest approach for
  documents that are not packets.
  
- **`page`**: Creates one section per page, preventing automatic joining of same-class pages into one section. Useful for deterministic processing of documents containing multiple forms of the same type (e.g., multiple W-2s, multiple invoices in one packet).
  
- **`llm_determined`** (default): Uses whatever boundary signal the active call
  produces — a per-page `start`/`continue` verdict at page granularity, and a
  `segments` array of page ranges at packet granularity or from the
  splitting call of the split-then-classify strategy. Best for complex scenarios where section boundaries are not
  obvious.

⚠️ **`disabled` and `page` are assertions, not preferences.** They replace
boundary detection with a claim about the document rather than nudging the model, and
nothing downstream recovers if the claim is wrong: a packet of eight forms
declared `disabled` becomes one section with one extraction over all of it. They
are also the only two values that let a single-class configuration, or a
document-name regex match, skip the model call entirely on a multi-page
document — under `llm_determined` that call still runs, because the class may be
known while the boundaries are not. A single-page document skips the call under
`llm_determined` as well, since one page cannot be split. See
[Classification](./classification.md#what-decides-the-choice) for which to pick.

### Configuration Example

```yaml
classification:
  document_shape:
    sectionSplitting: page  # or "disabled", "llm_determined"
```

### Use Cases

- **Single-Section Documents**: Use `disabled` for simplicity
- **Multiple Same-Type Forms**: Use `page` for deterministic splitting (resolves Issue #146)
- **Complex Packets**: Use `llm_determined` for intelligent section boundary detection

For more details on the classification strategies, the two granularities and section splitting, see [classification.md](classification.md).

### Page Limit Configuration

For a document you know is one section, classify only its first pages:

```yaml
classification:
  document_shape:
    sectionSplitting: disabled          # one section per document
    maxPagesForClassification: "3"      # "ALL" (default) or "1", "2", "3", "5", "10"
```

**Behavior:**
- **"ALL"** (default): Uses all pages for classification
- **Numeric value**: Classifies only the first N pages, then applies their
  majority class to every page of the document as one section

The limit applies only with `sectionSplitting: disabled`. With boundary detection
on it is ignored, with a warning in the classification log: a limit there would
collapse only documents longer than N while sectioning shorter ones normally, so the
same setting would give different answers for different documents in one run.

**Use Cases:**
- Performance optimization for large documents
- Cost reduction for documents with consistent patterns
- Simplified processing for homogeneous document types

## Prompt Preview

The Configuration page's **Preview prompts** button opens a prompt preview that renders each step's prompt with your configuration values filled in. The step list follows the strategy you selected: under `combined` it offers one classification step, and under `split_then_classify` it offers a splitting step and a section classification step instead, alongside Extraction, Confidence Assessment and Summarization. This is useful for optimizing document class schemas and prompt templates — you can see how your class names, descriptions and JSON Schema attributes render into the prompt, and which placeholders a step leaves empty because it does not send them. Read it as what a step includes rather than as the exact bytes of the request. See [web-ui.md](web-ui.md#prompt-preview) for details.

## A `%` in a prompt is literal text

Prompt templates are filled in by name — `{DOCUMENT_TEXT}`, `{DOCUMENT_CLASS}`
and the other placeholders each page lists — and every other character is passed
through as written. So "answer only when you are over 90% confident" and "95%
certainty" mean what they say, and need no escaping. The same holds for a
`%`-shaped sequence that is not an IDP placeholder, such as `%(FOO)s` or `100%s`:
those are prompt text, not substitutions. A doubled `%%` is accepted too and
renders as a single `%`.

A `{NAME}` the step does not recognise is also left as written rather than
emptied, so a prompt can refer to literal brace-wrapped text.

## Comments in a prompt

A prompt template can document itself with comments written as `{# ... #}`. They are
removed when the processing steps load their configuration, so no comment text
reaches the model:

```yaml
task_prompt: |-
  {# Must return JSON with "class" and "document_boundary".
     Placeholders: {CLASS_NAMES_AND_DESCRIPTIONS}, {DOCUMENT_TEXT}, {DOCUMENT_IMAGE}. #}
  <task-description> Classify the page. </task-description>
  ...
```

- A comment runs from `{#` to the next `#}` and can span several lines.
- A line that holds only a comment is removed together with its line break, so
  commenting a prompt does not add blank lines to it.
- A `{#` with no closing `#}` is not a comment and is sent as written.
- A placeholder or `<<CACHEPOINT>>` written inside a comment does not count:
  `idp-cli config-validate` and the processing steps judge the prompt without its
  comments, so a placeholder that appears only in a comment is reported missing.
- The comments stay in the stored configuration: the configuration editor, the
  Prompt Preview's Raw Template tabs and `idp-cli config-download` show them, and the
  rendered Prompt Preview shows the prompt as sent, without them.
- Values filled into a prompt are never touched, so a document whose own text
  contains `{#` is sent unchanged.
- In a folded YAML block (`>-`), leave a blank line after a comment that starts the
  prompt. Without it YAML folds the comment into the first line of text, and the
  prompt is sent starting with a space.
- Code that builds a configuration itself and hands it straight to a service (a
  notebook or script, rather than the deployed stack) should load it with
  `idp_common.config.get_config`, or pass it through
  `idp_common.prompt_comments.strip_prompt_comments_in_config` first, rather than
  relying on the service. Classification, extraction and assessment remove
  comments from a configuration handed to them, and few-shot example prompts are
  stripped where they are built; the other services remove them from task
  prompts only, so a system prompt written with comments would otherwise be sent
  with them.
- **Upgrading.** `{#` followed later by `#}` was not special before, so a stored
  prompt that already contains that pair (for example an example in Jinja syntax)
  now has the text between them removed from what is sent. Search your
  configuration for `{#` before upgrading, and rewrite any such text, for example
  as `{ #`.

Comments work in every prompt field (OCR, classification, extraction,
confidence, summarization, rule validation, evaluation, discovery and chat) and to
the prompt keys of a class schema, such as `x-aws-idp-class-prompt`. The default
classification prompts use comments to state their contract: the output each must
ask for, the placeholders it can use, and where `<<CACHEPOINT>>` goes.

## Prompt Optimization

### Bedrock Prompt Caching

The solution supports Bedrock prompt caching of the static portion of a prompt, which can lower its cost. It applies to the classification, extraction, assessment and summarization calls.

#### How It Works

Insert a `<<CACHEPOINT>>` delimiter in your prompt to separate static (cacheable) content from dynamic content:

```yaml
extraction:
  task_prompt: |
    You are an expert document analyst. Follow these rules:
    - Extract exact values from the document
    - Preserve formatting as it appears
    
    <<CACHEPOINT>>
    
    Document to process:
    {DOCUMENT_TEXT}
```

Everything **before** the `<<CACHEPOINT>>` delimiter is cached and reused across similar requests, while content after it remains dynamic. On Claude models a cached prefix read again within five minutes is billed at a tenth of the input price (a twentieth on Claude Sonnet 5.5, Opus 5.5, Sonnet 5.6 and Opus 5.6), but a prefix below the model's minimum (below) is never cached, and a prefix written and not read again costs about 25% more than an uncached one ([prompt caching study](./benchmarking/studies/prompt-caching.md)). No benchmark in this repository has measured caching's effect on response time.

#### Best Practices

1. **Place Static Content First**: Instructions, rules, schemas, and examples should come before the cachepoint
2. **Dynamic Content Last**: Document text, images, and variable data should come after the cachepoint
3. **Cache Hit Optimization**: Keep static content consistent across requests for maximum cache utilization

#### Benefits

- **Cost**: A cache read is billed at 0.1× the input price on most Claude models, 0.05× on Claude Sonnet 5.5, Opus 5.5, Sonnet 5.6 and Opus 5.6, and 0.25× on Nova (per-model rates are in `config_library/pricing.yaml`). A cache write is billed at 1.25× on Claude models and at no charge on Nova, so on Claude a prefix that is written and not read again within five minutes costs more than no caching ([prompt caching study §3](./benchmarking/studies/prompt-caching.md#3-the-cache-write-premium-on-a-document-processed-once))
- **Share of the bill**: Only the prefix is discounted. On the `ocr-benchmark` corpus the prefix was about 1,000–2,900 of roughly 7,800 input tokens per document, so the discount applies to that fraction of the input rather than to the whole bill ([prompt caching study §6](./benchmarking/studies/prompt-caching.md#6-end-to-end-effect-on-cost))
- **Where it matters most**: long system prompts or few-shot examples, where the prefix is a large share of each request

#### Minimum cacheable prefix — per model, and not monotonic

A `<<CACHEPOINT>>` only creates a cache entry if the prefix before it clears the
model's **minimum cacheable prefix**. Below it Bedrock reports `cacheWrite = 0` and
`cacheRead = 0`, raises nothing, and bills the prefix at full input price on every
request. The minimum is model-dependent and **newer is not safer**:

| Model | Minimum cacheable prefix |
|---|---:|
| Claude Opus 5, Opus 5.5, **Opus 5.6**, Fable 5, **Haiku 5.5**, **Sonnet 5.5**, **Sonnet 5.6** | 512 tokens |
| Claude **Sonnet 5**, Sonnet 4.6, Sonnet 4.5, Sonnet 4, Opus 4.8, Opus 4.1, Opus 4, 3.7 Sonnet | 1,024 tokens |
| Claude Opus 4.7 | 2,048 tokens |
| Claude Opus 4.6, Opus 4.5, **Haiku 4.5** | **4,096 tokens** |
| Amazon Nova | ≤ 355 tokens (below any shipped class) |

Measured across the shipped presets, 25% of classes never cache on the 1,024-token
tier and **none** do on Haiku 4.5 — choosing Haiku 4.5 to save money on extraction
gets you no caching at all, with no indication of it in the response.

Note the two Haikus sit at opposite ends of this table, so "Haiku" is not a tier.
Haiku 5.5's minimum is 512 tokens — the lowest here, 8x below Haiku 4.5's — which
makes it the one cheap model where caching is worth configuring rather than written
off: a class that never cached on Haiku 4.5 may well cache on it.

**Nor is a version number a tier.** The two Sonnets are in different rows above:
Sonnet 5.5 caches from 512 tokens and Sonnet 5 from 1,024. So the 25% of shipped
classes that never cache on the 1,024-token tier is a figure about Sonnet 5, not
about Sonnet 5.5 — on which some of those same classes do cache. If you are
switching between the two, re-run `idp-cli config-validate`: its per-class warning
is computed against the configured model's own minimum, so the answer changes with
the model and not only with the prompt.

`idp-cli config-validate` (and the SDK validate operation) now **warns per class**
when a Simple-mode extraction prompt prefix — system prompt plus the task prompt up
to the marker, with the class schema substituted — is under the configured extraction
model's minimum, naming both numbers. The estimate is chars/4, accurate to about
±10% against Bedrock's own count on the surveyed classes, so a class whose estimate
lands within 10% of the minimum is reported as "may not cache" rather than declared
safe. Remedies: add real field descriptions to the class (which also helps
extraction), pick a model with a lower minimum, or turn caching off (below).

What the warning does **not** cover, deliberately: the classification, assessment
(confidence) and rule-validation prompts, which also carry `<<CACHEPOINT>>` markers
and keep them regardless of the setting below; the Advanced (agentic) extraction
path, whose prefix is the agent's own system prompt; the forced-tool `toolSpec` and
the multi-instance detection probe (both off by default, both make the real prefix
*longer*, so the estimate errs toward warning); application inference-profile ARNs
(not resolved to a base model, so no warning); and the newer tokenizer introduced
with Claude Opus 4.7 and shared by Opus 4.8, Opus 5, Opus 5.5 and Fable 5, which
produces up to
about 1.35× the tokens the estimate assumes — again in the direction of a spurious
warning, never a missed one.

#### Turning caching off (`extraction.prompt_cache: off`)

A cache **write** is billed at 1.25× input price and only pays back when a second
request with the same prefix arrives inside the 5-minute TTL — break-even is exactly
the second request. A deployment that processes one document of a class per TTL
pays about **+25% on the prefix for nothing**. Decline it with:

```yaml
extraction:
  prompt_cache: off     # auto (default) | off
```

`off` sends no cache points on either extraction path (Simple and Advanced) and
suppresses the validation warning above. The setting is also in the Web UI under
**Configuration → Extraction → Prompt caching**. A bare `off` in YAML parses as the
boolean `false`; both spellings (and `"off"` quoted) are accepted. It applies to
**extraction only**: classification, assessment and rule-validation prompts keep
their cache points.

#### Reading cache efficiency back (per phase and per class)

Cache read and write tokens have always been metered and priced, but a row of numbers
does not say whether the cache point did anything. The product now classifies them
into one of six states wherever they are shown (the literal value, as stored in the
section result and the Athena columns, in parentheses):

| State | Meaning | What to do |
|---|---|---|
| **caching** (`caching`) | Reads are landing; the ~0.1× read price applies to the prefix (the read share is shown) | Nothing |
| **write-only** (`write-only`) | Writes with no reads: paying 1.25× on the prefix and collecting nothing | Expected when a class is processed once per 5-minute TTL; a low-volume deployment can set `prompt_cache: off` |
| **never cached** (`never-cached`) | Reads and writes are both zero although a cache point reached a model that supports it: the cache point is inert | The prefix is below the model's minimum (named); run `idp-cli config-validate` for the per-class estimate, add real field descriptions, or pick a model with a lower minimum |
| **off** (`disabled`) | `extraction.prompt_cache: off`, so zero/zero is the intended outcome | Nothing |
| **no cache point** (`no-cache-point`) | No cache point reached the model: the prompt has no `<<CACHEPOINT>>` marker, or the model is not one the client sends cache points to (Claude still reports `cacheReadInputTokens: 0` in that case, so the counts alone cannot tell this from *never cached*) | Add a marker, or nothing if caching was not wanted |
| ↳ **on an implicit-caching model** | Same state, different meaning — and the report says so explicitly. OpenAI GPT-6 Astra (Converse) and GPT-5.4 / GPT-5.5 (bedrock-mantle) cache **without** a `cachePoint` block, so this state is the normal, healthy one for them and does **not** mean caching is unavailable. Astra in fact *rejects* an explicit cache point. Expect the state to become `caching` once a prefix is seen a second time within the TTL. GPT-5.6 Sol/Terra/Luna are **not** in this set: their caching is explicit, driven by a `<<CACHEPOINT>>` marker the client translates into a Responses-API breakpoint (see [OpenAI models](./openai-models.md#gpt-5x-prompt-caching)), so for them the generic row above applies and the remedy is to add a marker | Nothing — do not add a `<<CACHEPOINT>>` marker for Astra or GPT-5.4/5.5 |
| **no cache data** (`no-cache-data`) | The backend reported no cache units at all (a LambdaHook, a model without them) | Nothing can be concluded |

Measured reads or writes always win over the configuration flag: if tokens were cached,
the state says so. The view is in three places:

- **Per phase — Web UI document panel, cost table.** Each phase's subtotal row (OCR,
  Classification, Extraction, Summarization…) carries the verdict for that phase; hover
  for the token counts. Derived from the document's metering map, which is keyed by
  phase and model, so this level cannot tell an inert cache point from one that was
  never sent, and says so; each context is matched exactly, so escalation calls have
  their own row. The `extraction.prompt_cache` knob is only mentioned on the
  Extraction row, since it governs nothing else.
- **Per class — Web UI section Processing Report tab, "Processing Path".** The section's
  own cache read / written / uncached input tokens and request count, the state, and for
  *never cached* the model's minimum cacheable prefix. The same line is in the text
  report. The source is `metadata.prompt_cache` in the section's `result.json`,
  recorded by the extraction service before the section's metering is folded into the
  document total (extraction only, including escalation calls). Whether a cache point
  reached the model is known here (marker present after the knob, and a supported
  model; an inference-profile ARN counts as unknown), which is what separates *no
  cache point* from *never cached*.
- **Per class across documents — Athena.** Because the section result is flattened into
  the `document_sections_<class>` tables, the same fields are queryable as
  `"metadata.prompt_cache.state"`, `"metadata.prompt_cache.read_share"`,
  `"metadata.prompt_cache.cache_read_input_tokens"` and so on; see the sample query in
  [reporting-database.md](reporting-database.md#prompt-cache-efficiency-per-class).

For pricing details on cached tokens, see [cost-calculator.md](cost-calculator.md).

## Regex-Based Classification (pipeline mode)

Pipeline mode supports optional regex patterns in document class definitions for performance optimization and deterministic classification when patterns are known. Blueprint mode does not inherit the classification defaults these settings belong to, so they have no effect there.

### Configuration

Add regex patterns to your class definitions:

```yaml
classes:
  - name: W2 Tax Form
    description: IRS Form W-2 Wage and Tax Statement
    document_name_regex: "^w2_.*\\.pdf$"  # Matches filenames starting with "w2_"
    document_page_content_regex: "Form W-2.*Wage and Tax Statement"
    
  - name: Invoice
    description: Commercial invoice
    document_name_regex: "^invoice_\\d{6}\\.pdf$"  # Matches invoice_123456.pdf
    document_page_content_regex: "^INVOICE\\s+#\\d+"
```

### Classification Logic

1. **Document Name Matching**: If `document_name_regex` matches the document filename, all pages are classified as that type without LLM processing
2. **Page Content Matching**: At page granularity, if `document_page_content_regex` matches page text, that page is classified without LLM processing
3. **Fallback**: If no regex matches, standard LLM classification is used

### Benefits

- **Performance**: Significant speed improvements by bypassing LLM calls for known patterns
- **Cost Savings**: Reduced token consumption for documents matching regex patterns
- **Deterministic**: Consistent classification results for known document patterns
- **Backward Compatible**: Seamless fallback to LLM classification when patterns don't match

### Monitoring

The system logs INFO-level messages when regex patterns match, providing visibility into optimization effectiveness.

For examples and demonstrations, see the `step2_classification_with_regex.ipynb` notebook.

## OCR Backend Configuration (pipeline mode)

Pipeline mode supports multiple OCR backend engines for flexible document processing. Blueprint mode runs its own integrated OCR and does not inherit the `ocr` defaults, so these settings apply only when `use_aws_blueprints` is false:

### Available Backends

- **Textract** (default): AWS Textract with advanced feature support (TABLES, FORMS, SIGNATURES, LAYOUT). Cheapest for raw text (~$1.50/1K pages); TABLES +$15/1K, FORMS +$50/1K.
- **BDA**: Amazon Bedrock Data Automation "standard output" used as a pure OCR engine — reading-order markdown with **tables and layout** plus word-level confidence/bounding boxes in one call, flat **$10/1K pages**. Auto-enables the agentic extraction table tool. Best for table-heavy documents and predictable pricing without composing Textract features. (Distinct from the whole-pipeline Blueprint mode `use_aws_blueprints`, which also does classification/extraction.)
- **Bedrock**: LLM-based OCR using Claude/Nova models with customizable prompts for better handling of complex documents
- **None**: Image-only processing without OCR (useful for pure visual analysis)

### Configuration Example

```yaml
ocr:
  backend: textract  # or "bda", "bedrock", "none"

  # Textract features. DEFAULT: TABLES + LAYOUT + SIGNATURES (see trade-off below).
  features:
    - name: TABLES
    - name: LAYOUT
    - name: SIGNATURES
  # Textract only. Follow text Textract read as handwriting with "(HANDWRITING)"
  # in the page text. Default false. See "Marking handwriting in the page text".
  mark_handwriting: false

  # For BDA backend (optional): use a specific standard-output SYNC project
  # instead of the per-stack <stackname>_OCR_StdOutput project the stack
  # provisions (delivered via the BDA_OCR_PROJECT_ARN env var).
  #
  # NOTE: backend "bda" is COMMERCIAL-PARTITION ONLY. GovCloud and China offer
  # Bedrock Data Automation but reject the SYNC document-modality project this
  # backend needs, so the stack does not create it there and the ARN is empty.
  # See docs/govcloud-deployment.md#bedrock-data-automation-as-the-ocr-backend.
  bda_project_arn: null

  # For Bedrock backend:
  model_id: us.anthropic.claude-sonnet-4-5-20250929-v1:0
  system_prompt: "You are an OCR expert..."
  task_prompt: "Extract all text from this document..."
  # Bedrock backend only. Checks each page for runaway output, retries it once
  # and repairs it. See "Runaway pages from Bedrock OCR".
  degenerate_page:
    enabled: true
    retry: true
    retry_temperature: 0.5
    retry_top_p: 0.9
    max_whitespace_run: 1000
    min_chars: 10000
    min_non_whitespace_ratio: 0.05
    max_compression_ratio: 50
```

### When to choose BDA vs Textract for OCR

- **BDA** — you want table-aware OCR (bank/brokerage statements, invoices) with a
  single flat per-page price and no feature tuning. One call returns markdown
  tables, layout, word confidence, and bounding boxes; per-page processing scales
  past BDA's ~10-page synchronous limit automatically.
- **Textract** — you need only raw text (much cheaper: ~$0.0015/page), or you
  already tune specific Textract features. For table-heavy docs, `TABLES` on
  Textract (~$0.015/page, with `LAYOUT` and `SIGNATURES` free alongside it) costs
  somewhat more per page than BDA ($0.01/page) up to 1M pages/month and the same
  above it (Textract's `TABLES` tier drops to $0.010); benchmark accuracy on your
  corpus rather than choosing on price alone.

### Textract features & the TABLES cost/accuracy trade-off

`ocr.features` selects which Amazon Textract analysis features run. The default is
**`TABLES` + `LAYOUT` + `SIGNATURES`** — of which only `TABLES` is billed (see
below).

- **`TABLES` is on by default because tables are common and the accuracy gain is
  large.** It makes Textract emit structured Table/Cell blocks (with per-cell text,
  confidence, and geometry) that linearize into clean Markdown pipe-tables for the
  agentic table parser — yielding more complete extraction *and* more accurate
  confidence/geometry on table-heavy documents. In validation on a 24-page
  brokerage statement, `TABLES` extracted **all 1,440 rows (every page)** while
  `LAYOUT`-only silently dropped ~5 pages (~300 rows) where the plain-text
  linearization mis-segmented the table.
- **Cost trade-off** (`TABLES` ≈ **$0.015/page**, with `LAYOUT` and `SIGNATURES`
  free alongside it, vs `LAYOUT`-only ≈ **$0.004/page** — ~3.75× on the Textract
  line item):
  - **Documents *with* tables:** the extra OCR cost is typically *more*
    cost-effective and scalable end-to-end — cleaner cell structure means fewer LLM
    extraction retries, fewer confidence truncations/re-batches, and less downstream
    correction than fighting a mis-linearized plain-text table.
  - **Documents *without* tables:** `TABLES` adds cost with no benefit. If your
    corpus is table-free (forms, prose, single-value docs), **remove the `TABLES`
    entry** to fall back to cheaper `LAYOUT`-only OCR.

Set `ocr.features` per configuration to match the documents each stack processes.

### The `SIGNATURES` feature

`SIGNATURES` is **on by default**, because signature presence is a common
extraction target (loan packages, tax forms, claims, consents) and it adds **no
Textract charge** in the default combination. The
[Textract pricing page](https://aws.amazon.com/textract/pricing/) states it
directly: *"Signatures feature is included free of cost with any combination of
Forms, Tables, Queries, and Layout"* — AWS emits no usage type at all for a feature
that is free in combination. Used **alone**, without any of those features,
`SIGNATURES` is billed at ~$0.0035/page.

With `SIGNATURES` enabled, Textract reports each region it believes contains a
signature, as a **detection confidence plus a bounding box** — not text. Those
detections reach the rest of the pipeline in three places:

- **Page text** (used by the extraction prompt and the Web UI markdown view) —
  the linearizer inserts an inline `[SIGNATURE]` token per detection, and an
  `OCR signature detections` block is appended listing each one's normalized
  position and confidence.
- **`textConfidence.json`** (used by the confidence/assessment prompt) — the same
  block, appended after the per-line confidence table.
- **`pageData.json`** — a `signatures` array, which the Web UI page viewer lists
  under **Signature detections** with a clickable bounding box and a
  colour-coded confidence.

**Read the confidence.** A detection is not proof of a signature: Textract will
flag a stray pen mark, smudge or scanning artifact, typically at *low*
confidence (single- or low-double-digit). The appended block reports each
detection's confidence band, its page position in left/right + upper/lower terms,
— because a bare `left=0.572` is not usable evidence in practice: on the form in
[#634](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/634)
both the extraction and the confidence model read that as *"the first (left)
signature box"* when the detection was in the right-hand cell.

#### Extracting a reliable signed/unsigned boolean

Measured on that form — an unsigned Form 4549 whose left signature cell holds only
a faint smudge, with a date filled in beside it (Claude Sonnet 4.5, temperature 0,
page images attached, repeated runs). Prose alone does not do it: descriptions
saying "smudges are not signatures" still returned `true`, as did few-shot examples
alone, and as did the detections block alone.

**What worked, 9/9 and then confirmed end-to-end on a live stack, is a description
that turns the detection confidence into an explicit decision rule.** Give the
boolean field a description along these lines:

> Does a handwritten signature (a person's name or initials) exist in the LEFT
> "Signature of taxpayer" box near the bottom of page 2? Decide with this rule, in
> order: (1) Look at the `--- OCR signature detections ---` block in the document
> text. It lists EVERY region the OCR engine flagged as a possible signature, each
> with a detection confidence from 0-100. (2) Answer false unless that block
> contains a detected region with confidence of 50 or higher that falls in the LEFT
> signature box (left half of the page). A confidence below 50 means a faint or
> ambiguous mark — a stray pen mark, smudge, speck or scanning artifact — and MUST
> be treated as NOT a signature. (3) If the block lists no region for that box,
> answer false. (4) A date in the adjacent Date column is NOT evidence of a
> signature; handwriting elsewhere is NOT evidence. (5) Only answer true when a
> qualifying detection (confidence >= 50) is present AND you can see a handwritten
> name or initials there. (6) IGNORE any inline `[SIGNATURE]` marker in the text:
> it is placed by reading order, so its position next to a field is NOT evidence
> that that field is signed — use ONLY the detections block. (7) A faint mark you
> can see does NOT override rules 2-3. When in doubt, answer false.

Rules 6 and 7 are the ones that made it deterministic. Without 6 the model latches
onto the inline token's accidental adjacency; without 7 it overrides the OCR
evidence with its own read of the smudge.

Two supporting measures, if you have them:

- **Keep `SIGNATURES` enabled** so the block exists at all — the rule above depends
  on it.
- **A few-shot example of the negative case** (the unsigned document *with* a date
  present) also works, and needs `{FEW_SHOT_EXAMPLES}` in the extraction
  `task_prompt` — present in the shipped prompts; a custom prompt must add it. See
  [few-shot-examples.md](few-shot-examples.md). Note that with examples but *no*
  detections block the false positive did not disappear, it **moved to the other
  taxpayer's field**: the model could tell a mark existed but not which cell owned
  it.

**If your corpus has no signature fields, remove the `SIGNATURES` entry.** Pages
with a detection (including false positives on stray ink) add a few prompt tokens
and an extra signal the model may over-read, for no benefit when nothing asks about
signatures. Removing it costs nothing, since the feature was free to begin with.

### Marking handwriting in the page text

Textract reads handwriting less accurately than print ("Smith" can come back as
"Smlth"), and it reports which is which for every word (`TextType`). The page text
that classification, extraction and summarization read (`pages/N/result.json`)
does not carry that, so a document with a printed form and a handwritten note on
the same page gives the model no way to prefer the printed value, short of the
page image.

`ocr.mark_handwriting: true` adds the missing signal. On each line, every run of
words Textract typed as handwriting is followed by `(HANDWRITING)`, and a short
note after the page text explains the marker and tells the model not to copy it into a value.
Abridged, with the blank lines between page-text lines left out:

```text
Account holder: Jane Smith
Jane Smlth (HANDWRITING)

--- OCR handwriting markers ---
Text followed by (HANDWRITING) was read from handwriting by the OCR engine. ...
```

Then say what to do with it in a field description or the extraction prompt:

```yaml
account_holder_name:
  type: string
  description: >
    Full name of the account holder. Use the name as printed on the document.
    Text marked (HANDWRITING) is more likely to be misread, so prefer a printed
    name over a handwritten one. If the name appears only in handwriting, use
    it, and do not include the (HANDWRITING) marker in the value.
```

This works without `{DOCUMENT_IMAGE}`, so it suits a profile that deliberately
never sends page images to a model.

**Scope and limits**

- **Textract only.** Only Textract's per-word `TextType` is read; with any other
  backend the setting is ignored and a warning is logged when the service starts.
  Textract recognises handwriting in English only (see
  [Textract Backend Language Limitations](languages.md#textract-backend-language-limitations)),
  so handwriting in other languages is not marked reliably.
- **Per run of words, per line.** Textract types each word, so on each OCR line
  the marker follows the last word of each run of handwritten words. On a line
  that mixes a printed label with a handwritten value (`Name: Smlth`), only the
  value is marked. A handwritten paragraph of three lines carries three markers,
  one per line. Handwriting inside a table cell or form value is marked as well.
- **Markers can land mid-sentence.** The page text is reflowed by the layout
  analysis, so a marker follows the run it belongs to, not the end of a sentence.
  When layout analysis splits one handwritten line across two table cells, only
  the cell holding the end of the run carries the marker.
- **Every step that reads page text sees it,** including classification,
  summarization, Chat with Document and the Markdown text on the Document
  Details page. This is deliberate: one marked copy of the text, rather than a second extraction-only
  copy. Evaluation compares extracted values, not page text, so baselines are
  unaffected unless a model copies the marker into a value; the note on the
  page asks it not to.
- **Page content regexes ignore the markers.** A
  `x-aws-idp-document-page-content-regex` is matched against the page text with
  the `(HANDWRITING)` markers and the handwriting legend removed, in all three
  places that read it:
  [page-level classification](classification.md#page-content-regex-page-granularity),
  a [policy class](rule-validation.md#policy-classes) in rule validation, and a
  page type under `x-aws-idp-page-types` in
  [missing-page handling](missing-page-handling.md).
  Write a pattern for the page as printed, with no allowance for the marker. One
  difference remains inside Markdown tables: a marked cell widens its column, so
  the padding spaces between cells differ with the setting on. A pattern that
  spans table cells should match whitespace with `\s+` rather than a fixed run of
  spaces. The signature-detection note
  that the `SIGNATURES` feature appends is not removed, so a pattern can still
  match it, as before this setting existed.
- **The OCR Lines pane shows no marker.** The page viewer's OCR Lines pane reads
  `pageData.json`, which is built from the unmarked blocks. Its per-line
  `textType` is read from the LINE block, which Textract does not generally
  populate ([Lines and words of text](https://docs.aws.amazon.com/textract/latest/dg/how-it-works-lines-words.html) shows `TextType` on the WORD
  blocks), so it is usually empty for Textract pages as well.
- **Token cost.** Each marker adds a few tokens, and the note adds a few dozen
  tokens to each page that has handwriting. Pages without handwriting are
  unchanged.
- **Table parsing.** A handwritten table cell reads `329.00 (HANDWRITING)` in the
  page text, but the agentic `parse_table` tool removes the markers and legend
  before parsing, so its rows, and the values `map_table_to_schema` writes from
  them, carry the bare value.
- **Unchanged files.** `rawText.json` is the unmodified Textract response, and
  `textConfidence.json` and `pageData.json` are not changed by this setting.
- **Takes effect when OCR runs.** Documents already processed keep their page
  text until reprocessed from the OCR step.
- **Not a guarantee.** The setting only makes handwriting visible. Whether a model
  then prefers the printed value depends on the prompt; check it on your own
  documents.
- **The marker is plain text.** A document can itself contain the text
  `(HANDWRITING)` or a copy of the note, and the model cannot tell those apart
  from the ones OCR added. A document could therefore make printed text look
  handwritten, or the other way round. Do not rely on the marker as a security
  control; the signature-detection note has the same property.

### Runaway pages from Bedrock OCR

A model transcribing a page with the `bedrock` backend can fall into a loop and
repeat one token until `ocr.max_tokens` stops it. The case measured with Nova 2 Lite
was a table header followed by almost a million spaces, on 26 of 40 identical calls
for one page. Unchecked, that text becomes the input of classification and extraction: the
document it came from cost about 2.5 times as much and was sometimes split into two
sections.

Every Bedrock OCR answer is checked against `ocr.degenerate_page`, which the configuration editor shows under **OCR → Runaway page checks** when the backend is `bedrock`:

| Setting | Default | What it does |
|---|---|---|
| `enabled` | `true` | Turns the checks on. When off, every answer is kept as returned. |
| `retry` | `true` | Reads a degenerate page once more, which costs one more page call. |
| `retry_temperature` | `0.5` | Temperature of that retry. The page call uses 0.0, and the same request sent again usually runs away again (10 of 13 measured retries); at 0.5 the retry was clean in 10 of 15. |
| `retry_top_p` | `0.9` | `top_p` of that retry (the page call uses 0.1). |
| `max_whitespace_run` | `1000` | Longest run of whitespace a page may contain. Real pages measure under 300. |
| `min_chars` | `10000` | Pages shorter than this are judged on whitespace runs only. |
| `min_non_whitespace_ratio` | `0.05` | Lowest non-whitespace share a long page may have. Real pages measure 0.28 or more. |
| `max_compression_ratio` | `50` | A long page that compresses more than this and ran to the output cap is reported as a repetition loop. Real pages measure under 10. |

If the retry is clean, it is used. If it is not, whitespace runs longer than
`max_whitespace_run` are collapsed to one separator, with every other character
kept, and the document gets an `ocr_page_degenerate` warning naming the page, shown
in the Document Details panel. The page is still incomplete, because the model
stopped before the rest of it, so check it against its image or reprocess the
document. A repetition loop is reported but its text is left as returned.

The runaway call itself still runs to `ocr.max_tokens`, because Bedrock does not
accept a whitespace stop sequence. The details and measurements are in the
[OCR module README](../lib/idp_common_pkg/idp_common/ocr/README.md#degenerate-llm-ocr-pages).

### Bedrock OCR Benefits

- Better handling of complex layouts and tables
- Customizable extraction logic through prompts
- Layout preservation capabilities
- Support for documents with challenging formatting

For more details on OCR configuration and feature selection, see the pattern-specific documentation.

## Custom Prompt Lambda (pipeline mode)

Pipeline mode supports injection of custom business logic into the extraction process through a Lambda function. The setting carries no mode guard of its own, but it is read only on the LLM extraction path, which Blueprint mode does not run — so setting it on a Blueprint-mode configuration has no effect.

### Configuration

Add the Lambda ARN to your extraction configuration:

```yaml
extraction:
  custom_prompt_lambda_arn: arn:aws:lambda:us-west-2:123456789012:function:GENAIIDP-MyCustomLogic
```

### Lambda Interface

Your Lambda receives:
- All template placeholders (DOCUMENT_TEXT, DOCUMENT_CLASS, ATTRIBUTE_NAMES_AND_DESCRIPTIONS, DOCUMENT_IMAGE)
- Complete document context
- Configuration parameters

The Lambda should return modified prompt content or additional context.

The Lambda is not applied to a sharded Advanced section: it returns content for the
whole section, and each shard is built from the class or configured extraction prompt
instead. The Lambda is still invoked for such a section, and what it returns is
discarded. See [Custom prompt generator Lambda](extraction-and-confidence.md#custom-prompt-generator-lambda).

### Use Cases

- Document type-specific processing rules
- Integration with external systems for customer configurations
- Conditional processing based on document content
- Regulatory compliance and industry-specific requirements

### Requirements

- Lambda function name must start with `GENAIIDP-` prefix for IAM permissions
- Function must handle JSON serialization for image URIs
- Implement comprehensive error handling (fail-fast behavior)

### Demo Resources

See `notebooks/examples/demo-lambda/` for:
- Interactive demonstration notebook (`step3_extraction_with_custom_lambda.ipynb`)
- SAM deployment template for example Lambda
- Complete documentation and examples

For more details, see [Extraction & Confidence](extraction-and-confidence.md).

### Making a truncated list fail the section (`extraction.row_shortfall_action`)

Extraction compares the rows it returned for a list field with the rows in the section's own
OCR tables *of the same width*. When those tables hold at least 30 rows and fewer than half
came back, that is recorded as `extraction_rows_below_ocr_estimate`. Like every other
processing issue it does not change the document's status, so a document carrying 3% of a
long table reports `COMPLETED` — and a truncated run is *cheaper* than a complete one, so
neither status nor cost flags it. This setting is how a deployment changes that:

```yaml
extraction:
  row_shortfall_action: warn     # warn (default) | fail
```

Under `fail`, the partial rows, the issue and the processing report are written to the
section's `result.json` first and the section then fails, so the failure costs the claim of
success and not the data. It changes only what the shortfall costs, never when it is
detected, and it applies to both Simple and Advanced extraction.

⚠️ **`fail` is opt-in for a reason and needs a check first.** Matching is on width alone and
matched tables are summed over the whole section, so a 2- or 3-property array that models an
entity *group* rather than table rows collects evidence that has nothing to do with it —
and the two shapes are structurally identical. In the default preset a fully correct
extraction of `Bank-Statement.account_summary` (2 properties, 5 rows) scores 0.13, because a
monthly statement's 31-row two-column Daily Balance table is summed into its evidence. Nine
such fields ship in the config library. Before turning `fail` on, confirm every
array-of-object field in your classes models table rows and that no unrelated table in the
same section shares a width with one. It is the right setting for a corpus of long
transaction lists, which is what it was built for. Editable in the Web UI under
**Configuration → Extraction → Truncated list outcome**; the shapes to check are listed in
[Extraction & Confidence](extraction-and-confidence.md#why-fail-is-opt-in-and-what-to-check-before-turning-it-on).

### Tiered Models (Validation + Escalation)

Extraction supports a **cost-tiered** strategy: extract with a fast/cheap model, then automatically re-extract only the fields that fail schema validation with a stronger model. This is configured under `extraction.validation`:

```yaml
extraction:
  model: us.amazon.nova-pro-v1:0          # fast/cheap primary extractor
  validation:
    enabled: true                          # on by default since config format 0.7
    fail_action: escalate                  # default is 'warn' (free); escalate costs money
    escalation_model: us.anthropic.claude-opus-4-8   # stronger tier, used only on failure
```

> **Moved in config format 0.7.** This block was `extraction.agentic.validation`. It now lives at
> `extraction.validation` because Simple extraction runs the same validate-and-retry
> path, so the setting is no longer agentic-only. Stored configurations are migrated
> automatically on read — no action is required.

When validation fails, only the failing top-level fields are re-extracted with `escalation_model` (a per-class `x-aws-idp-extraction-escalation-model` override takes precedence) and merged back — typically a small fraction of documents, so the stronger model's cost is incurred only where it's needed. See [Schema validation and model escalation](extraction-and-confidence.md#schema-validation-and-model-escalation) for the full feature, including the deterministic table-parsing tool, the completeness heuristic, and sharding for large documents.

> Validation and escalation are editable in the Web UI under **Configuration → Extraction → Schema Validation & Escalation**; the Advanced-mode options (table parsing, sharding) are under **Advanced extraction settings**. Sub-options are progressively revealed as you enable each feature.

> **Deprecated:** the older `extraction.agentic.review_agent` / `review_agent_model` fields are no-ops retained only for backward compatibility — use `extraction.validation` + `escalation_model` above instead.

## Cost Tracking and Optimization

The solution includes built-in cost tracking capabilities:

- **Per-document cost metrics**: Track token usage and API calls per document
- **Real-time dashboards**: Monitor costs in the CloudWatch dashboard
- **Cost estimation**: Configuration includes pricing estimates for each component

For detailed cost analysis and optimization strategies, see [cost-calculator.md](cost-calculator.md).

## Image Processing Configuration

The solution supports configurable image dimensions across all processing services (OCR, classification, extraction, and assessment) to optimize performance and accuracy for different document types.

### New Default Behavior (Preserves Original Resolution)

Empty strings or unspecified image dimensions preserve the original document resolution.

```yaml
# Preserves original image resolution (recommended for high-accuracy processing)
classification:
  combined:
    llm:              # each classification call has its own image block
      image:
        target_width: ""     # Empty string = no resizing
        target_height: ""    # Empty string = no resizing

extraction:
  image:
    target_width: ""     # Preserves original resolution
    target_height: ""    # Preserves original resolution

  confidence:
    image:
      target_width: ""   # No resizing applied
      target_height: ""  # No resizing applied
```

⚠️ The confidence-assessment image block is `extraction.confidence.image`. A
top-level `assessment:` block is **removed outright** by the v0.5 → v0.6
migration, with no warning, so dimensions written there are discarded silently.

### Custom Image Dimensions

You can still specify exact dimensions when needed for performance optimization:

```yaml
# Custom dimensions for specific requirements
classification:
  combined:
    llm:
      image:
        target_width: "1200"   # Resize to 1200 pixels wide
        target_height: "1600"  # Resize to 1600 pixels tall

# Performance-optimized dimensions
extraction:
  image:
    target_width: "800"    # Smaller for faster processing
    target_height: "1000"  # Maintains good quality
```

### Image Resizing Features

- **Aspect Ratio Preservation**: Images are resized proportionally without distortion
- **Smart Scaling**: Only downsizes images when necessary (scale factor < 1.0)
- **High-Quality Resampling**: Better visual quality after resizing
- **Original Format Preservation**: Maintains PNG, JPEG, and other formats when possible

### Effective per-image budget: 3.75 MiB, enforced post-base64

Amazon Bedrock rejects any single image over **5 MiB** — and it measures the
**base64-encoded** payload, not the stored bytes. The effective budget for a stored
page image is therefore **3.75 MiB (3,932,160 bytes)**, and any image over it fails
the whole request with `ValidationException: image exceeds 5 MB maximum`, which on a
document means a hard `FAILED` status at the extraction (or classification) step.
The Converse API also rejects any image over **8,000 px** on a side regardless of size
(this applies to every model routed through Converse, not only Claude).

Because the defaults above preserve original resolution, a high-resolution page image
**uploaded as PNG or JPEG** is stored as-is and can cross that budget — that is the case
measured in #778 (source PNGs of 3.8–5.4 MB). PDF pages are rendered by the OCR step and
stored as JPEG, which rarely approaches the limit even at `ocr.image.dpi: 300`. The
pipeline now
**downscales such an image to fit, proportionally, in as few passes as possible**
(same format first; lossless formats fall back to JPEG only if they still do not
fit) instead of failing the document, logs a `WARNING` naming the sizes, and — for
extraction — records the reduction per page under the section's
`metadata.image_downscale` so a page the model saw at lower resolution than stored
is auditable. To avoid the downscale (and the warning) on every request, set
`target_width` / `target_height` so pages render inside the budget. See
[#778](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/778).

### A page more than 20 times as long as it is wide is padded

A model can also reject an image for its shape. Amazon Nova refuses an image whose
long side is more than **20 times** its short side, with `ValidationException: The
aspect ratio of the provided image must be a maximum of 20:1`. Resizing keeps the
aspect ratio, so downscaling cannot fix it: such a page, a long stitched scan or a
continuous strip printout, failed on every attempt. In confidence assessment that
meant the assessment of the section holding the page failed.

The pipeline now **pads the short side of such a page with white**, before any
other fit, and logs a `WARNING` naming the page (in extraction and assessment) and
its ratio. A page beyond 20:1 is padded to 19:1, a margin that the rounding of a
later downscale (which shortens the short side by up to a pixel) cannot use up, and
a page that a downscale takes past 19:1, including one that started at or just
under 20:1, is topped up to 19:1 in the same step. A page within 20:1 that needs no
downscale is sent unchanged. Nothing is cropped or removed. The padding goes on the right of a tall page and the bottom of a wide one.
A page longer than the 8,000 px per-side cap is downscaled to the cap first and
padded at that size; that is the downscale it would have had anyway, because the
long side is the side every downscale is measured on, so padding does not lower the
resolution the model gets. Extraction records the change in the section's
`metadata.image_downscale`, with a `reason` that names the padding.

It applies to every model, because a page that far from an ordinary page's shape is
never an ordinary page, and to every step that prepares page images through the
shared image fit: classification, extraction (both modes), assessment, OCR with a
Bedrock model, few-shot examples, and class and rule discovery prompts. The
discovery agent and the embedding-based classifier prepare their images separately
and are not covered.

Two things to know:

- ⚠️ **Coordinates on a padded page refer to the padded image.** With
  `extraction.geometry.mode` set to `llm` or `llm_grounded`, the model returns
  bounding boxes relative to the image it saw, so a box on a padded page is
  offset along the padded side. The default `ocr_only` takes its boxes from OCR
  and is not affected.
- **The 20:1 figure comes from Amazon Nova's error message.** The Converse API
  reference does not list it, and it has not been measured against a live
  endpoint. It is the constant `BEDROCK_IMAGE_MAX_ASPECT_RATIO` in
  `idp_common.image`.

### A request with more than 20 page images caps every image at 2,000 px

The 8,000 px figure above is the **single-image** limit. A second, stricter limit
applies to the request as a whole: once one request carries **more than 20** image
blocks, every image in it must be within **2,000 px** per side, or Bedrock rejects
the request with `image exceed max allowed size for many-image requests: 2000
pixels`. `document` blocks count toward the 20 alongside images, and so do images
the agentic extraction tool returns mid-run.

This is what made a 21+ page section fail even though every page was individually
well inside 8,000 px
([#994](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/994)).
The pipeline now **detects the request shape and downscales the images to 2,000 px
itself**, logging one `WARNING` per request that says how many images were reduced.
Extraction records the reduction in the section's `metadata.image_downscale` as
before.

**Which page counts this affects depends on the extraction mode**, because the
limit binds on the images in one *request*, not on the section:

| Configuration | Downscales at |
|---|---|
| Simple (`extraction.mode: simple`) | 21 or more pages in the section |
| **Advanced, shipped defaults** (`max_concurrent_batches: 10`, `max_pages_per_shard: 5`) | about **101** or more pages |
| Advanced, `max_concurrent_batches: 5` | about 51 or more pages |
| Advanced, `max_concurrent_batches: 2` | about 21 or more pages |
| Advanced, `max_concurrent_batches: 1` (sharding off) | 11 or more pages |
| Advanced, a section that goes to one agent (its text within `single_agent_token_limit`, default 12,000, and its pages within the page rules in [Extraction and confidence](extraction-and-confidence.md)) | 11 or more pages, as with sharding off, because that section is not sharded |
| Advanced, `max_images_per_agent: 10` or lower | never — the request cannot reach 11 attached images |

Advanced mode halves whatever the per-request figure is, because the agent re-sends
its attached page images on every turn and its `view_image` tool can add a further
copy of a page to the same request: 11 attached pages can present 22 image blocks.
The estimate is deliberately pessimistic — some lost resolution is cheaper than a
rejected request.

Two things about the Advanced figures. `max_concurrent_batches` is a cap on the
number of shards as well as on parallelism, so raising it makes each request
*smaller* and the threshold *higher*; that is why the shipped default of 10 reaches
the clamp only on very long sections. And `max_pages_per_shard` is **not** a ceiling
on how many pages one request carries: when honouring it would need more shards than
`max_concurrent_batches` allows, the planner discards those ranges and repacks the
pages into exactly that many **token-balanced** groups, ignoring the page cap. Being
token-balanced rather than page-balanced, one text-heavy page can occupy a shard of
its own and leave the sparse pages crowded into another, so the page counts above
are approximate. They are approximate in one direction only: the pipeline derives
the bound from the worse of the planner's two regimes rather than from a formula,
so on a document with uneven — or entirely absent — text per page the clamp can
engage *earlier* than the table says, never later.

This also reaches stages other than extraction. Classification at packet
granularity (`classification.combined.granularity: packet`, or
`classification.split_then_classify.splitting.llm.granularity: packet`) sends up to
`window_pages` pages per request, so the downscale is reached only when that
setting is raised above 20 or set to `0`, which never windows and sends the whole
packet in one request. At the shipped `window_pages: 20` a packet is split into
windows before it reaches the threshold.

**What the re-encode costs.** It removes roughly 15% of the image tokens. Whether
that costs *accuracy* depends on the model: Claude 4.7+, Opus 5 and Sonnet 5
tokenize images on a high-resolution tier whose own target is about a 2,576 px long
edge, so 2,000 px sits roughly 20% below the resolution those models would
otherwise have used — a real reduction, not a free one. On Sonnet 4.6, Haiku 4.5
and the 3.x family the tier target is about 1,568 px, so the clamp costs nothing
there. **We have not measured extraction accuracy with and without it.** If you
process dense small print on a high-resolution-tier model, prefer keeping requests
under the threshold rather than relying on the clamp. `agentic.max_images_per_agent`
is the only hard ceiling on images per agent request, so it is the lever that always
works (it bounds the pages attached up front and, separately, how many different
pages the agent's `view_image` tool may open; that tool can reach any page of the
section); raising `max_concurrent_batches` splits a section across more, smaller
requests; lowering `max_pages_per_shard` also closes shards earlier, which on the
shipped defaults is what bounds any section up to 50 pages; and splitting the
documents themselves works in any mode.

To avoid the per-request re-encode itself, set `target_width` / `target_height` to
`2000` (or less) for stages that send many page images. If your sections routinely
exceed the thresholds above, that is the better choice: the resolution loss is
identical, and you get the smaller payload on every request instead of re-deriving
it each time.

**One limit remains.** Bedrock also caps the total size of a request, independently
of its token count and of any per-image limit, and nothing here bounds that. A long
enough request — on the order of 60 clamped pages — still fails, reported as `Input
is too long for requested model`. Splitting the document or lowering the pages per
request is the remedy.

### Configuration Benefits

- **High-Resolution Processing**: Empty strings preserve full document resolution for maximum OCR accuracy
- **Service-Specific Tuning**: Each service can use optimal image dimensions
- **Runtime Configuration**: No code changes needed to adjust image processing
- **Backward Compatibility**: Existing numeric values continue to work as before
- **Memory Optimization**: Configurable dimensions allow resource optimization

### Best Practices

1. **Use Empty Strings for High Accuracy**: For critical documents requiring maximum OCR accuracy, use empty strings to preserve original resolution
2. **Specify Dimensions for Performance**: For high-volume processing, consider smaller dimensions to improve speed
3. **Test Different Settings**: Evaluate the trade-off between accuracy and performance for your specific document types
4. **Monitor Resource Usage**: Higher resolution images consume more memory and processing time

### Migration from Previous Versions

**Previous Behavior**: Empty strings defaulted to 951x1268 pixel resizing
**New Behavior**: Empty strings preserve original image resolution

To resize every classification page image to a fixed size, set both dimensions on the call:

```yaml
classification:
  combined:
    llm:
      image:
        target_width: "951"
        target_height: "1268"
```

## Additional Configuration Resources

The solution provides additional configuration options through:

- Configuration files in the `config_library` directory
- Preset configurations under `config_library/unified/`, one subdirectory each
- Environment variables for Lambda functions
- CloudWatch alarms and notification settings

See the [README.md](../README.md) for a high-level overview of the solution architecture and components.
