---
title: "v0.6.17 → v0.6.18 Migration"
description: "The narrowed upload, discovery, revision label, Test Studio, PII Anonymizer and Jobs API behaviour, and what to do about each"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# v0.6.17 → v0.6.18 Migration

Most stacks can be updated to v0.6.18 with nothing to do beforehand or afterwards. A
user who works only in the web UI, as an Admin or without a configuration-profile
scope, is not affected by anything on this page, because the web UI is updated with
the stack. The items below narrow documented behaviour for scripts and API callers,
for Authors, for users with a profile scope, and for the PII Anonymizer extension.
Each one says when it applies and what to do.

## Before you upgrade

Check each of these that applies to you:

| If you … | Read |
|---|---|
| write section results or other objects with `uploadDocument` from a script | [Document uploads write page text only](#document-uploads-write-page-text-only) |
| start multi-document discovery zip jobs from a script | [Multi-document discovery jobs need the upload's key](#multi-document-discovery-jobs-need-the-uploads-key) |
| have Authors who remove or change configuration revision labels | [Revision labels](#revision-labels) |
| have users with a profile scope who run draft-label or re-extract runs in Test Studio | [Draft-label and re-extract runs check profile scope](#draft-label-and-re-extract-runs-check-profile-scope) |
| replace test set documents by adding a zip that contains them again | [Adding a zip keeps a test set's documents](#adding-a-zip-keeps-a-test-sets-documents) |
| run the PII Anonymizer in Redact copy and stop mode | [PII Anonymizer stop mode](#pii-anonymizer-stop-mode) |
| read the cause of a Jobs API server error from its response | [Jobs API server errors](#jobs-api-server-errors) |
| deploy with Terraform | [Terraform](#terraform) |
| update a stack that is on v0.6.14 or earlier | [Updating from v0.6.13 or earlier](#updating-from-v0613-or-earlier) |

## Updating from v0.6.13 or earlier

The stack's `TrackingTable` gained the `TypeDateIndexV2` global secondary index in
v0.6.14 and the `AttributeLookupIndex` index in v0.6.17. DynamoDB creates or deletes at
most one global secondary index of a table in one update, so an update from v0.6.13 or
earlier straight to v0.6.18 asks for two and fails at `TrackingTable` with
`Cannot perform more than one GSI creation or deletion in a single update`. The
v0.6.18 template does not check for this before the update starts, so the failure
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

3. Update the stack to v0.6.18. This adds `AttributeLookupIndex` only.

The same two steps apply to v0.7.0, whose template refuses the direct update before
the table changes ([From v0.6.13 or earlier: two updates](./migration-v0618-to-v070.md#from-v0613-or-earlier-two-updates)).

An update from v0.6.14 or earlier to v0.6.18 also modifies the pattern stack's
image repository, because v0.6.15 changed its lifecycle rule. If the pattern functions
fail after this or any other v0.6 update with `Lambda does not have permission to
access the provided code artifact`, or the rollback fails that way, see
[Pattern functions cannot pull their image after a v0.6.x update](./troubleshooting.md#pattern-functions-cannot-pull-their-image-after-a-v06x-update).

## Document uploads write page text only

Below an existing document in the Output bucket, `uploadDocument` now writes a page's
text and nothing else, and refuses that for a document in a review queue. It no longer
writes the Evaluation Baseline objects of a document a Test Studio run submitted, for
any role. A document attributes sidecar is signed into the upload it accompanies, and
intake uses it only if it still matches.

**What to do:** an API caller that wrote section results
(`<document>/sections/<id>/result.json`) through `uploadDocument` must call
`saveDocumentSectionEdits` instead, as the web UI already does; such an upload is now
refused. See [Role-based access control](./rbac.md) and
[Document attributes](./document-attributes.md).

## Multi-document discovery jobs need the upload's key

A zip uploaded for multi-document discovery is stored under a key of its own, so two
uploads with the same file name no longer share one, and a zip job starts only on a
key the upload returned to the same user. A user with `allowedConfigVersions` now sees
and deletes only the discovery jobs for profiles in that scope; Admins and unscoped
Authors see and delete every job as before.

**What to do:** a script that starts a zip job with `zipFileName` alone must also pass
the `objectKey` that `uploadMultiDocDiscoveryZip` returned, as `s3Prefix`. The web UI
does this already. See
[Scope enforcement points](./rbac.md#scope-enforcement-points).

## Revision labels

Labelling a revision of `default`, of a stack-managed profile or of a profile that
does not exist is now Admin-only, as saving and restoring those profiles already were.
On other profiles an Author can still label an unlabelled revision, re-send its label
and change its notes, but removing or changing an existing label is Admin-only,
because a label keeps a revision from retention pruning.

**What to do:** an Author who removes or changes labels, from a script or the web UI,
asks an Admin to do it. See
[Profiles only an Admin writes](./rbac.md#profiles-only-an-admin-writes).

## Draft-label and re-extract runs check profile scope

A draft-label or re-extract run that names no profile uses the active one, and that
profile is now held to the caller's `allowedConfigVersions`, as `startTestRun`
already is, unless it is the test set's own profile.

**What to do:** a user whose profile scope excludes the active profile names an
in-scope profile for these runs. Admins and users without a profile scope see no
change. See [Role-based access control](./rbac.md).

## Adding a zip keeps a test set's documents

Adding a zip to a test set now skips any document the set already holds, together
with its baseline from the archive, instead of writing over it. Labels in a zip
upload are recorded as uploaded: any `labelSource` or `_editHistory` they carry is
removed.

**What to do:** to replace a document in a test set, remove it from the set and add it
again. See
[Adding documents to existing test sets](./test-studio.md#adding-documents-to-existing-test-sets).

## PII Anonymizer stop mode

In **Redact copy and stop** mode, a document in a format the hook cannot redact now
fails with a message naming its extension and the supported types, and its original
is kept. Before, it was processed unredacted. In **Redact copy and continue** mode
such a document is still processed, and the hook logs that no redacted copy was made.
A document whose name ends with the `(REDACTED)` marker is now redacted like any
other; the hook recognises its own redacted copies by metadata it writes on them. The
extension's version is 0.2.16.

**What to do:** in stop mode, convert documents to a supported format before you
upload them (a legacy `.doc` to `.docx`, for example). The stop-mode failure relies on
the hook's **On error** setting being `fail`, which the Config Pairing wizard and the
shipped preset both set. See [Formats](./extensions/pii-anonymizer.md#formats).

## Jobs API server errors

A `500` from the Jobs API now carries a generic message with a request id,
`Internal server error (request id: <id>)`, instead of the underlying service error.
The full error is written to the API handler function's CloudWatch log. The HTTP
status codes are unchanged.

**What to do:** a client or runbook that read the cause of a `500` from its `message`
searches the function's log group for the request id instead. See
[Error responses](./govcloud-batch-api.md#error-responses).

## Terraform

A Terraform deployment of 0.6.16 or 0.6.17 now upgrades without the `Error: Cycle`
that `terraform plan` could report when a role lost an inline policy in the same plan.
Each role's IAM-propagation wait becomes a new resource, and custom resources keep
their physical ids, so the upgrade replaces none of them.

**What to do:** nothing. Expect the plan to recreate each role's IAM-propagation wait
once (10 seconds in 0.6.18, 20 seconds from 0.7.1).
See
[What keeps an upgrade from replacing a resource](./terraform.md#what-keeps-an-upgrade-from-replacing-a-resource).

## See also

- The [0.6.18 section of the CHANGELOG](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/main/CHANGELOG.md),
  for everything else in the release.
- [v0.6.16 → v0.6.17 Migration](./migration-v0616-to-v0617.md), if you are updating
  from an earlier release.
