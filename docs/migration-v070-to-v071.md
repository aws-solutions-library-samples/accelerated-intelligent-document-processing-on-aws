---
title: "v0.7.0 → v0.7.1 Migration"
description: "The tightened access controls and what each role can no longer do, the extension Terraform runner's removal, Terraform state in S3, short sections read by one agent, discovery uploads, reporting tables, saved prices, idp-cli permissions, and host contract revisions 2 to 7"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# v0.7.0 → v0.7.1 Migration

A stack on v0.7.0 upgrades to v0.7.1 with one ordinary stack update, from the console
or with `idp-cli deploy`, and keeps its configuration profiles, documents, tracking
records, test sets, knowledge base and issued MCP credentials. The update adds one
global secondary index to the review-queue table and none to any other table. A stack on an earlier
release upgrades as [v0.6.18 → v0.7.0 Migration](./migration-v0618-to-v070.md)
describes, with the same two-update path from v0.6.13 or earlier, except that a
Terraform deployment on 0.6.15 or 0.6.16 now upgrades directly
([Terraform](#terraform)).

Most of what this page lists needs nothing from you. v0.7.1 tightens access controls
across the solution, and a user who works through the web UI as an Admin sees almost
none of it. Authors, Reviewers, Viewers, Annotators and users with a
configuration-profile scope see some operations narrowed, and scripts that call the
API, `idp-cli` or the SDK with credentials of their own may need a permission or a
changed call. Each item below says who is affected, what changes and what to do, or
says that nothing is needed.

## Before you upgrade

Check each of these that applies to you:

| If you … | Read |
|---|---|
| have Authors, Reviewers, Viewers or Annotators, or users with `allowedConfigVersions` | [Access control](#access-control) |
| name a LambdaHook or a `lambda` decision-model function in any configuration profile | [Function names need the `GENAIIDP-` prefix](#function-names-need-the-genaiidp--prefix) |
| call `autoDetectSections`, `startMultiDocDiscovery` or the single-document discovery operations from a script | [Discovery reads only the caller's own uploads](#discovery-reads-only-the-callers-own-uploads) |
| use Advanced (agentic) extraction | [Short sections go to one agent](#short-sections-go-to-one-agent) and [Other extraction changes](#other-extraction-changes) |
| have ever saved the Pricing page | [Saved prices](#saved-prices) |
| query the reporting database, or read its Parquet files directly | [Reporting database](#reporting-database) |
| use few-shot examples with images, document name or page-content patterns, or `$ref` in class schemas | [Configuration checks on save](#configuration-checks-on-save) |
| run `idp-cli delete`, `remove-deleted-stack-resources`, `process --test-set` or the blueprint commands with a narrowly scoped identity | [idp-cli and SDK](#idp-cli-and-sdk) |
| deploy with `idp-cli deploy --terraform` or a Terraform root configuration of your own | [Terraform](#terraform) |
| deployed with Terraform and `EnableExtensionTerraformRunner=true` | [The extension Terraform runner is removed](#the-extension-terraform-runner-is-removed) |
| have extensions installed, or build or install your own extensions | [Extensions](#extensions) and [Host contract revisions 2 to 7](#host-contract-revisions-2-to-7) |
| use the PII Anonymizer's Tokenize and restore mode with the LLM method | [PII Anonymizer](#pii-anonymizer) |

## Upgrade order

Update the main stack, then update each installed extension from its page in the web
UI (**Update**). An extension of v0.7.0 imports none of the main-stack exports whose
value the stack's preflight guards, so its presence does not stop the main stack's
update. When you update the main stack with `idp-cli deploy --wait`, every extension still
reading host values from exports is switched to Parameter Store afterwards
([Extensions](#extensions)).

To see before you start whether the update will be refused, run:

```bash
idp-cli upgrade check --stack-name <StackName> --template-url <the v0.7.1 template URL>
```

For a Terraform deployment, pass `--terraform-dir <dir>` instead, which plans the
upgrade without applying it ([Terraform](#terraform)).

## Access control

These changes come from the maintainers' own testing, and upgrading is recommended.
The web UI is updated with the stack and offers each role only what it may now do,
so most of them show up only as a disabled action or a read-only setting. A script
that calls the API sees a refusal instead. The
[permission matrix](./rbac.md#permission-matrix) is the full reference.

**What an Admin should check after the upgrade:**

1. Every LambdaHook and `lambda` decision-model function named in `default` and in the
   other profiles starts with `GENAIIDP-`
   ([below](#function-names-need-the-genaiidp--prefix)).
2. Authors scoped to exact profile names who are expected to create profiles have a
   pattern entry such as `claims-*` in their scope
   ([Authors and configuration profiles](#authors-and-configuration-profiles)).
3. No Cognito group the deployment relies on has a comma, whitespace, a square
   bracket or a double quote in its name
   ([Group names](#group-names)).
4. Scripts that call discovery or upload operations use keys and profiles their own
   identity created ([Discovery](#discovery-reads-only-the-callers-own-uploads),
   [Uploads and revisions](#uploads-revisions-and-test-sets)).

### Admin-only configuration settings

**Who:** Authors, and anyone who edits configuration profiles without the Admin role.

**What changes:** an Author's save or revision restore that changes `hitl`,
`malware_scanning`, `model_routing`, `preprocessing`, `postprocessing`,
`value_protection`, a step's `postHook` list, or any field naming a function or
endpoint a step invokes (a field named `arn` or `endpoint` or ending in `_arn`, such as
`model_lambda_hook_arn`) is refused with 403, and the refusal names the settings, as a
change to `routing` already was. The
Configuration editor shows those settings read-only, with a note, to anyone who is not
an Admin. An Author's other changes save as before. A configuration uploaded with
`idp-cli` or the SDK is not role-checked; it is authorized by the caller's AWS
credentials.

**What to do:** an Author who changes these settings asks an Admin to do it. See
[Routing rules and other Admin-only settings](./rbac.md#routing-rules-and-other-admin-only-settings).

### Function names need the `GENAIIDP-` prefix

**Who:** anyone whose profiles name a LambdaHook function or a decision model whose
backend is `lambda`, including Admins.

**What changes:** the function's name must start with `GENAIIDP-`, the prefix the
pipeline roles' invoke grants are scoped to, in every form Lambda accepts (a full ARN,
an ARN with an alias, a bare name, `name:alias`). A save from the web UI that sets or
changes one to a name without the prefix is refused with a `ValidationError` naming the
setting. A save that creates a profile checks every such function it names, including
one copied unchanged from `default` or another profile, so while `default` names a
function without the prefix, a new profile that keeps that setting is refused and the
refusal names `default`. An existing profile that already stores such a name stays
editable as long as the save leaves the value unchanged, and a revision restore and
Reset to default are not checked, because they are the ways back from a bad profile.
The pipeline roles' invoke grants already covered only `GENAIIDP-` functions, so such a
setting could not be invoked by the pipeline before this release either.

**What to do:** deploy the function under a name that starts with `GENAIIDP-` and, as
an Admin, correct the setting in `default` first and then in each profile that carries
it. The settings are each step's `model_lambda_hook_arn` and the `endpoint` of a
decision model whose backend is `lambda`.

### Authors and configuration profiles

**Who:** Authors, and Admins who manage their scope.

**What changes:** Authors can now create configuration profiles. An Author with no
configuration scope may create a profile under any new name; one scoped by a pattern
(`claims-*`) only under a matching name; one scoped to exact names creates none, and
sees the create actions disabled with the reason. `default`, the stack-managed
profiles, prefix mappings, deleting profiles and Quick Start stay Admin-only.

**What to do:** nothing, unless an Author scoped to exact names should be able to create
profiles; give that Author a pattern entry. See
[Who can create a profile](./configuration-profiles.md#who-can-create-a-profile).

### Documents, review data and failure detail

**Who:** Viewers, Reviewers, Authors and Annotators, and scripts that call the API as
one of them.

**What changes:**

- A document's review status, review drafts and a workflow case's review result are
  served only to Admins, Reviewers and Annotators.
- Stack traces of failed processing functions are shown to Admins only. Every role
  still sees each failure's error type and message.
- For a Viewer or Reviewer, document reads (`getDocument`, the document version and
  history operations, document chat, `revealProtectedValues`, `protectReviewEdits`, the
  Error Analyzer's document tools) answer a key no document is tracked under with the
  same 403 as a withheld document, and the file operations (`getFileContents`,
  `getFilePresignedUrl`, `getFilePresignedUrls`) refuse an Input, Output or Evaluation
  Baseline object no tracked document owns. A file-contents request for a reporting
  bucket object is refused with 403.
- A Test Studio run's document is recognised as one everywhere, including by its
  `SubmissionSource` or its run's folder alone. It is refused to a Reviewer on the legacy
  review operations, left out of bulk Skip All Reviews and Send to review, kept out of
  review queues, and refused to a caller without Test Studio on the review-queue,
  protected-value, chat, MCP `get_results` and `status` operations. A queue item of
  such a document placed by an earlier release is withdrawn when the document runs
  again or when its Reviewer lists or claims items.
- For a user with `allowedConfigVersions`, a Knowledge Base answer that cites a document
  outside that scope is withheld.

**What to do:** nothing in the web UI. A script that relied on any of these reads under
a narrower role runs under a role that may read them. See
[Test Studio run documents](./rbac.md#test-studio-run-documents) and
[Scope Enforcement Points](./rbac.md#scope-enforcement-points).

### Chat sessions

**Who:** document chat users and integrations that post to a chat session.

**What changes:** `sendChatDocumentMessage` and the streaming chat route check, before
a turn is accepted, that the caller may read the document, that it is within their
profile scope, and, for a role without Test Studio, that it is not a Test Studio run's
document. A processor (`assistant_*`) message that carries a user identity is refused
unless that user is already recorded as the session's owner, and never creates an
owner record.

**What to do:** nothing, unless an integration posts processor messages on behalf of a
user who does not own the session; post as the session's owner.

### Discovery jobs

**Who:** Authors who use discovery.

**What changes:** an Author sees and deletes only the discovery jobs they started. A job
written before 0.7.0, which records no owner, is listed to Admins only. A discovery job
that is still running cannot be deleted.

**What to do:** nothing; an Admin can still see and delete every job.

### Uploads, revisions and test sets

**Who:** Authors, and scripts that upload, reprocess or manage test sets.

**What changes:**

- Uploading or reprocessing a document under a configuration revision other than its
  profile's published one is limited to the users who could restore that revision: an
  Author for a profile they can edit, and only an Admin for `default` or a
  stack-managed profile. The upload and reprocess revision pickers offer only those
  revisions; Test Studio runs keep every revision.
- `uploadDocument` and `uploadSampleDocument` refuse a profile or revision that does not
  exist, and an upload over an existing document is refused while that document is in
  a review queue or outside the caller's profile scope.
- `setActiveVersion` refuses the names the configuration table reserves for its own
  records, as saving a profile does.
- Only an Admin may set a test set's `claimLeaseMinutes`.
- Only an Admin may run a blueprint sync naming a project that another profile the
  caller could not edit uses.
- An Author deletes only the fine-tuning jobs they started; a job started before this
  release can be deleted by an Admin only.
- `listConfigProfileRevisions` returns another user's address in `createdBy` only to an
  Admin. Others see their own address, `system` and extension names, and null for a
  revision another user saved.

**What to do:** a script that uploads under a pinned revision, names a profile that
does not exist yet, or sets `claimLeaseMinutes` runs as a user who may do so, or creates
the profile first. See [Running a chosen revision](./rbac.md#running-a-chosen-revision)
and [Scope Is Enforced at the Profile, Never at the Revision](./rbac.md#scope-is-enforced-at-the-profile-never-at-the-revision).

### Reviews and review queues

**Who:** Reviewers and Annotators, and the Admins who assign them.

**What changes:** a bulk Skip All Reviews job checks its requester's groups before every
page and stops as Failed with `role_revoked` once they no longer hold Reviewer or Admin
(or Admin, for a job submitted as one), including when their account is disabled;
documents already skipped stay skipped. The Assign dialog of a review queue lists only
the Annotators the selected items can go to, and a user who is both Annotator and
Reviewer is judged by the queue's Eligible Annotators list, where being a Reviewer used
to let them be assigned on any Production queue.

**What to do:** add a Reviewer who should be assignable on a queue to its Eligible
Annotators list. See [Human review](./human-review.md) and
[Review queues](./review-queues.md).

### The Analytics agent

**Who:** users of Document Analytics and the Analytics agent in Agent Chat.

**What changes:** the agent's Python is limited to the modules analysis needs, and runs
with processes refused. Every run first installs a guard in the Code Interpreter
session that refuses starting processes, opening sockets, loading native code, reading
`/proc`, `/sys` and `/dev`, and writing outside the working and temporary directories;
if the guard cannot be installed, the code does not run. The guard works inside the
process the code runs in, so it narrows what the code can do rather than bounding it;
the boundary is the Code Interpreter session itself (see
[What the agent's code can do in a session](agent-analysis.md#what-the-agents-code-can-do-in-a-session)).
Code may use pandas, NumPy,
matplotlib, SciPy, seaborn and listed parts of the standard library. Code outside those
limits is returned to the agent with an error instead of being run. For a role without Test Studio, rows of a deleted Test Studio run are left out of
its queries. Its Code Interpreter session is stopped at the end of each answer instead
of staying open for 15 minutes.

**What to do:** nothing. Charts, tables and statistics work as before. See
[What the agent's code can do in a session](./agent-analysis.md#what-the-agents-code-can-do-in-a-session).

### The web UI's content security policy

**Who:** deployments that put the web UI behind a proxy or inject content of their own
into it.

**What changes:** the web UI serves the Monaco code editor itself instead of loading it
from a public CDN, and the content security policy allows scripts from the web UI's own
origin only, and stylesheets from that origin and inline styles. A browser with no route to the public internet now gets a
working editor.

**What to do:** nothing, unless you add scripts or stylesheets from another origin to
the web UI; those are now blocked. See
[Monaco editor](./deployment-private-network.md#monaco-editor-served-with-the-web-ui).

### Group names

**Who:** deployments with Cognito groups of their own, such as groups mapped from an
external identity provider.

**What changes:** every reader of the Cognito group claim uses one parser, so a
malformed value such as `[Admin` reads as no groups everywhere, including in sample
extension backends that used to read it as a group.

**What to do:** make sure no group name the deployment relies on contains a comma,
whitespace, a square bracket or a double quote. See [Group names](./rbac.md#group-names).

## Discovery reads only the caller's own uploads

⚠️ **Who:** scripts that call `autoDetectSections`, `startMultiDocDiscovery` or the
single-document discovery operations on keys they did not get from an upload.

**What changes:** single-document discovery, auto-detected sections and multi-document
discovery folder jobs read, from the discovery bucket, only objects the caller
uploaded, as multi-document zip uploads already did. This holds for every role, Admins
included. A folder job must name a prefix; one that reads the Input or Test Set bucket
is held to the caller's profile scope. Auto-detected sections come back in page order
and never overlap.

**What to do:** upload each document through the API first, with
`uploadDiscoveryDocument` or `uploadMultiDocDiscoveryZip`, and pass the key it returns.
A document uploaded before this release has to be uploaded again to be read. The web
UI already does this. See [Role-based access control](./rbac.md).

## Short sections go to one agent

**Who:** every profile that uses Advanced (agentic) extraction, including existing ones
that never set the new settings.

**What changes:** `extraction.agentic.single_agent_token_limit` (**Single agent token
limit**, default `12000` tokens) sends a section whose OCR text is estimated within the
limit to one agent instead of sharding it, so values that depend on two parts of the
section can be worked out. Sections over the limit, sections over
`single_agent_page_limit` pages (default `30`) and image-heavy sections are still
sharded. The limit is lowered to the room the extraction model's context window leaves
for page text. On the ExtractBench Pro sample this raised accuracy on the affected
sections with Claude Sonnet 5 and 5.5. The extraction of such sections changes, and so
can its cost and duration.

**What to do:** nothing, to take the new behaviour. Set
`single_agent_token_limit: 0` on a profile to shard every section as before. Raise the
limit only after testing your own long documents, because a much larger limit lost
documents to the Lambda time limit. A release before this one ignores both settings,
so rolling back is safe. See
[Scalable extraction for large documents](./extraction-and-confidence.md#scalable-extraction-for-large-documents-sharding).

## Other extraction changes

**Who:** profiles that use Advanced extraction, and anyone who reads extraction
warnings or the Step Functions executions.

**What changes:**

- `max_images_per_agent` now limits how many different pages Advanced extraction's
  `view_image` tool may open (default `20`, `0` means no limit), and the tool can open
  any page of the section. The tool used to be given only the first
  `max_images_per_agent` pages. The images attached to the agent's prompt are still
  the first `max_images_per_agent` pages.
- An agent that leaves lists unfinished, where the OCR text holds a substantial table,
  gets up to three follow-up turns; what stays unfinished is reported as an
  `extraction_unfinished_lists` warning.
- When the Lambda time limit stops the agent, what it had committed is kept with an
  `extraction_time_limit_reached` warning instead of being retried from nothing. A
  section whose geometry pass reaches the deadline keeps its values and confidence with
  an `assessment_geometry_deadline_reached` warning.
- A document of more than 30 sections runs its extraction, assessment and rule
  validation loops as Distributed Maps, one child execution per section, so it no longer
  exhausts its execution's history. They appear as Map Runs named
  `ProcessSectionsDistributed` and `ValidatePolicyRulesBySectionDistributed`. The web UI's flow view, the Error Analyzer and the
  monitoring timeline follow a failure into the child execution.
- New and opt-in, off by default: the correction pass
  (`extraction.agentic.correction_pass.enabled`), packet `schema_enforcement`, section
  search (`SectionVectorSearch`), and `x-aws-idp-row-key` on a list.

**What to do:** nothing, unless a profile sets `max_images_per_agent` to keep the agent
away from later pages, or automation counts Step Functions executions per document,
which now include the child executions of a long document. See
[Extraction and confidence](./extraction-and-confidence.md) and
[The section Maps](./configuration.md#the-section-maps-inline-for-most-documents-child-executions-for-large-ones).

## Configuration checks on save

**Who:** anyone who edits configuration profiles.

**What changes:**

- A few-shot example image is read only from the Configuration bucket. An image path in
  another bucket, a whole-bucket path, or a local path outside `ROOT_DIR` is skipped
  with a warning, and the example is used without its image.
- A document name or page-content pattern that cannot be compiled, or that is over 1,000
  characters, is refused when a profile is saved, naming where it is, unless that entry
  already stores it. A stored pattern the regular expression engine rejects is now
  ignored and logged instead of failing the document.
- The web UI's schema editor refuses to save while any class holds a `#/$defs/`
  reference that names nothing in the configuration, and warns about an attribute whose
  `$ref` nothing defines.
- A saved Test Studio label that newly breaks the class schema's list sizes or required
  fields is refused.
- Rule discovery and rule validation both read `x-aws-idp-document-page-content-regex`.
  A class carrying only the old spelling `x-aws-idp-page-content-regex` has it honoured
  with a warning, and the Policy Schema editor renames it on the next save.

**What to do:** copy few-shot example images that live elsewhere into the Configuration
bucket and point the examples at them, correct any pattern or `$ref` the editor reports
before the next save, and rename `x-aws-idp-page-content-regex` to
`x-aws-idp-document-page-content-regex`. See
[Where example images may be read from](./few-shot-examples.md#where-example-images-may-be-read-from)
and [Policy discovery](./policy-discovery.md).

## Saved prices

⚠️ **Who:** deployments that have ever saved the Pricing page. A saved table overrides
the defaults, so it keeps the earlier prices.

**What changes:** Lambda compute is now priced at the arm64 rate ($0.0000133334 per
GB-second, the `us-east-1` list price), where the earlier default used the x86_64 rate
and was about 25% high. Claude Opus 4.5 to Opus 5 calls through `us.` and `eu.` profiles
are priced at the regional rate, where the earlier rows carried the global rate and were
10% low, and Claude Haiku 4.5's cache write is $1.375. A stack that has never saved the
Pricing page gets the new prices on its update. Reporting rows written before the update
keep the price they were written with.

**What to do:** on the Pricing page, choose **Restore default price** on the
`lambda/duration` `gb_seconds` row, on each `us.` and `eu.` Claude Opus 4.5 to Opus 5
row and its `:1m` row, and on the Claude Haiku 4.5 rows, then **Save changes**. If you
have no other custom prices, **Restore default (All)** does it in one step. See
[Cost calculator](./cost-calculator.md#3-processing-infrastructure).

## Reporting database

⚠️ **Who:** deployments with a class whose name contains `/ \ : * ? " < > |` or `~`,
anyone who reads the reporting bucket's Parquet files by name rather than through
Athena, and deployments whose roles carry a permissions boundary or are under a
service control policy.

**Metering files the hour-partition migration moved.** The metering migration now
deletes each file it moves with every version, and on this update it runs once more
to delete every version of each old-layout `metering/date=X/` key whose latest entry
is a delete marker, which is how a migration in an earlier release left the files it
moved; a key deleted by any other means, such as a lifecycle expiration, is deleted
the same way. Its role needs `s3:ListBucketVersions` and
`s3:DeleteObjectVersion` for both. If a permissions boundary or service control policy
denies them, the two steps behave differently. On a stack that still has metering
files in the old layout, moving them fails and the stack update rolls back, and every
file copied before the delete was refused is left under both its old and its new
name; once the rollback restores the earlier `metering` table, Athena reads both and
counts those rows twice. To clear them, grant the two actions to the identity that
runs `scripts/migrate_metering_hour_partition.py` and run it: it copies each such file
again and deletes the original with every version. The sweep of earlier versions
does not fail the update: when it is refused, or runs out of the time its invocation
has left, it records that only in the `MeteringHourMigrationFunction` log group (CloudFormation names it `<stack name>-MeteringHourMigrationFunctionLogGroup-<suffix>`), and the versions it left are deleted when you
run the same script.

The custom resource now migrates at most 25,000 old-layout metering files inline,
where it migrated 30,000 before, because each file also has its versions listed. A
stack with more fails the update before its `metering` table changes, and the stack
rolls back. Count the old-layout files first with the listing in
[`metering` partitioning](./reporting-sql-layer.md#23-metering-partitioning-write-time-not-queue-time),
and above that number run `scripts/migrate_metering_hour_partition.py` before the
update. Only a stack that has not updated since a release before 0.6.7 has them in any
number; a stack that ingested during an earlier update may hold a few.

**What changes:** every document and every class keeps reporting data of its own. A
document key with characters other than letters, digits, `.` and `-` gets a new file
name (`folder/W2_2024.pdf` becomes `folder~2FW2~5F2024.pdf_section_1.parquet`); the
`document_id` column is unchanged, so queries do not change. A class whose name
contains one of the characters above gets a new S3 prefix and, because its earlier
table points at the earlier prefix, a new table
`document_sections_<name>_<12 hex digits>`. Two classes whose table names would
collide (`bank-statement` and `bank_statement`) get a table each. A data set the
reporting step did not save is now logged and counted in the `ReportingDataNotSaved`
metric. Deleting a Test Studio run deletes its rows from the reporting database,
with every earlier version of each object, so they cannot be restored from the
versioned bucket. The evaluation, review and section tables recognise dates with no
fixed end, where they stopped at 2030-12-31; a section table created earlier is
updated the next time a document of its class is saved.

**What to do:** for such a class, query both tables, or combine them in a view with
`UNION ALL`, because its rows from earlier releases stay in the earlier table. No shipped
configuration has such a class. To remove the reporting rows of Test Studio runs deleted
before this release, run `idp-cli clean-test-run-reporting` and then again with
`--apply`. The identity that runs it needs the permissions listed under
[`clean-test-run-reporting`](./idp-cli.md#clean-test-run-reporting), which include
`s3:ListBucketVersions` and `s3:DeleteObjectVersion` on the reporting bucket. See [Object and table names](./reporting-database.md#object-and-table-names).

## idp-cli and SDK

**Who:** anyone who runs `idp-cli` or the SDK with an identity whose permissions are
listed rather than broad, and scripts that read the CLI's output or exit status.

**What changes, and the permissions each needs:**

- **`idp-cli delete`** now stops the deployment's running Glue crawlers, disables its
  knowledge base ingestion schedules and stops its running ingestion jobs before it
  deletes the stack, and with `--wait`, once the stack is `DELETE_COMPLETE`, it
  deletes the Blueprint mode projects and blueprints the stack created (and no longer
  any whose name merely begins with `<stack>-`), the Lambda network interfaces of a
  VPC deployment (waiting up to 25 minutes while one is still attached), and the two
  Knowledge Base IAM roles the stack retained. It needs `dynamodb:Scan` on the
  configuration table, the Bedrock Data Automation and Textract project and blueprint
  permissions, `cloudformation:DescribeStackEvents`,
  `cloudformation:ListStackResources`, `ec2:DescribeNetworkInterfaces`,
  `ec2:DeleteNetworkInterface`, `scheduler:GetSchedule`, `scheduler:UpdateSchedule`,
  `iam:PassRole` on the schedules' role, `bedrock:ListIngestionJobs`,
  `bedrock:StopIngestionJob`, `glue:GetCrawler` and `glue:StopCrawler`. A step that fails
  does not stop the delete. See [`delete`](./idp-cli.md#delete).
- **`idp-cli remove-deleted-stack-resources`** checks every enabled Region by default,
  recognises a stack of this solution by its template description rather than its name,
  also removes log groups in every naming shape and the `available` network interfaces
  of deleted VPC stacks, reports what it cannot resolve under **Warnings**, and exits 1
  when a Region's listing failed or was partial. It needs `ec2:DescribeNetworkInterfaces`,
  `ec2:DeleteNetworkInterface`, `lambda:GetFunction`,
  `cloudformation:ListStackResources` and `cloudformation:DescribeStackEvents`. Add a
  `--region` to `--check-stack-regions` when it is reported under **Errors**. See
  [remove-deleted-stack-resources](./idp-cli.md#remove-deleted-stack-resources).
- **`idp-cli config-sync-blueprints --direction cleanup-orphaned`** deletes only
  blueprints its own stack owns, and every blueprint command refuses a profile name that
  does not exist (the SDK result's new `refused` field). With your own credentials it
  needs `bedrock:ListDataAutomationProjects`, `textract:ListProjects`, `dynamodb:Scan` and
  `dynamodb:UpdateItem` on the configuration table. `idp-cli config-delete` now deletes the
  profile's own blueprint project as the web UI does, and refuses a profile a prefix or
  attribute mapping names. See
  [config-sync-blueprints](./idp-cli.md#config-sync-blueprints).
- **`idp-cli process --test-set`** finds the test runner from the host's Parameter
  Store values, or else from the stack, so it needs `ssm:GetParameters` on
  `/idp/<StackName>/*` or `cloudformation:DescribeStackResource` on the stack and its
  nested stacks, instead of `lambda:ListFunctions`. Following a test run with `--monitor` or `status --batch-id`
  needs `dynamodb:GetItem` on the tracking table.
- **`idp-cli` finds a deployment through Parameter Store** for `process`, `status`,
  `download-results`, the configuration, Test Studio, review, `chat` and tenancy
  commands, with no `cloudformation:` permission, and falls back to CloudFormation for
  an earlier release. `deploy`, `delete`, `upgrade`, `tenancy deploy-policies` and the
  MCP commands still need CloudFormation. See
  [How idp-cli finds a deployment](./idp-cli.md#how-idp-cli-finds-a-deployment).
- **`--profile`**: `--profile=NAME` now selects the profile, a command line that names
  two different profiles or a `--profile` with no name is refused, and the profile is
  set in `AWS_PROFILE` for the AWS CLI, SAM and Terraform processes a command starts.
- **`idp-cli config-upload`** refuses, and writes nothing, when the target profile
  cannot be read for any reason other than not existing; it used to rebuild the profile
  from `default`. **`config-download --format minimal`** now always states
  `use_aws_blueprints`; a Blueprint-mode profile created from an earlier minimal file
  became a Pipeline-mode profile, and setting `use_aws_blueprints: true` on it repairs
  it.
- **`idp-cli status --document-id`**, **`reprocess --document-ids ... --monitor`** and
  the MCP `reprocess` and `status` tools now report the documents themselves. The MCP
  `reprocess` tool returns the queued documents in `document_ids`, and `batch_id` is
  null unless the request named a batch; `status` takes `document_ids` as an
  alternative to `batch_id`.
  A client that read `batch_id` from a reprocess by document id reads `document_ids`.
  The tool descriptions reach an existing deployment with this update.
- **`idp-cli upgrade check`** pointed at a Terraform deployment's label stack without
  `--terraform-dir` exits 1 and names that option.
- **The SDK's chat** keeps the conversation memory it writes for the stack's
  `DataRetentionInDays` (365 days when it cannot be read, with a warning). It used to
  take the calling process's `DATA_RETENTION_DAYS` and, where that was unset, never
  expire.

**What to do:** add the permissions above to any scoped identity that runs these
commands, and update scripts that read `batch_id` from the MCP `reprocess` tool or
relied on the exit status of `remove-deleted-stack-resources`.

## Terraform

- ⚠️ **A new `idp-cli deploy --terraform` deployment keeps its state in S3 by
  default.** The bucket is `idp-tf-<stack-name>-<account-id>-<region>`, encrypted,
  versioned and private, with the lock table `idp-tf-lock-<stack-name>`, both created by
  the deploy. A directory an earlier deploy used keeps the backend it has, so an
  existing local-state deployment stays local. A first deploy that finds no state for a
  name whose label stack exists is refused instead of planning the deployment a second
  time. **Action:** pass `--terraform-state local` for a throwaway deployment that
  should keep its state in the directory; give the identity running `idp-cli` the
  [state bucket permissions](./terraform.md#keeping-the-state-in-s3); to move an
  existing local state into S3, deploy it once with `--terraform-state s3`, which checks
  every resource arrived and moves the local files to a private backup, and refuses when
  the bucket already holds a state for the name.
- **A deployment on 0.6.15 or 0.6.16 upgrades directly** with `idp-cli deploy
  --terraform`, which clears the dependencies that caused `Error: Cycle` and recreates
  an inline policy the apply removes. In a root configuration of your own, run
  `idp-cli terraform rewrite-dependencies` (with `--clear-declared` from 0.6.15 or
  0.6.16) after `adopt-awscc --apply` when the plan reports the cycle. See
  [Upgrading to the release whose functions are container images](./terraform.md#upgrading-to-the-release-whose-functions-are-container-images).
- **Check an upgrade without applying it** with `idp-cli deploy --terraform
  --terraform-plan-only`, or `idp-cli upgrade check --terraform-dir <dir>`. See
  [Checking an upgrade before it runs](./terraform.md#checking-an-upgrade-before-it-runs).
- **A root configuration of your own that skips `idp-cli terraform adopt-awscc`** now
  plans a failure on a name already in use rather than deleting the resources earlier
  releases created with `awscc`. Do not apply such a plan; run `adopt-awscc` and plan
  again. A directory with its own `backend.tf` is now recognised as an update.
- **The first apply after the upgrade** lists each role's IAM-propagation wait as an
  in-place update (20 seconds instead of 10, and 20 instead of 15 after a policy a
  custom resource uses), brings the read-only label stack up to date with the
  deployment's settings, and, with an OpenSearch Serverless knowledge base, replaces
  the data access policy's principals and description with the template's, keeping the
  knowledge base's service role throughout.
- **A destroy of a deployment whose functions are in a VPC takes about 25 minutes
  longer**, because it waits between deleting the functions and their roles so that
  Lambda releases the network interfaces. A deployment last applied with an earlier
  module destroys without the wait, so apply this release first, or delete the left-over
  interfaces afterwards with `idp-cli remove-deleted-stack-resources`. See
  [Deleting a deployment whose functions are in a VPC](./terraform.md#deleting-a-deployment-whose-functions-are-in-a-vpc).
- **Deleting no longer breaks API Gateway logging for the rest of the Region.** With
  `ManageApiGatewayAccountSettings=true`, both delete paths keep the retained logging
  role while the Region's setting still names it. See
  [Monitoring](./monitoring.md#manageapigatewayaccountsettings--one-deployment-per-region-owns-the-api-gateway-logging-role).

## The extension Terraform runner is removed

**Who:** deployments made with Terraform whose `EnableExtensionTerraformRunner` was
`true`, where an Admin installed, updated or uninstalled extensions with **Run in this
account** on the extension's page.

**What changes:** v0.7.1 no longer bundles a Terraform binary, and the extension
Terraform runner is removed: the update deletes its ECS cluster, task definition,
roles, managed policies and log group, and the extension page no longer offers **Run in
this account**. `startExtensionTerraformRun` and `getExtensionTerraformRun` remain,
Admin only, and refuse every call with "The extension Terraform runner was removed in
0.7.1; run the commands shown on the extension's page." What the runner left is kept,
unchanged: its state bucket (versioned and retained) with each extension's state at
`extensions/<host>-feature-<id>/terraform.tfstate` and the `installed-module.zip` record
beside it, and the permissions boundary policy on every role a run created. The update
also adds the Parameter Store values `/idp/<host>/ExtensionTerraformStateBucketName` and
`/idp/<host>/ExtensionTerraformPermissionsBoundaryArn`, which a 0.7.0 host does not
have and `idp-feature-cli deploy --terraform --terraform-state runner` reads. The runner's runs table is kept
too, unused, and a later release removes it. The parameter stays for this release so
that parameter files keep working, and now only keeps those resources.

**What to do:**

1. Before you update, let every run in progress finish. A run's task stopped by the
   update can leave its lock file, `extensions/<host>-feature-<id>/terraform.tfstate.tflock`,
   in the state bucket.
2. Leave `EnableExtensionTerraformRunner` as it was. Setting it to `false` removes the
   bucket policy, the boundary policy and the Parameter Store values that the state and
   the roles the runner created depend on.
3. After the update, install, update and uninstall extensions with the commands the
   extension's page shows. On this host the page's configuration keeps its state in the
   runner's bucket, tags every resource `idp:extension-runner=<host>` as the runner did,
   and gives the command with `--terraform-state runner`. For an extension the runner
   installed, prefer that `idp-feature-cli deploy --terraform --terraform-state runner`
   command: it also keeps the `installed-module.zip` record that its next update and
   its uninstall read.
4. Give whoever runs those commands read and write access to the extension's state
   object, its `.tflock` lock file and `installed-module.zip` in the state bucket,
   `kms:Decrypt` and `kms:GenerateDataKey` on the stack's `CustomerManagedEncryptionKeyArn`
   when it has one, and `ssm:GetParameter` on the two Parameter Store values for the
   command line. The commands need Terraform or OpenTofu 1.10 or later, for S3-native
   locking.
5. If a command reports that the state is locked and no other apply is running, release
   it with `terraform force-unlock <lock id>` from the directory configured with that
   backend, or delete the `.tflock` object.

See [Extensions on a Terraform host](./feature-platform.md#extensions-on-a-terraform-host)
and [One state per extension](./feature-platform.md#one-state-per-extension).

## Extensions

- **`idp-cli deploy --wait` and `idp-cli upgrade reapply-extensions` switch
  CloudFormation-installed extensions from `HostValueSource=exports` to `ssm`** once the
  main stack publishes its contract in Parameter Store (`deploy --wait` on an update of
  an existing stack, and `reapply-extensions` when it is not given `--extension`), so a later release that changes
  a host value does not refuse the host update. With equal values this replaces nothing.
  Pass `--keep-exports` to `reapply-extensions` to leave extensions as they are. See
  [When a host update changes a host value](./feature-platform-developer-guide.md#when-a-host-update-changes-a-host-value).
- **Extension backend APIs write an access log** to `/<stack name>/apigateway/FeatureApi`.
  Whoever installs an extension with a backend API needs the CloudWatch Logs delivery
  actions API Gateway requires for that logging; the example CloudFormation service role
  already holds `logs:*`.
- **On a Terraform host, one state per extension.** On a host that used the extension
  Terraform runner, the extension page's configuration and `idp-feature-cli deploy
  --terraform --terraform-state runner` keep an extension's state where the runner kept
  it, so they manage what the runner installed. See
  [One state per extension](./feature-platform.md#one-state-per-extension).
- **`idp-feature-cli publish --public`** and `seller-service publish-endpoint` grant read
  through a bucket policy instead of object ACLs, and need `s3:GetBucketPublicAccessBlock`,
  `s3:GetBucketPolicy` and `s3:PutBucketPolicy` instead of `s3:PutObjectAcl`. A bucket whose
  Block Public Access blocks public policies is refused.
- **The Test Set Generator holds Authors to the profile rule the configuration editor
  applies**: a class is written only into a profile the Author may write, and read only
  from one in their scope. Update the extension (it now reads the host's users table and
  tenant parameters). A job queued before the update is held only to the earlier rule.
  See [Who can write which profile](./extensions/idp-data-generator.md#who-can-write-which-profile).
- **A marketplace simulator with an IAM-authorized control endpoint** is supported
  through two optional stack parameters, `FeaturePlatformSimulatorControlEndpoint` and
  `FeaturePlatformSimulatorControlFunctionArn`. Empty, the default, keeps the earlier
  unsigned calls. See
  [A simulator with an IAM-authorized control endpoint](./feature-platform.md#a-simulator-with-an-iam-authorized-control-endpoint).

## PII Anonymizer

**Who:** profiles that use the PII Anonymizer extension in **Tokenize and restore** mode
with the **LLM** detection method, saved by the Config Pairing wizard before extension
version 0.3.7.

**What changes:** the wizard now asks for the detection model. A profile it wrote
earlier has none, so every document under it failed. The extension's version in this
release is 0.3.14; from 0.3.10 the tokenizer also treats the W-2 values Amazon
Comprehend misreports differently, and a failed tokenizer deletes the untokenized page
artifacts of its run.

**What to do:** update the extension, and add `llm_model_id` to the tokenizer's
post-OCR hook arguments in each such profile. See
[Setting up a profile](./extensions/pii-anonymizer.md#setting-up-a-profile).

## Host contract revisions 2 to 7

**Who:** owners of extensions of their own, and owners of Terraform hosts or tooling that
reads `/idp/<StackName>/*`.

**What changes:** a v0.7.0 host publishes contract version 1 with no
`ContractRevision`, which a reader treats as revision 1. A v0.7.1 host publishes
`/idp/<StackName>/ContractRevision` with the value `7`. A revision only adds names, so
`ContractVersion` stays `1` and an extension written for v0.7.0 keeps working. The
names each revision adds:

| Revision | Adds | Who reads it |
|---|---|---|
| 2 | `ContractRevision`, the host value `EvaluationBaselineBucketName` (and its export), and the client values `StateMachineArn`, `LookupFunctionName`, `DocumentQueueUrl` and `HITLTableName` | Extensions that read evaluation baselines; `idp-cli` and the SDK |
| 3 | The client values the configuration, Test Studio, chat, attributes and tenancy commands read | `idp-cli` and the SDK |
| 4 | The host value `LoggingBucketName` (and its export), the host's access-log bucket | `idp-feature-cli deploy --terraform` and the host's extension Terraform runner, which send an extension's custom-resource bridge bucket's access logs there |
| 5 | `FeaturePlatformSimulatorControlEndpoint`, published only when the stack parameter of that name is set; no export | `idp-feature-cli` |
| 6 | The host values `ReportingBucketKmsKeyArn` (absent on a host given an existing reporting bucket without a key) and `TrackingIndexBackfillStateMachineArn`, each with its export | Extensions that read the reporting bucket's objects or write Athena results there, and extensions that list Test Studio runs with `studio_run_submissions()` |
| 7 | The client value `DataRetentionInDays` | The SDK's chat and `idp-cli chat` |

**What to do:**

- **An extension that reads a name added in revision *N*** checks that
  `ContractRevision` is *N* or later and treats an older revision or a missing name as
  "this host does not publish it". An extension whose template reads one of the new
  host values needs a v0.7.1 host; on a v0.7.0 host its stack fails to create.
- **`ReportingBucketKmsKeyArn`:** an extension that reads the reporting bucket grants
  itself `kms:Decrypt` and `kms:GenerateDataKey` on that key, scoped to Amazon S3. See
  [Reading reporting data](./feature-platform-developer-guide.md#reading-reporting-data).
- **`TrackingIndexBackfillStateMachineArn`:** an extension that lists Test Studio runs
  sets `TRACKING_INDEX_BACKFILL_STATE_MACHINE_ARN` from it and grants
  `states:ListExecutions` on it. See
  [Listing Test Studio runs](./feature-platform-developer-guide.md#listing-test-studio-runs).
- **`LoggingBucketName`:** an extension installed with Terraform on a v0.7.0 host still
  installs, with no access log on its bridge bucket, and the command says so. The read
  of `/idp/<host>/ContractRevision` and `/idp/<host>/LoggingBucketName` is covered by the
  documented `ssm:GetParameter` grant on `/idp/<host>/*`. A Terraform configuration run by
  hand sets `cfn_bridge_access_log_bucket` itself. See
  [The bridge bucket's access log](./feature-platform-developer-guide.md#the-bridge-buckets-access-log).
- **`DataRetentionInDays`:** nothing; the SDK's chat falls back to the stack on an older
  host.
- **A Terraform host** publishes the same parameters as a CloudFormation host, so a
  Terraform deployment of v0.7.1 publishes revision 7 after its first apply.

The full contract is in
[Contract revisions and the client values](./feature-platform-developer-guide.md#contract-revisions-and-the-client-values).

## Changes you may notice with nothing to do

- **The web UI is also in Korean.** A browser whose first language is Korean opens in
  Korean, and the language menu changes it. Text not yet in the UI's message catalog
  stays English in every language. See [Interface language](./web-ui.md#interface-language).
- **The chat agents, Document Analytics and the Troubleshoot dialog answer in the web
  UI's language** when it is French (Canada) or Korean. API callers that send no
  language get the same answers as before.
- **Each document's final status is announced** as an "IDP Document Status Change"
  event on the default EventBridge bus. See
  [Document Status Events](./document-status-events.md).
- **Two optional stack parameters, `CognitoEmailSesIdentityArn` and
  `CognitoEmailFromAddress`,** send Cognito's emails through Amazon SES. Empty, the
  default, keeps Cognito's email.
- **The upgrade neutraliser's role is denied every API resolver**, with no exception.

## See also

- The [0.7.1 section of the CHANGELOG](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/main/CHANGELOG.md),
  for everything else in the release.
- [v0.6.18 → v0.7.0 Migration](./migration-v0618-to-v070.md), if you are updating from
  an earlier release.
