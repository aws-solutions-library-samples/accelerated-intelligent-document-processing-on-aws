---
title: "v0.6.16 → v0.6.17 Migration"
description: "The renamed review operations, fields and actions, and the conditional action items of the release"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# v0.6.16 → v0.6.17 Migration

Most stacks can be updated to v0.6.17 with nothing to do beforehand or afterwards.
One change can break an integration: the review operations, fields and actions are
renamed, and the old names have no aliases. It affects scripts and programs that call
the review API, the SDK or the CLI by name; a reviewer or Admin who only uses the web
UI is not affected, because the web UI is updated with the stack. Every other item on
this page applies only when its condition is true, and each one says what that
condition is.

The new [Workflows](./workflows-design.md) feature is a preview and is off by default
(`EnableWorkflows=false`). An update with the parameter left at its default adds no
workflows resources and changes nothing on this page.

## Before you upgrade

Check each of these that applies to you:

| If you … | Read |
|---|---|
| call review operations from a script, the SDK or the CLI | [Review names are renamed](#review-names-are-renamed) |
| reprocess documents after moving a prefix mapping or activating a profile | [Reprocessing keeps the recorded profile](#reprocessing-keeps-the-recorded-profile) |
| compare Test Studio runs against a baseline | [stickler-eval 1.1.0 changes some scores](#stickler-eval-110-changes-some-scores) |
| deploy in GovCloud with the lending preset | [The GovCloud lending preset uses Claude 5.5](#the-govcloud-lending-preset-uses-claude-55) |
| run class discovery from the CLI or SDK, or create profiles as a non-Admin | [Profile writes and class discovery](#profile-writes-and-class-discovery) |
| upload configurations with per-class extraction prompts | [Per-class extraction prompts need a document placeholder](#per-class-extraction-prompts-need-a-document-placeholder) |
| run the data generator or the PII Anonymizer, especially in an EU Region | [Data generator and PII Anonymizer](#data-generator-and-pii-anonymizer) |
| copied the reporting SQL for excluding pipeline Lambda compute | [Reporting SQL](#reporting-sql) |
| send document attribute values with leading, trailing or repeated whitespace | [Attribute values keep their whitespace](#attribute-values-keep-their-whitespace) |
| deploy with Terraform | [Terraform](#terraform) |
| deploy with `idp-cli deploy --headless` or `--govcloud` from pre-built artifacts | [Pre-built headless and GovCloud deploys](#pre-built-headless-and-govcloud-deploys) |
| have non-Admin users who run Skip All Reviews | [Bulk review jobs running at the upgrade](#bulk-review-jobs-running-at-the-upgrade) |
| update a stack that is on v0.6.14 or earlier | [Updating from v0.6.13 or earlier](#updating-from-v0613-or-earlier) |

## Updating from v0.6.13 or earlier

The stack's `TrackingTable` gained the `TypeDateIndexV2` global secondary index in
v0.6.14 and the `AttributeLookupIndex` index in v0.6.17. DynamoDB creates or deletes at
most one global secondary index of a table in one update, so an update from v0.6.13 or
earlier straight to v0.6.17 asks for two and fails at `TrackingTable` with
`Cannot perform more than one GSI creation or deletion in a single update`. The
v0.6.17 template does not check for this before the update starts, so the failure
comes partway through the update and the stack rolls back. If the rollback fails as
well, the stack is left in `UPDATE_ROLLBACK_FAILED`; see
[Update from v0.6.13 or earlier fails on the tracking table's indexes](./troubleshooting.md#update-from-v0613-or-earlier-fails-on-the-tracking-tables-indexes).

Update in two steps instead:

1. Update the stack to v0.6.16 with its published template,
   `https://s3.<region>.amazonaws.com/aws-ml-blog-<region>/artifacts/genai-idp/idp-main_0.6.16.yaml`
   (in `ca-central-1`, the bucket is `aws-bigdata-blog-replica-ca-central-1`).
   It adds `TypeDateIndexV2` only. Read the migration pages of the releases this step
   crosses.
2. Wait until the table and every index are `ACTIVE`. CloudFormation reports the update
   complete before DynamoDB has finished building the new index from the table's
   existing items, and DynamoDB does not create a second index on a table while one is
   still being created:

   ```bash
   aws cloudformation describe-stack-resource --stack-name <StackName> \
     --logical-resource-id TrackingTable \
     --query StackResourceDetail.PhysicalResourceId --output text
   aws dynamodb describe-table --table-name <TrackingTableName> \
     --query 'Table.GlobalSecondaryIndexes[].[IndexName,IndexStatus]' --output table
   ```

3. Update the stack to v0.6.17. This adds `AttributeLookupIndex` only.

The same two steps apply to v0.7.0, whose template refuses the direct update before
the table changes ([From v0.6.13 or earlier: two updates](./migration-v0618-to-v070.md#from-v0613-or-earlier-two-updates)).

An update from v0.6.14 or earlier to v0.6.17 also modifies the pattern stack's
image repository, because v0.6.15 changed its lifecycle rule. If the pattern functions
fail after this or any other v0.6 update with `Lambda does not have permission to
access the provided code artifact`, or the rollback fails that way, see
[Pattern functions cannot pull their image after a v0.6.x update](./troubleshooting.md#pattern-functions-cannot-pull-their-image-after-a-v06x-update).

## Review names are renamed

Review operations, fields and actions are renamed so that each name says how a review
ended. The old names are not accepted.

| Where | Old name | New name |
|---|---|---|
| Web UI, reviewer action | **Skip** | **Release** |
| Web UI, Admin action | **Remove from queue** | **Skip review** |
| API operation | `removeReviewItem` | `skipReviewItem` |
| API operation | `skipTestSetDocument` | `releaseTestSetDocument` |
| API field | `skipReasons` | `releaseReasons` |
| API field on review operations | `note` | `reviewNote` |
| `ReviewItem` fields | `escalationNote`, `rejectReason`, `disposition`, `disposedBy`, `disposedAt` | `reviewResult`, `reviewReason`, `reviewReasonLabel`, `reviewTarget` |
| SDK | `skip_reasons` | `release_reasons` |
| SDK, `ReviewInfo` | `disposed_at`, `reject_reason` | `reviewed_at`, `review_reason` |
| CLI | `--skip-reason` | `--release-reason` |

The five old `ReviewItem` fields are replaced by four new ones, not renamed one for
one. Read [How a review ends](./review-queues.md#how-a-review-ends) for what each new
field holds.

**What to do:**

1. Update the stack before you use an updated SDK, CLI or script against it. An
   updated client sends the new names, which a v0.6.16 stack does not know.
2. Change every script, notebook and integration that uses an old name in the table
   above.

## Reprocessing keeps the recorded profile

A reprocess request that names no profile now keeps each document on the profile it
was last processed under, whichever caller sends it. Before, the SDK, `idp-cli
reprocess` and the MCP `reprocess` tool resolved the profile again, so a prefix
mapping or the active profile could move a document onto a different profile. A
reprocess from the beginning whose recorded profile has since been deleted is refused
with `PROFILE_NOT_FOUND`.

**What to do:** if you move a mapping or activate a profile and want earlier documents
re-run under the new profile, name that profile when you reprocess. The MCP
`reprocess` tool takes no profile, so use the web UI, the CLI or the SDK for this. See
[Reprocessing](./configuration-profiles.md#reprocessing).

## stickler-eval 1.1.0 changes some scores

The evaluation library moves from `stickler-eval` 1.0.2 to 1.1.0. Four things score
differently:

- a `SEMANTIC` field gets an embedding similarity score in a deployed stack, rather
  than exact string equality;
- a `threshold` in `x-aws-idp-evaluation-method-config` now sets the field's match
  threshold;
- `x-aws-idp-evaluation-clip-under-threshold` now applies to a list of objects;
- ECARB@30 no longer depends on input order when confidences tie at the 30% cutoff.

Other scores and verdicts are unchanged.

**What to do:** re-baseline Test Studio comparisons for configurations that use any of
the first three. A comparison across the upgrade for such a configuration measures
the library change as well as your own.

## The GovCloud lending preset uses Claude 5.5

The `lending-package-sample-govcloud` preset now uses Claude Sonnet 5.5 for
classification and Claude Haiku 5.5 for extraction and the other model-backed stages.

**What to do:** enable both GovCloud inference profiles before you process documents
with this preset. See the
[GovCloud Deployment Guide](./govcloud-deployment.md#prerequisites).

## Profile writes and class discovery

Creating a configuration profile, and writing `default` or a stack-managed profile, is
now Admin-only on every route. The Discovery panels offer a non-Admin only the
profiles that user can change. See
[Profiles only an Admin writes](./rbac.md#profiles-only-an-admin-writes).

**What to do:** a CLI or SDK caller of class discovery needs `dynamodb:DeleteItem` on
the configuration table, as rules discovery already did. Add it to the role or user
that runs discovery. See [Discovery](./discovery.md).

## Per-class extraction prompts need a document placeholder

Configuration validation now requires a class's `x-aws-idp-extraction-task-prompt` to
contain `{DOCUMENT_TEXT}` or `{DOCUMENT_IMAGE}`, as `extraction.task_prompt` already
must. A configuration already stored in the stack still loads and processes
documents.

**What to do:** a configuration file with such a class prompt that uploaded before is
refused by `config-upload` until you add the placeholder. See
[Per-class extraction prompt overrides](./extraction-and-confidence.md#per-class-extraction-prompt-overrides).

## Data generator and PII Anonymizer

In an EU stack, the data generator and the PII Anonymizer no longer call a US
inference profile. The data generator's `GeneratorModelId` now defaults to empty, so
every stage uses a profile callable from the stack's Region.

**What to do:**

- **Data generator:** `idp-feature-cli deploy` does not keep earlier parameter values.
  If you set `GeneratorModelId`, pass it again when you update the extension. See
  [IDP Data Generator](./extensions/idp-data-generator.md).
- **PII Anonymizer in an EU stack:** a configuration pair created before this release
  names a `us.` model. Edit its `model_id` hook argument, or create the pair again.
- **PII Anonymizer, any Region:** the Config Pairing wizard now builds the pair from
  the chosen base profile's settings and switches preprocessing off on the companion
  profile. To correct a pair made with an earlier version, run the wizard again on the
  same base profile; it rewrites both profiles. The extension's version is 0.2.15. See
  [the Config Pairing wizard](./extensions/pii-anonymizer.md#enabling-it--the-config-pairing-wizard).

## Reporting SQL

The reporting documentation's predicate for excluding pipeline Lambda compute from an
all-in cost total was wrong, and is corrected.

**What to do:** a dashboard, saved query or notebook that copied
`NOT LIKE '%/lambda/%'` counts that compute twice. Replace it with
`NOT LIKE 'lambda/%'`. See [Reporting SQL layer](./reporting-sql-layer.md).

## Attribute values keep their whitespace

A document attribute value with leading, trailing or repeated whitespace now arrives
as it was sent. The SDK, the CLI and the upload API put such a value in the
attributes sidecar, because inline `idp-attr-*` S3 metadata trims and collapses
whitespace.

**What to do:** nothing, for most stacks. If a producer sends such values, documents
ingested before the upgrade are indexed under the trimmed value and later ones under
the value as sent, and attribute lookup matches exactly. `idp-cli attributes
backfill-index` does not reconcile the two, so re-upload the older documents if both
must be found by one lookup. See
[S3 upload: inline metadata](./document-attributes.md#s3-upload-inline-metadata).

## Terraform

Inline policies on a role are now named by policy name, so an added policy no longer
renames the others. Upgrading a Terraform deployment from 0.6.15 to 0.6.16 could
leave the state machine's role without permission to invoke the pipeline-hooks
dispatcher until a second `terraform apply`.

**What to do:** apply this release's module. A deployment still on 0.6.15 may need a
second apply; `idp-cli deploy --terraform` warns and asks for another deploy when a
plan after its apply would still create a policy. See
[What keeps an upgrade from replacing a resource](./terraform.md#what-keeps-an-upgrade-from-replacing-a-resource).

## Pre-built headless and GovCloud deploys

`idp-cli deploy --headless` and `--govcloud` without `--from-code` now create the
artifacts bucket when it does not exist, instead of stopping with `NoSuchBucket`.

**What to do:** the deploying identity needs `s3:ListBucket` on that bucket, and the
first deploy on an account also needs permission to create it and set its versioning
and policy. See the [prerequisites](./headless-deployment.md#prerequisites).

## Bulk review jobs running at the upgrade

Review queue and bulk review operations now find a user's configuration scope
whatever the letter case of their email address.

**What to do:** a bulk Skip All Reviews job requested by a non-Admin that was queued or
running when the stack was updated stops with `resubmit_required`. Submit it again
after the update.

## See also

- The [0.6.17 section of the CHANGELOG](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/main/CHANGELOG.md),
  for everything else in the release.
- [v0.6.15 → v0.6.16 Migration](./migration-v0615-to-v0616.md), if you are updating
  from an earlier release.
