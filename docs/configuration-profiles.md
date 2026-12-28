---
title: "Configuration Profiles"
description: "Managing multiple named configurations and their revision history"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Configuration Profiles

Configuration Profiles enable you to manage multiple named configurations for your
IDP solution, track which configuration was used for each document processed, and
compare results across configurations — all without redeploying your stack. Each
profile keeps a **revision history**, so saving a change never loses the
configuration it replaced.

> **Renamed from *Configuration Versions*.** "Version" named the entity itself,
> which made the history of one configuration impossible to talk about ("versions
> of a config version"). See
> [Terminology](#terminology-which-word-means-what) for the vocabulary that
> replaced it.
>
> API and stored field names are unchanged for compatibility —
> `getConfigVersions`, `versionName`, `ConfigVersion`, and
> `allowedConfigVersions` all still refer to **profiles**.
>
> The CLI and SDK now accept the new name as well: `--config-profile` /
> `config_profile=` alongside `--config-version` / `config_version=`. Both
> spellings set the same value; "version" is kept for backward compatibility and
> is not going away, but "profile" is the name to use in new scripts.



https://github.com/user-attachments/assets/c67e38ad-4fe1-49ec-91ff-229787e43766



## Terminology: which word means what

Four things in this product keep a history, and they do not all use the same word.
This is the whole vocabulary in one place:

| Term | Belongs to | What it is |
|---|---|---|
| **Configuration Profile** (UI: "Profile") | — | The named configuration entity: `default`, `Production`, `lending`. The access-control unit (`allowedConfigVersions`), the document-visibility partition, and what you activate. |
| **Configuration** | a profile | The content itself: OCR/classification/extraction settings, document classes, prompts. What the editor form edits. |
| **Revision** (`r7`) | a profile | An immutable numbered snapshot of one profile's *configuration*, cut on every save. See [Revision History](#revision-history). |
| **Version** | a document, a test set | An immutable numbered snapshot produced by an *event* — a processing run completing ([document versions](document-versions.md)) or someone publishing a test set ([test sets](test-studio.md)). |
| **Edit history** | an extracted value or a label | A log of field-level edits someone made, with who and when. Not numbered, not a snapshot. Surfaced as the **Edit history** tab. |

Why two words for what looks like the same idea: a *version* is a snapshot an event
produced and is identified by what happened (a run id, a publish number); a
*revision* is a snapshot of content somebody authored and saved. The practical
reason is plainer, and worth stating rather than dressing up — "version" is already
baked into the public API (`listDocumentVersions`, `publishTestSetVersion`,
`TestSetVersion`) and into stored DynamoDB keys (`version#000001`), so renaming it
for symmetry would mean a data migration and a breaking API change with no benefit
to anyone using the product.

The rule that keeps this stable: **the noun that owns the snapshot picks the word.**
Documents and test sets have versions. Configuration profiles have revisions. Values
and labels have an edit history.


https://github.com/user-attachments/assets/b1e0cf16-d2c4-4927-a9ec-767b8ac49c9d


## Overview

Each configuration profile is a **complete, self-contained configuration snapshot**. When you create or edit a profile, the full configuration is saved — there is no hidden merging or delta logic. This makes behavior predictable and debuggable: what you save is exactly what gets used at runtime.

```mermaid
flowchart LR
    subgraph "DynamoDB ConfigurationTable"
        D["default<br/>(deployment baseline)"]
        V1["Production<br/>(full config snapshot)"]
        V2["Experiment-A<br/>(full config snapshot)"]
    end

    subgraph "Processing"
        ACTIVE["Active Profile"] --> RT["Document Processing<br/>uses full config directly"]
    end

    D -.->|"Stack upgrades<br/>update only default"| D
    V1 -.->|"Independent<br/>snapshot"| V1
    V2 -.->|"Independent<br/>snapshot"| V2
```

### Key Concepts

- **Profiles are independent snapshots**: Each profile stores a complete configuration. Editing one profile has no effect on others.
- **Every save cuts a revision**: The configuration you replace is retained as an immutable revision you can view, compare, and restore. Saving is therefore non-destructive.
- **The `default` profile** is the deployment baseline created and updated by CloudFormation/CDK during stack deployments.
- **Active profile**: One profile is marked as "active" at any time. New document processing uses the active profile unless overridden.
- **What you save is what you get**: No hidden merge transforms. The configuration stored in DynamoDB is the configuration used at runtime.
- **Stack upgrades update only `default`**: When you upgrade the solution, only the `default` profile receives new settings — as a new revision, so you can diff what the upgrade changed. Your other profiles remain untouched as locked snapshots that you explicitly manage.

### Managed vs Custom Profiles

Configuration profiles fall into two categories, indicated by a **Type** badge in the profiles table:

| Type | Badge | Description |
|------|-------|-------------|
| **Managed** | 🔵 Blue | Stack-deployed profiles that ship with the solution (e.g., `fake-w2`, `docsplit`, `ocr-benchmark`, `realkie-fcc-verified`, which each correspond to a pre-deployed test set, and `lending-package-pipeline`, `lending-package-bda` and `lending-package-textract-insights`, which process the lending package sample in each mode). |
| **Custom** | ⚪ Grey | User-created profiles — fully editable and under your control. |

**Managed profiles** have special protections:

- **Overwritten on stack updates** — always reflect the latest defaults shipped with the solution
- **Read-only in the editor** — the "Save changes" button is disabled, a banner explains the config is stack-managed and offers **Save as Profile**, and the settings are shown read-only: the Processing Settings tab's fields, lists and **Restore default**, the Routing Rules tab, the Document Schema and Policy Schema editors, and the JSON and YAML views. In the schema editors you can still select, expand, preview and export classes, but not add, edit, remove, reorder or wipe them or their attributes. The same holds for `default`. To change one, make an editable copy with **Save as Profile** (or **Create profile** on the Configuration Profiles page)
- **Delete disabled** — managed profiles cannot be deleted in the UI or via the API
- **Stays managed when other features write to it** — class discovery, BDA blueprint
  sync and optimization, a discovery Replace and an update through the API or
  `idp-cli config-upload` can all save a managed profile, and none of them makes it a
  custom one. Quick Start, `idp-cli bootstrap` and the Test Set Generator do not write
  to it at all: they refuse `default` and every managed profile as a target and save
  into a profile of their own. A save never clears the flag, including one whose
  configuration says `managed: false`, and an update through the editor, API, SDK or
  CLI cannot set it either. The stack's presets set it, and so does restoring a
  revision saved while the profile was managed. A profile created by copying a
  managed one (**Create profile**, **Save current edits as new profile…**) is always
  custom.
- **Editable copies** — use **Create profile** to create a custom, editable copy from any managed profile
- **Test Studio integration** — when a test set is selected in Test Studio, the matching managed configuration profile is auto-selected

> **Tip:** To customize a managed configuration, click **Create profile** in the Configuration Profiles table and copy the managed profile into a new one. The original managed profile remains untouched and will continue to be updated with solution upgrades. If you have already made edits in the editor against the managed profile, use **Actions → Save current edits as new profile…** instead so those edits come along.

For full details on managed configuration deployment and the config library, see [Configuration — Managed Configuration Profiles](configuration.md#managed-configuration-profiles).

### Use Cases

- **A/B testing**: Compare extraction accuracy across different model or prompt configurations
- **Environment separation**: Maintain `Production`, `Staging`, and `Experiment` profiles within a single stack
- **Iterative tuning**: Save each prompt-engineering iteration into the same profile — every save is a revision you can diff and roll back to, so you no longer need a new profile name per attempt
- **Safe rollback**: Keep a known-good profile active while experimenting with a new one

## Revision History

Every save of a profile's configuration records an immutable **revision**. This is
what makes an in-place save safe: the configuration you just replaced is still
there.

### Why revisions exist

Before revisions, the only way to keep a previous configuration was to create a
new profile name (`usecaseA_v1`, `usecaseA_v2`, …). Every such name is a separate
access-control object an admin has to grant to each scoped user, so iterating on a
configuration meant either destroying the previous one or asking an admin for a new
name. Revisions give that lineage a home that is **not** an access-control object.

The rule worth remembering: **revisions are content; profiles are access-control
objects.** An Author scoped to a profile can move its content freely. Creating a new
profile follows the rule in [Who can create a profile](#who-can-create-a-profile).

### Viewing history

In the **Configuration Profiles** table, the **History** column shows how many
revisions a profile has. Click it to open **Configuration revisions**, listing every
retained revision newest-first with who saved it and when. The same panel is
reachable from **Actions → Configuration revisions…** while you have a profile open
in the editor, which is where you are standing when you want to undo a save.

![Configuration revisions dialog listing every retained revision of the default profile, newest first, with who saved it and when](../images/config-profiles-revisions.png)

From the panel you can:

- **Compare any two revisions** — select two rows and choose *Compare revisions*
  for the same field-by-field diff used to compare profiles, including the
  word-level inline diff that makes prompt edits easy to read. (The profiles table's
  *Compare profiles* button is the other axis: across profiles rather than within
  one.)
- **Restore an earlier revision** — Admin, or an Author on a profile an Author may
  save (not `default` or a stack-managed profile). Restoring is **forward-only**:
  the restored configuration is saved as a *new* revision, so the configuration it
  replaced remains in the history and can itself be restored. History is never
  rewritten.
- **Label a revision** — mark a revision (e.g. `known good`). A labeled revision is
  exempt from retention pruning, so later saves never push it out of the history,
  but the label does not stop its body expiring `DataRetentionInDays` after it was
  cut (see [Retention](#retention)).
- **Delete a revision** (Admin only) — permanently removes that revision's stored
  configuration. The current revision cannot be deleted, and neither can a revision
  a [prefix mapping](#prefix-mappings-assigning-a-profile-by-where-a-document-lands)
  pins, whether the mapping is enabled or disabled: repoint or delete the mapping
  first, so documents arriving under its prefix are never routed to a configuration
  that no longer exists, including after the mapping is enabled again.

### What a revision records

| Field | Meaning |
|---|---|
| **Revision** | Sequential number (`r7`), allocated atomically so two simultaneous saves never collide |
| **Saved** / **By** | When it was cut and which user saved it (`stack-deployment` for a CloudFormation deploy) |
| **Notes** | What the save was — e.g. *Reset to default*, *Restored from r3*, *Updated by stack deployment* |
| **Label** | Optional user marker; also protects the revision from pruning |
| **Current** badge | The revision new documents processed with the profile run. Normally the profile's configuration is exactly this revision; **Differs from profile** beside it means the profile was changed without recording one ([see below](#every-save-of-a-profile-records-the-revision-documents-run)) |
| **Pinned** badge | Referenced by a test run, so pruning never removes it. Its body still expires `DataRetentionInDays` after it was cut ([Retention](#retention)) |

### A save that changes nothing records nothing

A save records a revision only when it changes the configuration new documents run,
which is the profile's current revision. Saving the same configuration again does
not create one. This matters because every stack deployment re-saves `default` and
each managed profile whether or not the shipped configuration moved — without this,
a handful of upgrades would fill the retention window with identical revisions and
push your real history out of it.

The save is compared with the current revision as the running release reads it,
not with the profile's stored configuration, because after an upgrade the two can
read differently:

- **A setting the release adds** reads as its shipped default from the revision and
  from the profile alike. It changes nothing documents run, so it records nothing.
- **A setting whose shipped default changed from empty to a value**, as `max_tokens`
  did for the classification calls and LLM evaluation, can differ. A profile does
  not store an empty value while empty is the default, so a profile saved before the
  change reads the new value. Its current revision stores the empty value, so
  documents running it request the model's maximum. The stack update that ships the
  change therefore records a revision of `default` and of each stack-managed profile,
  with the notes **Updated by stack deployment**, and new documents run the new value
  from then on. A custom profile gets its revision from the same update, as a
  [setting filled in from `default`](#settings-filled-in-from-default-are-recorded-as-a-revision).

### Selecting a revision for processing or testing

By default everything runs under a profile's **current** revision. Wherever a
profile is chosen you can instead pin an earlier one:

| Surface | Behavior |
|---|---|
| **Test Executions** | Profile picker plus a **Configuration revision** picker. Pinning is how two runs of the same profile stay comparable — the run records which revision produced its numbers. |
| **Upload Documents** | Pin a revision for the documents being uploaded. |
| **Reprocess Document** | Pin a revision to reproduce what an earlier run produced. |
| **Generate draft labels** | Pin the revision that drafts the labels. |
| **CLI / SDK** | `--config-revision 7` alongside `--config-profile` on `process` / `run-inference` (`config_revision=` on `batch.process`). |

The revision picker appears only when the profile actually has history — a
dropdown whose only entry is "Current" is noise rather than a choice.

Uploading or reprocessing under a revision other than the current one is allowed to
the users who could restore that revision: an Author for a profile they can edit, and
only an Admin for `default` or a stack-managed profile, and the Upload Documents
and Reprocess Document pickers offer anyone else only the current configuration of
those profiles. Test Executions and draft
labels can pin any revision of a profile you can use, because their results stay in
Test Studio. See [Running a chosen revision](rbac.md#running-a-chosen-revision).

A pinned revision is read the way the profile itself is read. Every setting the
revision holds is used as saved, an empty one included: a revision that stored an
empty `max_tokens` still requests the model's maximum output. A setting the revision
does not have, which is usually one a later release added, takes the current
`default` profile's value instead of the code's built-in default, which for a prompt
is empty. Two things follow:

- The stored revision is never changed. Revision History, **Compare** and
  `idp-cli config-download --config-revision` show it as it was saved.
- A pinned revision reproduces every setting it holds exactly. A setting it lacks
  follows `default`, so changing that setting in `default` changes it for documents
  and test runs pinned to the revision too.

**Restore** saves the revision as a pinned read runs it, so the restored profile
includes the settings filled in from `default`.

### Reprocessing from a later step

**Reprocess** can start a document at any step of its processing mode, not only at
the beginning (see [Document Versions](./document-versions.md#reprocessing)). The
configuration a later start may run under is limited, because a run that starts
later reuses what the earlier steps produced under the document's own
configuration:

| Reprocess with … | Start steps offered |
|---|---|
| The document's profile at the revision it was processed with | Every step whose inputs the document has |
| Another revision of the document's profile | Every step, unless that revision has an enabled preprocessing hook or a different processing mode; then only the beginning |
| Another profile | Any step, unless that profile has an enabled preprocessing hook or a different processing mode; then only the beginning |

The Reprocess dialog greys out a step that is not available and says why. The
runs that follow a review (completing it, removing it, sending the document back)
always use the revision the document was processed with.

### Routing rules are part of a profile

A profile's review routing table (the **Routing Rules** tab; see
[Review Routing](./review-routing.md)) is in its `routing` section, so it is saved,
compared, restored and pinned with the rest of the configuration: a revision's
diff shows a changed routing rule, restoring a revision restores its routing rules,
and a document is routed by the table of the revision it runs under. A revision that
holds no `routing` section, such as one saved before routing tables existed, routes
with the table the `default` profile holds, as a pinned revision takes every setting
it lacks from `default`: the built-in routing rules unless an Admin changed
`default`'s. Only Admins can
save a change to that section. **Routing rules that use this queue**, on a review
queue's page, lists the routing rules of each profile's current configuration and of
its newer revisions that are not yet the one documents run.

### Revisions from the CLI and SDK

Everything above is also reachable programmatically, which is what lets an
automated loop keep **one** profile and track its attempts as revisions:

| Task | CLI | SDK |
|---|---|---|
| Save, and learn which revision it became | `config-upload` prints `Revision: r7` | `upload()` returns `revision` |
| Say what the change was | `config-upload --revision-notes "raised topK to 20"` | `upload(revision_notes=...)` |
| See a profile's history | `config-revisions --config-profile lending` (`--json` for scripting) | `revisions(config_profile=...)` |
| See each profile's current revision | `config-list` (`Rev` column) | `list()` → `published_revision` |
| Fetch what an earlier run used | `config-download --config-profile lending --config-revision 7` | `download(config_profile=..., config_revision=7)` |
| Process / score under an exact revision | `--config-revision 7` on `process` / `run-inference` | `config_revision=7` on `batch.process` |

```bash
# Upload attempt N, capture the revision it became, and score exactly that
rev=$(idp-cli config-upload --stack-name my-stack --config-file attempt.yaml \
        --config-profile tuning-run-42 --version-description "raised topK to 20" \
      | sed -n 's/^Revision: r//p')

idp-cli run-inference --stack-name my-stack --test-set my-tests \
    --config-profile tuning-run-42 --config-revision "$rev" --monitor
```

Requesting a revision that retention has already pruned **fails** rather than
falling back to the profile's current configuration: substituting a different
configuration under the name you asked for would look like a success, and its
numbers would go into a comparison. A label or a test-run pin keeps a revision from
being pruned, not from expiring `DataRetentionInDays` after it was cut; see
[Retention](#retention) for how to keep its configuration for longer.

A revision is served in the **current** configuration format, whichever release cut
it. A revision older than a format change was stored in the shape of its own
release, so it is converted on the way out — the same conversion a stored profile
gets on every read — and a download, the Revision History view and a pinned run all
see one shape for one revision number. The stored body is never rewritten: it stays
an immutable record of what ran, so what the conversion affects is only what is
returned to you. The practical consequence is that comparing an old revision with a
recent one compares settings in the same places, and `config-download --config-revision
<n> --format minimal` reports real differences from the defaults rather than every
relocated setting.

For a test run the check happens **when the run is submitted**: `startTestRun`
(Test Studio, `idp-cli run-inference --test-set`, a direct invocation) rejects a
profile that does not exist and a revision whose body cannot be read — `Revision
r3 of configuration profile 'lending' is not available (deleted, pruned, expired
under the Configuration bucket's DataRetentionInDays lifecycle rule, or never
existed)`, followed by the
[remedy](#recovering-a-profile-whose-current-revision-is-unavailable) and an
instruction to resubmit the run pinned to the new revision once one exists —
instead of queuing a run whose every document would fail in OCR minutes later.

Naming a new profile per attempt also works and predates revisions, but every one
of those profiles then appears in the profile pickers and `allowedConfigVersions`
scope lists of the whole deployment.

**Every document is pinned, whether or not you chose a revision.** The queue
processor stamps the profile's current revision onto the document as it starts. So
a save made while a document is in flight cannot change the configuration
underneath it — without that, extraction could run under r7 and assessment under
r8, and the result would correspond to no single configuration. The pinned
revision is recorded as `ConfigRevision` on the document and shown next to the
configuration profile in the document list, document details, and exports.

The choice between Blueprint mode and Pipeline mode (`use_aws_blueprints`) is read from the pinned
revision as well, and so is the class list the reporting step writes, so both agree
with the configuration the rest of the pipeline uses. Those two reads differ from a
processing step in one way: if the pinned revision cannot be read, they use the
profile's current configuration, which is what they read before revisions were
pinned, rather than failing. Routing chooses a branch rather than processing the
document, and the processing steps on that branch load the pinned revision
themselves and fail the document if it is still unavailable when they run. In BDA
mode the first step that loads it is the one that processes BDA's results, after the
BDA job has run. A pinned read that fails only briefly can therefore send a document
down the branch the current configuration selects while the later steps process it
under its pinned revision; the queue processor logs a warning naming the revision
when it falls back. The reporting step runs last, and falls back so that the report
keeps its class and pricing data. The BDA project a Blueprint-mode document is sent to is
always the one currently linked to the profile, because no per-revision project is
recorded.

A profile that sets `use_aws_blueprints: true` needs a BDA project linked to it, which **Sync to
BDA** on the Configuration page, `idp-cli config-sync-blueprints` and `config-activate`
create and link. With no project linked, its documents are processed in Pipeline
mode instead, because there is no project to send them to. They complete normally,
so each one records a **warning processing issue**
(`routing_bda_project_not_linked`) that names the profile and is shown beside its
configuration in the Document Details panel, and the queue processor logs a warning
naming the document. Sync the profile to BDA and reprocess the document to process it
in Blueprint mode.

That fallback needs Pipeline-mode classification prompts, and a profile created in
Blueprint mode (such as a copy of a stack-managed Blueprint profile) has none. Such a
document **fails** instead, at its first Pipeline step and before any OCR, with
`BlueprintProjectNotLinkedError` and a message that names the profile, its
`blueprint_service` and the remedy: sync the profile's blueprints and reprocess the
document. A profile that does carry Pipeline prompts falls back and completes as
described above.

A pinned revision that has been deleted, pruned or expired **fails the step**
rather than falling back to the profile's current configuration: a run that
silently used the wrong configuration would look successful, and its numbers would
go into a comparison. Retention protects any revision a test run pinned (below)
from pruning, but not from the Configuration bucket's `DataRetentionInDays`
lifecycle rule, which expires revision bodies like every other object in the
bucket.

**The profile's current revision is the exception, so a profile nobody has changed
in a while keeps processing.** When the current revision's body has expired, it is
served from the profile's current configuration. That happens only when the
current configuration can be shown to be that exact revision; otherwise the step
fails as above.

### Recovering a profile whose current revision is unavailable

A profile whose current revision is reported unavailable recovers when a save
changes its configuration, in the editor or with `idp-cli config-upload`: only such
a save cuts a new revision, and new documents are pinned to that revision. Saving it
unchanged, or changing only its description, cuts nothing.

`default` and stack-managed profiles cannot be saved in the editor, so for those:

- **`default`**: change it with **Actions → Save as default…** from another profile
  (Admin), or upload a changed configuration with
  `idp-cli config-upload --config-profile default`.
- **A stack-managed profile**: it gets a new revision from a stack update that
  changes its configuration. Until then, an Admin can copy it into an editable
  profile with **Create profile** and process its documents under the copy, which
  starts with a revision of its own.

### Every save of a profile records the revision documents run

Discovery (single- and multi-document, in both **Add** and **Replace** save mode),
BDA blueprint optimization and sync, the Quick Start agent and the Test Set
Generator's bootstrap all save a profile, and each save records and publishes a
revision exactly as an editor save does. Replace mode records two: one for clearing
the existing classes and one for the discovered class.

For a profile that already has revision history, recording the revision is part of
the save. If it cannot be recorded, the save fails with an error saying so and the
profile is left as it was, rather than changing what the editor shows while new
documents keep running the earlier revision. If the failure came after the revision
was added to the history, that revision stays there, unpublished, with notes that
begin **Save failed; not published** and say either that the profile was restored to
the revision new documents still run or that it could not be restored.

`idp-cli` and the SDK find the stack's configuration bucket themselves. Your own
script or notebook that saves profiles through `idp_common` must set
`CONFIGURATION_BUCKET` as well as `CONFIGURATION_TABLE_NAME`; otherwise saving a
profile that already has revisions fails with *this process cannot record a
revision (CONFIGURATION_BUCKET is not set)*.

On versions before this was fixed
([#1778](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1778)),
those saves updated the profile without recording a revision. A profile left in that
state is flagged: the editor shows **New documents do not run this configuration**,
naming the revision they do run, the revision history marks that revision
**Differs from profile**, and the revision picker says so beside **Current**. To
repair it, make any change in the editor and save, which records a revision matching
what the editor shows; saving it unchanged in the editor does not. Uploading its
configuration with `idp-cli config-upload` repairs it too, changed or not, because a
save is compared with the revision documents run. `default` and stack-managed
profiles are repaired by the next stack update, which re-saves them.

### Settings filled in from `default` are recorded as a revision

Every profile is read against the `default` profile: a setting the profile does not
have takes `default`'s value. That happens most often after an upgrade adds a
configuration section an older profile never had. When the fill-in changes a profile
that has revision history, the result is recorded as a new revision by `system`,
with the notes **Resolved against default: settings this profile did not have were
filled in from the default profile**, and it becomes the current revision. So the
editor, the history and what new documents run stay the same configuration.

Some things follow from that:

- Documents submitted after the new revision use `default`'s values for the
  filled-in settings. Documents and Test Studio runs already pinned to the earlier
  revision keep it, and read it with the same fill-in
  ([see above](#selecting-a-revision-for-processing-or-testing)), so they run the
  same values until `default` changes again.
- Once recorded, those values belong to the profile. A later change to the same
  settings in `default` no longer reaches it, the way it reaches a setting the
  profile still lacks. To take a later `default` value, set it on the profile
  yourself.
- The earlier revision remains in the history unchanged, so **Restore** brings it
  back if `default`'s values are not wanted for this profile.
- A stack update that rolls back reverts `default` but keeps the revisions this
  recorded, because a revision is never removed by a rollback. They are the ones
  made by `system` with the notes above, in each profile's revision history.

A stack deployment records these revisions, and nothing else does: after it saves
`default`, it checks each custom profile that has revision history once, and records
a revision for every profile the fill-in changes. A profile the fill-in does not
change gets no revision, and neither does one whose stored configuration differs from
its current revision for some other reason; save that profile yourself. A profile
already checked costs only a read on later deployments. If a deployment runs short of
time it stops early, and the next deployment checks the profiles it did not reach;
until then their documents keep running their current revision.

### Test Studio: comparing two revisions of one profile

Run the same test set twice, pinning a different revision each time. Each run
records both its **configuration revision** and the **test-set version** it scored
against, so a metric difference between two runs is attributable rather than
ambiguous:

| Both runs | A metric difference means |
|---|---|
| Same test-set version, different config revision | The configuration change moved it |
| Same config revision, different test-set version | The ground truth moved |
| Both differ | Nothing conclusive — re-run holding one fixed |

The revision appears in the test-run list, the results view, the comparison view,
and CSV/JSON exports. Pinning a revision in a run also marks it exempt from
retention pruning, so later saves never push it out of the profile's history. It
does not stop the revision's body expiring `DataRetentionInDays` after it was cut
([Retention](#retention)).

> **Confidence curves are keyed per revision family.** Test Studio's review-effort
> estimate rests on a confidence→accuracy curve, because confidence means
> different things across models and assessment settings but not across prompt
> tweaks. Each run records the profile's **confidence fingerprint** (a hash of the
> confidence-relevant configuration: extraction model and sampling, assessment)
> and curves are keyed by profile *and* fingerprint, with the profile's pooled curve
> as a reported fallback. So after changing a profile's extraction model or
> assessment configuration, the estimate does not inherit the old curve silently:
> it says it is using the pooled curve until the new revision family has
> observations of its own — treat the estimate as provisional while that note is
> showing. Revisions cut before this existed contribute only to the pooled curve.
> See the fuller note in
> [Test Studio](./test-studio.md#how-the-curve-is-measured-and-refined).

### Retention

The last **20** revisions per profile are retained by default, plus — regardless of
that limit — the current revision, any labeled revision, and any revision pinned by
a test run. Older unprotected revisions are pruned automatically as new ones are
cut. **That 20 is effectively fixed.** `ConfigRevisionStore` reads a
`CONFIG_REVISION_CAP` environment variable and falls back to a built-in default of 20
when it is absent — and no template in this repository sets it, so the fallback is what
every deployment gets. The Lambdas that write revisions declare explicit
`Environment.Variables` blocks that do not include it. Changing the cap means either
adding the variable to those Lambdas in the template or passing `cap` to the store
directly from your own code; it is not an operator-facing setting today.

Revision bodies are stored in the Configuration bucket under
`config_revisions/<profile>/<nnnnnn>.json.gz`, with a small metadata index in the
`ConfigurationTable`. The bucket's lifecycle rule expires them after
`DataRetentionInDays` (365 by default) whatever their label or pin, so a labeled or
pinned revision is readable for that long and no longer; the current revision keeps
working past it, as described above. To keep a revision's configuration for longer,
download it before then with
`idp-cli config-download --stack-name <stack> --config-profile <profile> --config-revision <n>`. Keeping
the bodies out of the table is deliberate: listing profiles scans that table, and
DynamoDB bills a scan on full item size, so storing revision bodies there would make
the profile list more expensive with every save.

### First save after upgrading

A profile that already existed before this feature has no history yet. On its first
save after the upgrade, the configuration that was there **before** that save is
cut as its first revision — so enabling history does not lose the state history was
introduced to protect. Profiles never saved after the upgrade simply show no
revisions.

## Managing Profiles via Web UI

### Configuration Profiles Table

**Configuration › View/Edit Configuration** opens the **Configuration Profiles** page
(`#/documents/config`), whose table, **Configuration Profiles (n)**, lists every
profile you can see. Profiles are listed, compared, activated, imported, created and
deleted here, and a profile's revision history opens from here; a profile is edited on
its own page (see [Editing a Profile](#editing-a-profile)). The table lists:

| Column | Description |
|--------|-------------|
| **Profile Name** | Unique identifier (e.g., `default`, `Production`, `lending`) — click to open the profile's page |
| **Type** | Badges showing **Managed** (blue) or **Custom** (grey), plus **Active** (green) if applicable. Sortable. |
| **Description** | Optional description (max 200 characters) |
| **Updated** | Timestamp of the last modification |
| **History** | Number of retained revisions — click to open the revision history |

**Created** is available in the preferences gear but hidden by default: two
timestamps cost a column for something **Updated** already answers.

The table includes a **type filter** (All / Managed / Custom) and a **preferences gear** to configure page size and visible columns.

![Configuration Profiles table filtered to Managed profiles, with the History column showing each profile's revision count](../images/config-profiles-table.png)

#### Available Actions

- **Open/Edit**: Click a profile name to open its page
- **Create profile**: Create a new profile as a copy of an existing one (see [Who can create a profile](#who-can-create-a-profile)). Pick the source profile (prefilled with the checked row), give the copy a name and optional description, and the new profile is created and its page opens. The source profile is not modified. This is the normal way to get an editable copy of the stack-managed `default`.
- **Import**: Import a configuration file (JSON/YAML) or from the Configuration Library as a new profile, whose page then opens
- **Activate**: Set a selected profile as the active profile for processing. Activation is offered on this page only; a profile's page shows an **Active** badge in its header
- **Compare**: Select 2+ profiles to view a side-by-side diff (exportable as CSV/JSON)
- **Delete**: Remove selected profiles (cannot delete the active profile, `default`, or managed profiles); a confirmation dialog lists the affected profiles before deletion

Deleting a profile, here or with `idp-cli config-delete`, also deletes the Bedrock Data
Automation or Textract Insights project the profile links, when this deployment created
it for that profile and no other profile links it. A project that is only linked is left
in place. After an owned project is deleted, its blueprints are deleted too, each only
when its name starts with this stack's name (this stack created it) and no other project
a profile links or this deployment created uses it. Anything that cannot be read is left
in place, and the delete's message says what happened to the project and its blueprints.
The project is deleted only after the profile is, so a profile that cannot be deleted,
such as the active one, keeps a working project. Both refuse a profile that a prefix
mapping or attribute mapping names, before anything is deleted.

> The Configuration Profiles table uses standard checkboxes for row selection. Managed/Custom/Active badges show a short description of what each means on hover.

### Who can create a profile

A scope entry names profiles exactly or by pattern, so creating a profile can change
who sees what: a user scoped to `claims-*` sees every new `claims-...` profile. A
profile is therefore created only under a name the creator's own scope already
covers, which widens nobody's access. The rule is the same for **Create profile**,
**Save current edits as new profile**, **Save as Profile**, discovery's **Create
profile** and the API (`updateConfiguration` naming a new profile):

| Who | May create | Example |
|-----|-----------|---------|
| Admin | Any profile | `lending-auto` |
| Author with no scope | Any new name; none when the stack runs with `TenantIsolationMode=Strict` or grants tenants externally, where an unscoped user's scope matches no profile | `lending-auto` |
| Author scoped by a pattern | A name one of their patterns matches | Scoped to `claims-*`: `claims-auto`, not `lending-auto` |
| Author scoped to exact names only | No new profile | Scoped to `claims-auto`: none, not even `claims-auto` |

Whoever creates it:

- `default` and the names of stack-managed profiles are created by an Admin only,
  even when the deployment does not hold that profile yet.
- A new profile is not active until an Admin, or an Author within whose scope it is
  (its creator included), activates it, and receives no uploads from a prefix until
  an Admin maps one to it. Prefix mappings and deleting a profile stay Admin-only.
- **Import**, which also creates a profile, is offered to Admins only in the web UI.
- A copy (**Create profile**, or **Save current edits as new profile**, whose source
  is the open profile) needs its source profile to be within your scope too, and
  keeps the source's routing rules, which only an Admin may change.
- The dialogs name the patterns a scoped Author may use, check the name as it is
  typed, and explain a refusal. For an Author scoped to exact names, and for an
  Author with no scope on a stack where that matches no profile, the buttons are
  shown disabled, with the reason.

To let a scoped Author create profiles, an Admin gives them a pattern entry on the
**User Management** page (see [Managing User Scope](rbac.md#managing-user-scope)).
Quick Start, which creates and activates a profile, stays Admin-only.

### Editing a Profile

A profile's page is `#/documents/config/<profile>`, with the breadcrumbs
**Configuration Profiles › Configuration: <profile>**. Its header holds the **View**
drop-down (**Form View**, the default, **JSON View** or **YAML View**), **Refresh**,
**Preview prompts**, the **Actions** menu and **Save changes**, with the profile's
**Managed**, **Custom** and **Active** badges. A profile that does not exist, or that
you can't open, shows **Configuration profile not found** with a link back to
Configuration Profiles.

A link from before profiles had their own page, `#/documents/config?version=<profile>`
with `tab=` and `highlight=`, opens the profile's page on the same tab and highlight,
and `?tab=` with no profile opens the active profile's page there. The open tab is
part of the page's URL, so browser **Back** and **Forward** move between tabs and keep
unsaved edits.

When you open a profile's page:

1. The page opens on the **Workflow** tab, a drawing of what happens to a document under the profile, and **Processing Settings** holds the full configuration in the form editor
2. Fields that differ from the current `default` are visually highlighted
3. You can edit any setting — classification, extraction, models, prompts, document classes, etc. — unless the profile is `default` or stack-managed, whose settings are shown read-only (see [Managed vs Custom Profiles](#managed-vs-custom-profiles))
4. Click **Save changes** to persist the full updated configuration

#### Unsaved Changes Indicator

- Individual fields with unsaved edits display an **orange dot** (●) next to the field label
- An **info banner** appears at the top: *"You have unsaved changes. Click Save changes to persist, or Discard changes to revert."* — on `default` and the stack-managed profiles, whose settings are shown read-only, the banner instead points you to **Save as Profile**, since Save changes is disabled
- The **Discard changes** button reloads the last-saved configuration from the server
- A successful save (or Save as Profile / Reset to Default) also shows a brief **success toast** in the top-right notification area, visible even when scrolled deep in a long form

#### Browser Navigation Guard

The editor protects against accidental data loss:
- **Browser close/refresh**: The browser's native `beforeunload` dialog warns you before leaving
- **SPA navigation**: Following a link to another page within the app, or using the browser's Back or Forward button, triggers a confirmation dialog when unsaved changes exist. Choosing to stay keeps you on the page with your edits, and every later attempt to leave asks again until the changes are saved or discarded

### Special Operations

| Operation | What It Does |
|-----------|-------------|
| **Save changes** | Saves the current form as the full configuration for this profile, recorded as a new revision |
| **Save current edits as new profile** | (Actions menu) Saves the configuration **as it currently stands in the editor**, including unsaved edits, to a new profile; the open profile is left unchanged, and the new profile's page opens. Use this to keep in-progress edits. To copy a profile's last *saved* state instead, use **Create profile** on the Configuration Profiles page. |
| **Save as Default** | Copies this profile's configuration to become the new `default`, then resets the profile to match |
| **Reset to Default** | Copies the current `default` configuration into this profile, replacing all customizations |
| **Restore field** | (Per-field) Resets an individual field to its value in the `default` profile |

### Profile Comparison

Select two or more profiles using the checkboxes, then click **Compare Selected**:

- A modal displays all settings that differ between the selected profiles
- Differences are shown field-by-field with each profile's full value in its own column (long values scroll rather than truncate)
- When exactly **two** profiles are compared, each differing value is rendered as a word-level inline diff — added text is highlighted green and removed text red — making prompt and description edits easy to spot
- Export the comparison as **CSV** or **JSON** for offline review

### Export and Import

#### Export
- On a profile's page, choose **Actions › Export…** to download the profile as a JSON or YAML file
- The export contains the complete configuration — it can be imported into another stack or profile

#### Import as New Profile
- On the Configuration Profiles page, click **Import** to create a new profile from a file
- Provide a unique profile name and optional description
- The imported configuration becomes a new independent profile

## Managing Profiles via CLI

The IDP CLI supports full configuration profile management. See [idp-cli.md](idp-cli.md) for complete command reference.

### Download a Specific Profile

```bash
# Download the active profile
idp-cli config-download --stack-name my-stack --output config.yaml

# Download a specific profile
idp-cli config-download --stack-name my-stack --config-profile Production --output config.yaml
```

### Upload / Create a Profile

```bash
# Upload to the active profile
idp-cli config-upload --stack-name my-stack --config-file ./config.yaml

# Update an existing profile
idp-cli config-upload --stack-name my-stack --config-file ./config.yaml \
    --config-profile Production

# Create a new profile with a description
idp-cli config-upload --stack-name my-stack --config-file ./config.yaml \
    --config-profile Experiment-A \
    --version-description "Testing nova-2-lite for extraction"
```

### Process Documents with a Specific Profile

```bash
# Process with a specific configuration profile
idp-cli run-inference --stack-name my-stack --dir ./documents/ \
    --config-profile Production --monitor

# Pin an exact revision of that profile (reproduces what r7 recorded)
idp-cli process --stack-name my-stack --dir ./documents/ \
    --config-profile Production --config-revision 7 --monitor

# Process a test set with a profile and context
idp-cli run-inference --stack-name my-stack --test-set fcc-example-test \
    --config-profile Experiment-A \
    --context "Testing nova-2-lite extraction prompts" \
    --monitor
```

The `--config-profile` parameter (`--config-version` is the former name and
still works):
1. Validates the profile exists before starting processing
2. Stores the profile name as S3 object metadata (`config-version`) on uploaded documents
3. The processing pipeline reads and uses the specified profile's configuration

`--config-revision` travels the same way, as `config-revision` object metadata. Omit
it and the queue processor pins the profile's current revision instead.

## Prefix Mappings: assigning a profile by where a document lands

A profile can also be assigned by **destination** rather than by the submitter. An
admin declares a **config prefix mapping** — an S3 prefix in the Input bucket to a
Configuration Profile, optionally pinned to a revision — and every document arriving
under that prefix is processed under it.

This exists because the submitter is often not someone an admin controls. Specifying
a profile at upload time requires setting S3 object metadata
(`x-amz-meta-config-version`), which the web UI, the CLI and the SDK all do; an S3
replication rule, a partner's `aws s3 cp`, or a scanner appliance writing straight
into the bucket does not. Without a mapping every one of those documents is processed
under the single globally active profile. With one, a bucket laid out by business
unit, tenant or feed routes itself.

Manage them at **Configuration → Prefix Mappings** in the web UI. The page is
**Admin-only**, and that is an access-control decision rather than a convenience one:
a document's profile is the document-visibility partition for any user restricted by
`allowedConfigVersions`, so whoever writes a mapping decides which users can see the
documents landing under that prefix.

A deployment holds at most **200** mappings, and each mapping's optional description is
capped at **500 bytes** — in bytes rather than characters, so accented or non-Latin text
fits fewer than 500 characters, and the form field says so. The ceilings are enforced
when you save rather than left to DynamoDB: the whole mapping set is one item that
*every* queued document reads, so letting it grow past DynamoDB's 400 KB item limit
would be an ingest outage rather than a failed admin write. A description over the limit
is **refused** with a message naming it, not silently shortened, so a mapping that saves
is the mapping you entered.

### How a mapping is chosen

| Rule | Detail |
|---|---|
| **Most specific wins** | The longest matching prefix, so a sub-folder mapping beats the parent it sits under — see the worked example below |
| Exact keys outrank prefixes | An entry with no trailing `/` matches that one object key, and wins over any prefix entry however long |
| The trailing `/` selects the mode | `acme/invoices/` is a folder prefix; `acme/invoices/jan.pdf` is one object. You pick which in the form — **What this mapping matches** — and the slash is added or removed to match that choice, so the stored value is shown before you save |
| Matching is case-sensitive | S3 keys are, so `Invoices/` and `invoices/` are different folders and only one of them can be mapped |
| A disabled mapping never matches | It is kept, so you can turn one off without losing who created it and why |
| No root mapping | An empty prefix is refused: it would change every unmapped upload in the deployment, which is what the active profile already means |

**Most specific wins, which is what makes per-sub-folder overrides work.** Set a
broad mapping on a parent folder and narrower ones beneath it, as deep as you like;
each document is governed by the longest prefix that matches its key. Given these four:

| Mapping | Profile |
|---|---|
| `bob/` | `P-bob` |
| `bob/a/` | `P-a` |
| `bob/b/` | `P-b` |
| `bob/a/deep/` | `P-deep` |

| Upload | Governed by | Profile |
|---|---|---|
| `bob/a/x.pdf` | `bob/a/` | `P-a` |
| `bob/b/x.pdf` | `bob/b/` | `P-b` |
| `bob/a/deep/x.pdf` | `bob/a/deep/` | `P-deep` |
| `bob/c/x.pdf` | `bob/` | `P-bob` |
| `bob/x.pdf` | `bob/` | `P-bob` |

Three things that follow. A **sibling never captures another sibling** — `bob/a/` has
no bearing on `bob/b/x.pdf`. A **grandchild beats its parent**, so nesting is not
limited to one level. And a sub-folder with no mapping of its own falls back to the
nearest mapped ancestor rather than to no mapping at all, which is why `bob/c/x.pdf`
gets `P-bob` — a broad mapping on a parent governs everything beneath it that nothing
more specific claims. The order you create the mappings in has no effect.

The admin table lists mappings **most-specific-first**, which is the order resolution
evaluates them in, and flags any mapping that is shadowed by a longer one beneath it.
Shadowing is the one thing a longest-prefix rule makes genuinely hard to eyeball, and
the **Test a key** box resolves any key against the live set without uploading, which
is the quickest way to confirm a nested arrangement does what you intend.

⚠️ **A folder mapping must be stored with its trailing slash, and that is why the
form asks which you mean rather than reading the slash you typed.** The two modes are
one character apart and the failure is silent and total: `bob1` is an *exact object
key*, so it governs an object literally named `bob1` and governs nothing under
`bob1/`. Uploads land at `bob1/<filename>`, so such a mapping is stored, listed, and
never matches anything — every document is processed under the profile its own upload
named, with no mapping recorded against it. On the document list that is
indistinguishable from "the mapping deferred to the upload", so the conflict mode
reads as broken when in fact it was never reached. The **Config source** column is
what tells the two apart: a mapping that applied shows `Prefix mapping` and names the
prefix, and a mapping that never matched shows `Upload metadata` with no prefix at
all.

Two things the table does not make obvious. **An empty prefix set does not change
which profile a document gets** — with no mapping matching, it is processed under the
profile its upload named, or under the active profile, as before. The revision is the
one thing that moved: for an upload that names no profile it is now fixed when the
document arrives rather than when it is picked up for processing, so a backlog
draining across a revision promotion runs entirely on the revision published when each
document arrived instead of splitting across both. And **a mapping is not a security
boundary on ingest**: a principal holding `s3:PutObject` on the Input bucket chooses
its own prefix, and therefore its own profile, with no API call for anything to check.
It can also set `x-amz-meta-submission-source` to `test-studio` or `pii-anonymizer`,
the two values this solution's own producers write, which is the stronger of the two
levers — an object carrying one of those is exempt from mappings **entirely**, so a
refusing mapping does not refuse it. Any *other* value is ignored and the object is
mapped like any upload. Neither lever is reachable through the web UI: the presigned
POST it mints lists the fields the browser may send, and S3 rejects any other, so a
UI upload cannot claim to be an internal producer. [Strict tenant
isolation](multi-tenancy.md#strict-mode) closes the visibility half of this — a document
is refused when its key's tenant and its resolved profile's tenant disagree, whatever
metadata it carries — but not the write itself. Bound direct writers with IAM on
whatever writes there, and see [RBAC](rbac.md) for what the API layer does and does
not enforce.

### When the upload also names a profile

Each mapping states what happens when the object carries upload metadata naming a
*different* profile. Set it per mapping, in the create/edit form:

| Mode | Behaviour |
|---|---|
| **Mapping wins** (default) | The mapping decides. The upload's choice is ignored, and the override is recorded on the document so it is visible afterwards |
| **Upload metadata wins** | A profile named by the uploader takes precedence; the mapping applies only when none was named |
| **Refuse the conflict** | The document is refused at ingest and recorded as **Failed**, with the reason shown on the document. For prefixes where processing under the wrong configuration is worse than not processing at all |

Metadata that **agrees** with the mapping is not a conflict, so "Refuse the conflict"
does not fail documents the SDK or the UI stamped with the configuration the mapping
assigns. Agreement means the same profile **and the same effective revision** — an
upload naming no revision is compared against the profile's published revision, so it
agrees with an unpinned mapping and with one pinned to whatever is currently published,
and conflicts with one pinned to an older revision.

The web UI tells you what will happen before you upload: choose a prefix in the
**Upload Documents** panel and it states which profile will apply, warns when your
profile selection is about to be ignored, and disables the Upload button for a prefix
whose mapping would refuse the upload or that your configuration scope does not cover.

### Revisions

Leave the revision as **Published** and the mapping follows promotions, exactly as the
active profile does — promoting a revision moves every unpinned mapping with it,
through the existing publish/rollback control. Pinning a specific revision freezes
what that prefix runs until you change the mapping.

Pinning marks the revision **exempt from history pruning**, using the same mechanism a
Test Studio run uses, so later saves never push it out of the profile's history.
Deleting the mapping does not release that exemption: a test run may have pinned the
same revision, and nothing records which one asked for it. Release it with an explicit
revision delete.

⚠️ **That exemption is narrower than "the mapping cannot outlive its configuration",
and nothing at ingest tells you when it has.** Pruning is the only one of the three
ways a revision can go that the pin covers, which leaves two it does not: its stored
body still expires `DataRetentionInDays` after the revision
was cut (see [Retention](#retention)), and an Admin can still delete it outright, since
`deleteConfigProfileRevision` refuses only a profile's *current* revision. In either
case the mapping keeps resolving at ingest — the profile-existence check does not
look for the revision — and the document fails later, when the configuration is loaded.
A long-lived mapping pinned to an old revision is therefore worth re-checking against
the profile's revision history; a mapping left on **Published** has none of this to
worry about.

### Documents this deployment submits itself are exempt

Some documents are written into the Input bucket by the solution itself, with a
profile it chose on purpose, and a mapping never overrides those. They are identified
by a `submission-source` marker on the object, and **only by its exact value**:
`test-studio` or `pii-anonymizer`. An object carrying any other value — including a
differently-cased spelling of one of those — is treated as an ordinary upload, so it is
mapped, and refused by a "Refuse the conflict" mapping, like any other. These are the
only two producers in the solution that write the marker:

- **Test Studio runs** carry the profile and revision the run is defined by.
  Overriding it would not fail the run — it would produce accuracy and confidence
  numbers describing a configuration other than the one recorded.
- **PII-redacted copies** carry a companion profile that has no preprocessing hook,
  which is what stops a redacted document being redacted again.

The **Jobs/batch API** is *not* exempt, which is intended: it stamps metadata only
when its caller chose a profile, so a job with a choice is adjudicated by the conflict
mode like any other upload, and a job without one is mapped.

For prefixes with strict ownership, use **Mapping wins** or **Refuse the conflict**
rather than **Upload metadata wins**: metadata lets whoever uploads choose any profile.
A team that runs several profiles is best given one mapping per sub-prefix, and leaving
those mappings on **Published** keeps promotion an ordinary publish.

### A mapping whose profile does not exist

A document that lands under a mapping naming a Configuration Profile that does not
exist is **refused**: it is recorded as **Failed**, with a reason naming the mapping's
prefix and the missing profile, and it is not processed under the profile its upload
named or under the active profile. The routing policy for that prefix is known and
says the documents belong to a profile that cannot run, so processing them under any
other profile is exactly the re-routing a mapping exists to prevent. The same holds
on a reprocess that reads the mappings (one that names a profile, or one of a
document with no recorded profile), which refuses the request, and in the **Test a
key** dry run, which reports the refusal. A reprocess that keeps a document's
recorded profile reads no mapping, so no mapping refuses it.

It cannot normally happen: creating a mapping refuses a profile that does not exist,
and deleting a profile is refused while any mapping names it. Reaching it means the
profile went by another route, such as a direct write to the configuration table. Fix
it by recreating the profile or changing or deleting the mapping, then submit the
document again.

### When the mappings cannot be read

If the mapping set cannot be read when a document arrives — a throttle, a KMS or
table-policy denial, a misconfigured stack — the document is **not** held: it is
processed under the profile its upload named, or the active profile, with no mapping
applied, and `PrefixMappingLookupFailed` is published. Each such document (other than
the Test Studio and PII-anonymizer documents mappings never apply to) also carries
a **warning processing issue** (`config_prefix_mapping_lookup_failed`), shown beside its
configuration in the Document Details panel and counted in the document list's issue
badge, so the documents affected by the window can be found once the mappings are
readable. Each one normally has a recorded profile, which a reprocess that names no
profile keeps (one with none is assigned a profile through the mappings), so to apply
the mapping it missed, reprocess it **naming the mapping's
profile** (in the Reprocess dialog, or with `--config-profile`), which the mapping
reads as agreement rather than a conflict. The issue records the error's type, never its message, because
an AWS error message can carry a role ARN.

### Change history

Every create, edit and delete made through the API appends a record to the mappings'
**change history**: who made it, when, and the mapping as it was before and after. The
record is written in the same DynamoDB transaction as the change, so the history cannot
record a change that did not happen or miss one that did. It is append-only — nothing in
the solution updates or deletes a record — and it is kept for mappings that have since
been deleted. A principal with direct write access to the configuration table can still
alter records, as it can alter the mappings themselves; point-in-time recovery on that
table is the control for that, and a direct table write records no history at all.

On the **Prefix Mappings** page, open **Change history** to see the log newest first,
or use a mapping's **History** action to see only that mapping's changes. The API is
`listConfigPrefixMappingHistory`, below. The number of records is not capped: each one
is a separate item holding two entries' worth of fields, so it neither grows the item
ingest reads nor approaches DynamoDB's item-size limit.

### Checking a mapping before trusting it

The page has a **Test a key** box: give it an object key and it reports which profile
and revision would apply, which mapping matched, and why. Use it — a client-generated
prefix is often not the one you would guess. The SDK's batch upload, for instance,
writes to `<name>-<timestamp>/`, so a mapping on `my-batch/` matches nothing while
looking correct.

The same dry run (`resolveConfigPrefixMapping`) backs the Upload Documents panel's
preview, which an Author can reach, and there it is **scope-filtered**: for
a destination governed by a profile outside the caller's `allowedConfigVersions`, the
answer says only that the destination is outside their allowed configuration scope --
one fixed sentence, which is what the panel shows. The profile name, the revision **and
the mapping prefix** are all withheld.
Withholding the prefix matters because the caller supplied a *key*: answering
`a/b/c/d/x.pdf` with the mapping that governs it would say the boundary sits at `a/b/`,
and one probe at a time that walks out the routing policy the Admin-only mapping list
exists to protect. The caller still learns the actionable part, which is that the
destination is not theirs.

### Reprocessing

A reprocess request that names no profile (the SDK, `idp-cli reprocess` without
`--config-profile`, the MCP `reprocess` tool) keeps each document on the profile it was
last processed under, so it does not re-resolve prefix or attribute mappings or pick
up a newly active profile. To re-run a backlog under a new profile, name that profile:
in the Reprocess dialog, which always names one, or with `--config-profile`. A
document with no recorded profile is assigned one the way a new upload is, mappings
included. On such a reprocess from the beginning, a document whose recorded profile
has since been deleted is refused, with a result naming the profile
(`PROFILE_NOT_FOUND`), while the other documents in the request still run; name a
profile to reprocess it. A reprocess from the beginning that names a profile that
does not exist is refused the same way, before anything about the document changes. A reprocess from a later step, a send-back and a restart of
a failed run also keep the document's profile, but they are not checked this way:
on a deleted profile they are queued and fail when the run loads its configuration. The MCP `reprocess` tool takes no
profile, so it cannot move a document to another profile.

⚠️ **A reprocess is not a way around a mapping.** A profile chosen explicitly in the
Reprocess dialog is adjudicated by the same conflict mode that governs a profile named
at upload, because it is the same kind of request: under **Mapping wins** the mapping
overrides your choice, under **Upload metadata wins** your choice stands, and under
**Refuse the conflict** the re-run is refused rather than accepting the conflict that
was already refused at upload. A refusal rejects the **whole** reprocess request
rather than skipping the offending documents, so a partly-applied routing policy
cannot be the outcome.

One thing does still take precedence over a mapping, and it is a restriction rather
than a bypass: when no profile is named, the profile the document already carries. For
a user restricted by `allowedConfigVersions` that is also what keeps a reprocess from
moving their own document out of their scope.

A mapping that applies on reprocess supplies its **pinned revision** along with its
profile — both, or neither. A `revision` argument is honoured only where the *profile*
came from the caller or from the document's own pin; it is never applied on top of a
mapping-supplied profile, because revision numbers are per profile and `r7` carried
onto a different profile reads a configuration nobody asked for.

### Monitoring

Five CloudWatch metrics in the stack's namespace. They do **not** all come from one
place: every one has more than one emitter, so an alarm on them can fire for a datum
the queue sender never published. [Monitoring](monitoring.md) has the per-metric list;
the short form is the queue sender at ingest, the reprocess resolver on a re-run that
names a profile or is of a document with no recorded profile (one that keeps the
document's own profile reads no mapping), and, for `PrefixMappingLookupFailed`, the
upload resolver when it mints a presigned POST.

| Metric | Meaning |
|---|---|
| `PrefixMappingApplied` | A mapping **matched** this key. Read it as "a mapping was consulted", not "the mapping decided": it is also published when the conflict mode handed the decision to the upload's own metadata |
| `PrefixMappingConflict` | A mapping and upload metadata, or the profile a re-run names, disagreed and one of them won; the dimension names which. A **refusal** is not counted here — it publishes `PrefixMappingRejected` and nothing else |
| `PrefixMappingRejected` | A "Refuse the conflict" mapping failed a document |
| `PrefixMappingLookupFailed` | The mapping set could not be read, so documents fell back to previous behaviour. Each such document carries a warning processing issue |
| `PrefixMappingUnresolvable` | A mapping named a Configuration Profile that does not exist, and the document was refused. It is not also counted as `PrefixMappingRejected`. A missing **revision** is not detected — see below |

**Three of the five are alarmed.** `PrefixMappingLookupFailed` and
`PrefixMappingUnresolvable` fire on the *first* occurrence: the first means documents
are being processed with no mapping applied, and the second that every document
arriving at a prefix is being refused until the mapping or its profile is fixed. `PrefixMappingRejected` alarms on volume instead — more than five
refusals in each of two consecutive five-minute periods — because one refusal is the
mapping working as configured; a sustained stream of them means a producer is
submitting to a prefix whose mapping it does not satisfy. A read failure is deliberately
**non-fatal**: halting ingest for the whole deployment because a routing table could
not be read is worse than processing under the active profile, which is what every one
of those documents did before mappings existed.

⚠️ **`PrefixMappingUnresolvable` checks the profile, not the revision.** Ingest confirms
the mapped profile still exists; it does not look for a revision the mapping pins. A
mapping whose pinned revision has gone therefore passes ingest with no metric at all —
the document is stamped with that revision number and then **fails** later, when the
configuration is loaded, rather than being quietly processed under something else. The
two ways a pinned revision goes missing, and why pinning does not prevent them, are
under [Revisions](#revisions) above. Do not read a quiet
`PrefixMappingUnresolvable` as "every mapping still resolves".

## Attribute Mappings: assigning a profile by a document attribute

A profile can also be chosen by a [document attribute](./document-attributes.md), the
key-value pairs a producer attaches at upload: `document_type = bordereau` → profile
`bordereaux`. Manage them in the **Attribute mappings** section of **Configuration →
Prefix Mappings**; like prefix mappings, they are **Admin-only**, for the same reason.

An attribute mapping does not outrank anything. Attributes are set by whoever writes
the document, exactly as the `config-version` upload metadata is, so a matching
attribute mapping makes the same kind of claim that metadata naming a profile would
make, and the existing rules then decide:

| Order | Rule |
|---|---|
| 1 | A document this deployment submits itself is exempt from attribute mappings, as it is from prefix mappings |
| 2 | Upload metadata that names a profile wins over attribute mappings. Naming a profile outright is more specific than a rule that derives one |
| 3 | Otherwise the enabled attribute mappings the document's attributes match make the claim. A list-valued attribute matches when any of its elements is the value; values are typed, so the text `1` and the number `1` are different mappings. Matches that name different profiles refuse the document rather than guess, and a match naming a profile that does not exist refuses it |
| 4 | A prefix mapping that governs the document weighs the claim exactly as it weighs upload metadata, by its conflict mode: **mapping** (the default) keeps the prefix mapping's profile, **metadata** uses the claimed one, **reject** refuses a document whose claim disagrees. With no prefix mapping, the claim is used |

So an attribute cannot move a document out from under a prefix mapping that does not
defer to its producer, and **every scope check that applies to a named profile applies
to an attribute-claimed one**: an upload, a reprocess of a document with no recorded
profile, an MCP submission and the
**Test a key** preview are refused for a scoped caller when an attribute mapping would
claim a profile outside the caller's scope. The tenant boundary at ingest applies to the
resolved profile whatever chose it, so an attribute mapping cannot carry a document
across a tenant boundary either; such a document is refused.

An attribute mapping follows its profile's published revision; it does not pin one, and
an entry has no revision field. A
profile an attribute mapping names cannot be deleted until the mapping is deleted or
repointed. Each change is recorded in the mappings' own change log. A document's
**Config source** reads `attribute-mapping` when an attribute mapping chose its
profile. The upload page's preview takes the attributes you enter into account.
Attribute mappings publish `AttributeMappingApplied` when one chose a document's
profile and `AttributeMappingLookupFailed` when they could not be read; see
[Monitoring](monitoring.md#configuration-prefix-mappings).

## Profile Tracking in Document Processing

### How the Profile Is Tracked

When a document is processed, the configuration profile used is recorded:

1. **S3 Metadata**: The profile name is stored as object metadata on the document in S3
2. **DynamoDB**: The `ConfigVersion` attribute is saved with the document tracking record
3. **Provenance**: `ConfigSource` records *where* that profile came from, because the
   profile name alone does not answer "why this one?" It takes one of these values:

   | `ConfigSource` | Shown as | Meaning |
   |---|---|---|
   | `metadata` | Specified at upload | The object's own `x-amz-meta-config-version` named it |
   | `prefix-mapping` | Assigned by prefix mapping | A mapping decided it; `ConfigMappingPrefix` names which one |
   | `attribute-mapping` | Assigned by attribute mapping | An attribute mapping matched one of the document's attributes and decided it; `ConfigMappingPrefix` names the prefix mapping that deferred to it, when one governed the document |
   | `active-profile` | Active profile | Nothing named a profile, so the globally active one applied |
   | `document-pin` | Kept from the previous run | A reprocess with no explicit profile reused what the document already carried |
   | `explicit-request` | Chosen when reprocessing | A profile named in the Reprocess dialog |
   | `routing-rule` | Chosen by a routing rule | A routing rule's `run_from` action ran the document again under the profile it names (see [Review Routing](./review-routing.md#running-a-document-again)) |
   | `internal-producer` | Pinned by the submitting feature | A `submission-source` producer (Test Studio, the PII anonymizer) pinned its own |
   | `rejected` | Refused at ingest | A "Refuse the conflict" mapping failed the document, or a mapping named a profile that does not exist, and no configuration was applied to it. The row still shows the profile the **upload** declared — that is deliberate, since a document with no profile is invisible to every scope-restricted user, including the one whose upload was refused |

4. **UI Display**: The profile appears in the Document List table; the profile,
   its source, and the mapping prefix when one applied appear in the Document Details
   panel and in all export formats

   The Document List table carries the profile name only. Reading provenance is a
   per-document question — the list exists for scanning many documents at once, and a
   column repeating "Active profile" on every row buys nothing against the horizontal
   space it costs.

### Profile and Revision Selectors in Processing UIs

A **Configuration Profile** selector is available in:

- **Upload Documents** panel — the profile to process new documents with, plus a **Configuration revision** selector that defaults to the profile's current revision
- **Reprocess Document** modal — the same profile and revision pair, for reprocessing
- **Discovery** panel — the profile to save discovered schemas to

The selector lists every profile with its description and marks the one that is active.

## Test Studio Integration

The Test Studio fully supports configuration profiles for systematic benchmarking:

### Running Tests with Profiles
1. In the **Test Executions** tab, select a test set
2. Choose a **Configuration Profile**, and optionally a **Configuration revision**
3. Optionally add a context description
4. Click **Run Test**

### Profile Tracking in Results
- Each test run records the configuration profile and revision used
- The **Config Profile** column appears in the test runs list (clickable link to the configuration page)
- The test results detail view displays the profile prominently
- The test comparison view includes the profile for each compared run

### Export with Profile Data
- **CSV export**: Includes a `Config Profile` column with the profile name
- **JSON export**: Includes the `configVersion` field (the API name for the profile) in each test run record
- **Print view**: The profile is displayed in the results header

## Storage Architecture

### DynamoDB Key Format

Configuration profiles are stored in the `ConfigurationTable` DynamoDB table:

| Partition Key (`Configuration`) | Description |
|------|-------------|
| `Config#default` | Deployment baseline (updated by stack deployments) |
| `Config#Production` | User-created profile named "Production" |
| `Config#lending` | User-created profile named "lending" |
| `ConfigRevIndex#lending` | Revision metadata index for the `lending` profile |
| `Config#__active` | Sentinel pointing at the active profile (reserved; not a profile) |
| `ConfigPrefixMap#__index` | Every config prefix mapping, in one item (reserved; not a profile) |

The `Config#__active` sentinel exists so resolving the active profile at document-queue
time is a single `get_item` rather than a scan of every profile. `__active` is a
reserved name and cannot be used for a profile.

### Item Structure

Each profile item contains metadata as top-level DynamoDB attributes, plus the configuration data stored as a gzip-compressed Binary attribute:

| Field | Type | Description |
|-------|------|-------------|
| `Configuration` | String | Partition key (`Config#<versionName>`) |
| `IsActive` | Boolean | Whether this is the active profile |
| `Description` | String | Optional profile description |
| `CreatedAt` | String | ISO 8601 creation timestamp |
| `UpdatedAt` | String | ISO 8601 last-modified timestamp |
| `_compressed_config` | Binary | Gzip-compressed JSON containing all configuration data |
| `_config_storage` | String | Set to `"compressed"` for compressed format |
| `LatestRevision` | Number | Highest revision number cut for this profile |
| `PublishedRevision` | Number | Revision the profile's configuration currently reflects |

⚠️ **Uninstalling a feature before v0.6.10 removed both of these from whichever
profile was active at the time.** The feature platform's hook-registration Lambda
rewrote the whole head item and did not carry them forward, so a feature uninstall —
or the rollback of a failed feature install — left the profile with no revision
counter and no published pointer. That is visible as a history whose numbering
restarts, a **duplicated revision number**, and no *current* marker on any revision;
`LatestRevision` is recomputable from the surviving revision index, but any revision
cut after the loss reused a number and **overwrote the stored body of the earlier
revision with that number**, which is not recoverable, and neither is
`PublishedRevision`. The same write also cleared the profile's link to its Bedrock
Data Automation project. Fixed in v0.6.10; the fix does not reconstruct what an
affected profile already lost. If you have uninstalled a feature from a stack, treat
that profile's revision history as incomplete and export the configuration you are
running before relying on it.

### Compressed Storage

Configuration data (ocr, classification, extraction, classes, assessment, summarization, etc.) is gzip-compressed into a single DynamoDB Binary attribute. This overcomes DynamoDB's 400KB item size limit, supporting configurations with **3,000+ document classes**.

- **Write path**: Config data is serialized to JSON and gzip-compressed (achieving 37-95x compression ratios for typical JSON Schema configurations)
- **Read path**: Compressed items are auto-detected via the `_config_storage: "compressed"` marker and transparently decompressed
- **Backward compatibility**: Legacy uncompressed items (from older versions) are read as-is — no migration steps needed. On the next write, the config is automatically stored in compressed format.

### Every profile resolves against `default`

A profile is read by starting from the `default` profile and letting every key the
profile itself holds override it. A key the profile **holds** always wins —
including one deliberately set to an empty value, because absent is not the same
as cleared. A key it **lacks** is taken from `default`.

⚠️ **That is what makes a field added in a later release work on an older
profile.** A profile stores a complete configuration *as of the schema it was
saved under*, so it carries nothing for a field introduced afterwards; without
resolving against `default`, such a field would arrive from the code's own default
instead of your stack's. For a prompt the code default is empty, which is why
switching an older profile to a newly added mode used to fail every document.

The `_config_format: "full"` marker and the `_is_full_config()` heuristic (≥4
top-level sections) still exist, but they no longer decide whether a profile is
merged. They decide only whether a profile that *cannot* be resolved — because
the two configurations contradict a cross-field rule — can be returned on its own
rather than failing the read.

- **Write-back**: for a profile with no revision history, the resolved
  configuration is saved back, so the next read is a direct one and the
  configuration editor shows the real values rather than empty boxes. It is
  skipped when nothing changed. ⚠️ A profile **with** revision history is never
  written on read; a stack deployment records the resolution as a revision
  instead, as described in
  [Settings filled in from `default` are recorded as a revision](#settings-filled-in-from-default-are-recorded-as-a-revision).
- **Whether a profile is stack-managed is not resolved from `default`.** It is the
  profile's own record attribute, so reading a profile never changes it, and a
  write-back keeps it as stored.
- **Transparent**: no manual intervention required.
- ⚠️ **The backfill source is `default`,** which an administrator can overwrite
  with *Save as Default*. A field your profile lacks therefore adopts whatever
  `default` holds at that moment, which may be a customised value rather than the
  shipped one, and the write-back then freezes it into the profile. Set the field
  explicitly on the profile if you want it pinned.

## API Reference

The Web UI calls each operation below through the REST API dispatcher at
`POST /op/<operation>`. The operation names, parameters and return types are
declared in `nested/api-resolvers/src/api/schema.graphql`, which is the API
contract; no GraphQL service runs.

### Queries

| Query | Parameters | Description |
|-------|-----------|-------------|
| `getConfigVersions` | *(none)* | Returns list of all profiles with metadata (name, isActive, timestamps, description, revision counters) |
| `getConfigVersion` | `versionName: String!` | Returns the full configuration for a specific profile |
| `listConfigProfileRevisions` | `profileName: String!` | Returns the profile's revision history, newest first |
| `getConfigProfileRevision` | `profileName: String!`, `revision: Int!` | Returns the full configuration recorded in one revision |
| `listConfigPrefixMappings` | *(none)* | Every prefix mapping, most-specific first. **Admin only**, and deliberately *not* scope-filtered: a partially-hidden view of a longest-prefix rule cannot tell you which mapping wins |
| `resolveConfigPrefixMapping` | `objectKey: String!`, `metadataProfile: String`, `metadataRevision: Int` | Dry run — which profile and revision a key would process under, which mapping matched, and why. The two metadata arguments declare what the caller intends to send, since there is no object yet to read metadata from. Admin and Author (the dry run serves the upload form, and a Viewer cannot upload), and **scope-filtered**: an out-of-scope destination returns `outOfScope: true` with every naming field null, including `mappingPrefix` |

### Mutations

| Mutation | Parameters | Description |
|----------|-----------|-------------|
| `updateConfiguration` | `input: AWSJSON!, versionName: String, description: String` | Update a profile's configuration. Supports flags: `saveAsVersion`, `saveAsDefault`, `resetToDefault` |
| `setActiveVersion` | `versionName: String!` | Activate a specific profile (deactivates all others) |
| `deleteConfigVersion` | `versionName: String!` | Delete a profile and its revision history (fails if active or `default`) |
| `restoreConfigProfileRevision` | `profileName: String!`, `revision: Int!` | Save an earlier revision as the profile's current configuration (as a new revision) |
| `labelConfigProfileRevision` | `profileName: String!`, `revision: Int!`, `label: String`, `notes: String` | Label a revision (also exempts it from pruning) |
| `deleteConfigProfileRevision` | `profileName: String!`, `revision: Int!` | Delete one revision (Admin only; cannot delete the current one) |
| `putConfigPrefixMapping` | `prefix: String!`, `configProfile: String!`, `configRevision: Int`, `metadataPrecedence: String`, `enabled: Boolean`, `description: String` | Create or replace the mapping for `prefix`, which is its identity. Admin only. Omit `configRevision` to follow the profile's published revision; `metadataPrecedence` is `mapping`, `metadata` or `reject` |
| `deleteConfigPrefixMapping` | `prefix: String!` | Remove one mapping. Admin only. Does **not** release a revision pin the mapping made |
| `listConfigPrefixMappingHistory` | `prefix: String`, `limit: Int`, `before: Int` | The mappings' append-only change log, newest first: each entry's `seq`, `timestamp`, `actor`, `prefix`, `action` (`create`, `update` or `delete`) and the mapping `before` and `after`. `prefix` narrows it to one mapping, including one since deleted; `limit` is at most 100; pass the response's `nextBefore` as `before` for the next page. **Admin only**, and not scope-filtered, for the reason the list is not |

All revision operations are scope-checked at the **profile**: a revision is content
inside a profile, never its own access-control object. See [RBAC](rbac.md).

## Upgrade Considerations

### Stack Upgrades and Profile Independence

When you upgrade the IDP solution to a new release:

1. **`default` profile is updated** with new settings, prompts, or model defaults from the deployment — recorded as a new revision, so `default` r(n-1) → r(n) is a diff of exactly what the upgrade changed
2. **Managed profiles are overwritten** with the versions shipped in the release, so they always reflect its defaults
3. **Custom profiles keep every setting they hold** — a changed prompt or model default in `default` does not replace a value your profile already has
4. **Settings a custom profile lacks come from `default`** — typically a section the release adds. Every profile is read against `default` ([see above](#every-profile-resolves-against-default)), and for a profile with revision history the deployment records the filled-in result as a new revision by `system` ([see above](#settings-filled-in-from-default-are-recorded-as-a-revision)). From then on those values belong to the profile and later changes to them in `default` no longer reach it
5. **Rollback**: If an upgrade's configuration changes are unwanted, restore the previous revision of `default` from its revision history

### Managing Divergence

To incorporate new defaults into an existing profile:
- **Reset to Default**: Copy the entire current default into your profile (replaces all customizations)
- **Manual review**: Open your profile alongside the default, compare differences, and selectively update fields
- **UI diff highlighting**: Fields in your profile that differ from the current default are visually highlighted, making it easy to spot divergence

### Best Practices

1. **Export before upgrading**: Use the Export button to download your active profile's configuration before a stack upgrade (revision history also covers you, but an export is portable across stacks — and see the note on [`LatestRevision` and `PublishedRevision`](#item-structure) if you have ever uninstalled a feature from this stack)
2. **Review default changes**: After upgrading, compare your profile with the updated default to identify beneficial new settings
3. **Profile naming**: Name profiles after the use case or environment they serve (e.g., `lending`, `production`, `experiment-nova2-lite`). You no longer need to encode iterations in the name (`usecaseA_v1`, `usecaseA_v2`) — that is what revisions are for
4. **Document context**: Use profile descriptions and test run context fields to record what each profile is testing
