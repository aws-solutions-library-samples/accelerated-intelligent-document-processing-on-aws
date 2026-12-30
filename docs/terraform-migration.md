---
title: "Migrating from genai-idp-terraform"
description: "Move a deployment of the separate `awslabs/genai-idp-terraform` repository onto the built-in module in place, keeping its data and users"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Migrating from genai-idp-terraform

This page is for teams that deploy the accelerator with the separate
[`awslabs/genai-idp-terraform`](https://github.com/awslabs/genai-idp-terraform)
repository and want to move to the Terraform module this repository publishes with
every release (see [Terraform Deployment](./terraform.md)).

The main path is an **in-place migration**: a new deployment of this repository's
module takes over the old deployment's buckets, tables, KMS key and Cognito user pool
with Terraform `import` blocks, so documents, results, configuration, users and their
passwords stay where they are. Everything else (functions, queues, the state machine,
the web UI, the knowledge base) is created afresh by the new deployment and destroyed
with the old one. The `idp-cli terraform migrate-from-genai-idp-terraform` command
does the mapping and each step, one phase at a time, and every phase that changes
something is a dry run until you pass `--apply`.

A [side-by-side cutover](#fallback-side-by-side-cutover), which keeps nothing and
copies data across, is described at the end as the fallback.

## How much of this has been tested

The command has been run end to end against a live deployment of upstream tag
`v0.6.9-tf.0` (its `examples/unified-processor` configuration) by the repeatable
live test `make stacktest-terraform-migration`
(`scripts/sdlc/terraform_migration_test.py`), which is part of release validation.
That test deploys upstream, seeds it with two processed documents, two users with
passwords, a configuration edit, an evaluation baseline and a test set, runs every
phase below with `--apply`, checks that nothing kept was lost, and destroys both
deployments. It is still only that one upstream configuration, so rehearse the
migration in a non-production account first. The weekly scheduled run of the same test
takes a different upstream release each week, from the releases the test pins
(`UPSTREAM_RELEASES` in the script). The oldest it can pin is `v0.6.4-tf.0`, because
the example of an earlier release lacks the evaluation and test-set variables the
test's seed phase sets. The measurements below are from a `v0.6.9-tf.0` run, and this
page records none from another release, so treat the plan counts and timings as a
guide rather than as what your release will show.

What the passing run measured:

- The adoption plan was `22 to import, 1646 to add, 21 to change, 0 to destroy`,
  with one refused change, the agent-jobs time-to-live rename the
  [hazards](#hazards) describe, accepted.
- Every object in the kept buckets and every item in the kept tables was still there
  and unchanged, apart from the changes the migration is meant to make: the two
  configuration counters `fix-config` removes, the profile `restore-config` put back,
  the schema, pricing and model-limit rows every deploy rewrites, and the attributes
  the new deployment's index backfill adds to tracking rows that lacked them.
- Both users signed in to the new deployment's app client with their old passwords,
  and each kept its per-user scope; the configuration edit was present; a new upload
  was processed once, by the new deployment.
- The old deployment's destroy plan touched no kept resource, and after the old
  deployment was destroyed every adopted bucket and table still stood and both users
  still signed in.

How long each step took in that run, end to end about 2 hours 45 minutes. Two of the
waits are DynamoDB's, not the command's, and a migration of a deployment whose tables
are older than an hour has only the second of them:

| Step | Minutes |
|---|---|
| Plan, retention check, freeze, configuration fix | under 1 |
| Turn the old agent-jobs time-to-live off ([step 1a](#1a-turn-off-the-old-agent-jobs-time-to-live)) | 15 in that run, counted from the first attempt, waiting for DynamoDB to accept it: a table whose time-to-live was turned on shortly before refuses the change. Only the test's freshly created deployment meets this; counted from when the time-to-live was turned on, the refusal lasted 31 minutes in the run [step 1a](#1a-turn-off-the-old-agent-jobs-time-to-live) describes |
| Adopt the user pool | under 1 |
| Wait before `apply` | 61, a fixed wait the test makes because DynamoDB refuses the module's time-to-live setting for a while after the disable |
| `apply` (plan, check, apply) | 30 |
| Restore the configuration, verify | 3 |
| Detach, destroy plan, `check-destroy` | 1 |
| Destroy the old deployment | 5 |

The [resource table](#what-happens-to-each-resource) marks each kind of resource as
**measured** (adopted or recreated in a live run) or **inferred** (handled the same
way for the same reason, but not exercised). Other upstream example configurations
(`bda-processor`, `bedrock-llm-processor` and the rest) use the same resource names
for most resources, but have not been tried.

## Before you start

You need:

- Terraform 1.7 or later (or OpenTofu 1.10 or later), and `idp-cli` from this
  repository (see
  [IDP CLI](./idp-cli.md#installation)).
- Credentials that can read and change both deployments' resources in the account,
  and access to the old deployment's Terraform directory and state. If Terraform
  should assume a role (`--terraform-assume-role-arn` on `plan`), the command's own
  AWS calls in every phase assume the same role, read back from the providers in the
  new deployment's `main.tf`, so they act in the account Terraform deploys to.
- A release of the module that adopts an existing user pool without replacing it.
  Cognito fixes a pool's username case-sensitivity when the pool is created, and an
  older module plans to replace a pool whose setting differs from its own, which
  would delete every user. The change that prevents this is in [pull request
  #1848](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/pull/1848),
  which is in release 0.6.15 and later. With an older module the `apply` phase finds
  the replacement and refuses.
- A name for the new deployment that no CloudFormation stack uses (at most 25
  characters), and the old deployment's admin username.
- A maintenance window. From the freeze step on, the old deployment stops taking new
  documents, and nothing processes uploads until the new deployment is applied.

Save the old deployment's state to a file, in its directory:

```bash
cd old-idp
terraform state pull > ../old-idp.tfstate
cd ..
```

Take backups you can restore without either Terraform state: an on-demand DynamoDB
backup of each table in the [resource table](#what-happens-to-each-resource) that
is adopted, and a copy of anything in the adopted buckets you cannot afford to lose.
The old deployment's table and bucket names do not share one prefix (some start with
the deployment's name, others with `idp-`, `agent-analytics-` or `discovery-`), so
read them from the saved state rather than filtering by name. These commands list
every table and every bucket the old state manages, including the ones the new
deployment recreates rather than adopts, such as the test-sets and discovery tables,
whose content does not carry over:

```bash
jq -r '.resources[] | select(.mode == "managed" and .type == "aws_dynamodb_table")
  | .instances[].attributes.name' old-idp.tfstate > old-tables.txt
jq -r '.resources[] | select(.mode == "managed" and .type == "aws_s3_bucket")
  | .instances[].attributes.bucket' old-idp.tfstate > old-buckets.txt
```

Then back up each table, for example:

```bash
while IFS= read -r table; do
  aws dynamodb create-backup --region us-west-2 --table-name "$table" \
    --backup-name "pre-migration-$(date +%Y%m%d)"
done < old-tables.txt
```

Export the old deployment's CloudWatch logs if you need them, because they are
destroyed with it.

In the examples below the new deployment is called `my-idp`, the region is
`us-west-2`, the old deployment's directory is `./old-idp`, and the new one's root
configuration is written to `./idp-terraform/my-idp` (the default, as for
`idp-cli deploy --terraform`).

## The migration

### 1. Plan

```bash
idp-cli terraform migrate-from-genai-idp-terraform plan \
    --stack-name my-idp --region us-west-2 \
    --old-state old-idp.tfstate --admin-email admin@example.com
```

`plan` reads the old state and maps every resource in it to a verdict: adopted,
recreated, or kept but managed by neither deployment. It writes the new deployment's
`main.tf` and `terraform.tfvars` (as `idp-cli deploy --terraform` does), runs
`terraform init`, and then writes:

- `adopt.tf`, one `import` block per adopted resource;
- `genai-idp-terraform-migration/migration-plan.json`, which the later phases read;
- `genai-idp-terraform-migration/detach-addresses.txt`, the old-state addresses to
  remove from the old state at the end, and prints the exact `terraform state`
  commands for it (the state backup they write goes into
  `genai-idp-terraform-migration/`, readable by you only).

It changes nothing in AWS. It reads the old user pool, to find out whether a user
named exactly `--admin-email` exists there: if one does, it is adopted as the new
deployment's admin user, and otherwise the module creates one. Usernames in the
adopted pool are case-sensitive, so pass the admin's username with the exact case it
was created with.

It adds two stack parameters the old deployment needs: `ReportingBucketName`, naming
the old reporting bucket so the new deployment uses it instead of creating its own,
and `ExternalIdPEmailMutable=true` when the old pool's email attribute is mutable,
because a pool's attribute mutability cannot change after it is created. Pass any
other parameters you want with `--parameters`, as for `idp-cli deploy`; the phase
refuses a value that contradicts one it derived.

`plan` **refuses**, and writes no adoption files, when the old state holds a resource
that holds data and has no verdict, a resource the command does not handle yet (a
fine-tuning data bucket, or a Cognito hosted-UI domain, which would block the
module's own domain on the adopted pool), or a resource of a type it does not know to
be safe to destroy with the old deployment. The types it knows are every type the
upstream repository declares at tag `v0.6.9-tf.0`, except a VPC and its parts (the
new deployment may have been pointed at them) and `aws_cloudformation_stack` (its
custom resources run on delete). It also refuses a setting resource whose state does
not record which bucket, table, key or pool it belongs to. It names each one. Nothing
is skipped silently. An old deployment that uses upstream's private network, MCP or
test datasets meets the last two refusals; [Old deployments with a private network,
MCP or test datasets](#old-deployments-with-a-private-network-mcp-or-test-datasets)
gives the steps to run before `plan` so that it can go ahead.

Some resources are kept rather than destroyed, so that destroying the old deployment
does not take something the new one uses: the KMS key's alias, settings of the
adopted user pool (UI customisation, resource servers, risk configuration), BDA
blueprints, and any `aws_lambda_invocation` whose `lifecycle_scope` is not
`CREATE_ONLY`, because destroying one of those invokes its function with a delete
action (upstream's BDA OCR project manager does exactly that). The Region's API
Gateway account settings (`aws_api_gateway_account`), when the old state holds them,
are kept too, together with the CloudWatch role they name and that role's policies:
the setting is shared by every REST API in the Region. Whether destroying it clears
the logging role for all of them depends on the `hashicorp/aws` version that runs the
destroy: 6.0.0 and later always clear it, 5.75.1 to 5.100 clear it only when the
resource sets `reset_on_delete = true`, and 5.75.0 and earlier only remove it from the
state. Upstream constrains the provider with `>= 5.0.0` and ships no lock file, so a
directory first initialised after 6.0.0 was released (June 2025), or upgraded with
`terraform init -upgrade` since, has a 6.x provider; `.terraform.lock.hcl` in the old
directory names the version it uses. Destroying the role leaves the setting as it was
under every version, but the setting then names a role that no longer exists, which
stops logging just the same. Each is detached from the old state and left in the
account, managed by neither deployment, which is harmless where the destroy would
have left the setting alone.

Read the printed table before going on. Each adopted resource shows its old and new
address and whether the live run measured it.

To back out: delete `adopt.tf` and the `genai-idp-terraform-migration` directory.

### 1a. Turn off the old agent-jobs time-to-live

Do this at least an hour before step 6, ideally before the maintenance window. The
old agent jobs table expires rows on `expiresAfter` and the module sets
`ExpiresAfter`, and DynamoDB cannot move a table's time-to-live to another attribute
while it is on (see [Hazards](#hazards)). Nothing else depends on the old setting:
with it off, the old deployment's agent jobs simply stop expiring.

The table's name does not start with the deployment's name
(`agent-analytics-<id>-agent-jobs-<id>`), so read it from the saved state, then check
its time-to-live and turn it off:

```bash
table=$(jq -r '.resources[] | select(.mode == "managed"
    and .type == "aws_dynamodb_table" and .name == "agent_jobs")
  | .instances[].attributes.name' old-idp.tfstate)
aws dynamodb describe-time-to-live --region us-west-2 --table-name "$table"
aws dynamodb update-time-to-live --region us-west-2 --table-name "$table" \
    --time-to-live-specification Enabled=false,AttributeName=expiresAfter
```

If the command prints no table, the old deployment has no agent jobs table and there
is nothing to do. If `describe-time-to-live` reports another attribute name, use that
one in `update-time-to-live`. Then wait **at least an hour** before step 6. DynamoDB
refuses a second time-to-live change on a table for a while after the first ("Time to
live has been modified multiple times within a fixed interval"), even once
`describe-time-to-live` reports `DISABLED`, and its documentation allows up to an hour
for a change to be processed. The interval measured on 2026-12-23 was shorter: a table
whose time-to-live had been turned on refused the disable, retried once a minute, until
31 minutes later, and then accepted it. That run did not measure the interval after the
disable, because it waited more than an hour before `apply`, so an hour is still the
wait to plan for. `apply` checks the status, and prints
these commands with the table's name if time-to-live is still on, but it cannot check
that interval, so an `apply` run too soon fails part way on this table; run it again
later.

A table whose time-to-live was turned on recently refuses the disable for the same
reason (for 31 minutes in the run above); wait and run `update-time-to-live` again.

### 2. Check what the expiry rules would delete

```bash
idp-cli terraform migrate-from-genai-idp-terraform check-retention \
    --stack-name my-idp --region us-west-2
```

The module puts a lifecycle rule on every bucket it manages, and adopting a bucket
applies that rule to the objects already in it. With the default parameters the
input, output, test-set and discovery buckets expire objects after 365 days
(`DataRetentionInDays`), the working bucket after 30 days (`LogRetentionDays`), and
the access-log bucket after a fixed 180 days. The old deployment may have had no
such rule.

This phase reads every lifecycle configuration in the installed module, at any
module depth, and works out which bucket each one targets and the period of each
rule. Then, for each bucket the migration keeps (adopted, or named in
`ReportingBucketName`), it lists every object and finds the oldest, and for a
versioned bucket it lists every object version and finds the one that has been
noncurrent longest (dated by the version or delete marker that superseded it). It
fails for each bucket that holds an object, or a noncurrent version, older than the
shortest rule the module would put on it. For a rule set by a parameter, raise the
parameter: run `plan` again with, for example, `--parameters
DataRetentionInDays=1000`. For a fixed rule, copy the objects you need elsewhere
first, then pass `--accept-expiry <kind>` here and to `apply`.

It also fails when it cannot see what it is checking:

- a rule whose period is not a number or a variable it can follow (for example
  `local.x`, an `expiration` with a `date`, or a `dynamic` block), or an inline
  `lifecycle_rule` on a kept bucket. Find the period yourself, then pass
  `--accept-expiry <kind>` for that bucket;
- a lifecycle configuration whose `bucket` it cannot resolve to a bucket, or a module
  call whose source is not a local directory it can read. Either could put a rule on
  a kept bucket, and there is no override, because nothing names the bucket to accept.

A rule whose filter names a key prefix is checked against the objects under that
prefix only, so the module's one-day rule on `temp/lambdahook/` in the working and
discovery buckets does not flag a deployment whose other objects are older than a day.
A rule whose prefix is not a literal string is checked against the whole bucket.

The result says what it did not check: tag and object-size filters (a rule is checked
against every object under its prefix, so a finding may be stricter than the rule),
`newer_noncurrent_versions`, storage-class transitions and incomplete multipart
uploads, and the bucket's current lifecycle configuration, which the module's
replaces.

It reads only. Listing a large bucket takes time and costs one request per 1,000
objects, or per 1,000 versions for a versioned bucket.

### 3. Freeze the old deployment

```bash
idp-cli terraform migrate-from-genai-idp-terraform freeze \
    --stack-name my-idp --region us-west-2 --apply --wait
```

Once the new deployment adopts the input bucket, both deployments would receive its
upload events and process every document twice. `freeze --apply` disables the old
deployment's EventBridge rule on the input bucket. It then scans the whole tracking
table. A document is finished when its status is COMPLETED, FAILED, ABORTED,
REJECTED, REDACTED_SUPERSEDED, QUARANTINED or MALWARE_SCAN_FAILED; a document in
HITL_IN_PROGRESS is waiting for a reviewer and is reported separately, because
whether the new deployment can complete a review the old one started has not been
verified, so finish or reject those reviews in the old web UI first. Every other
document is in flight. `--wait` polls until none is in flight or awaiting review, for
up to `--timeout` seconds (default 1800). A document you have decided to abandon can
be named with `--ignore-document <object key>` (repeatable, here and on `apply`); it
is listed but does not block. Without `--apply` the phase only reports the rule and
the documents. A document's status is read from its `doc#<key>` row with sort key
`none`; a tracking table holding `doc#` rows none of which has that sort key is
reported as a finding rather than as having no documents, because the check could not
read it.

When the old state has no EventBridge rule on the input bucket, `freeze` (and later
`apply`) fails, because the command then cannot tell what starts the old
deployment's workflows.

**From this step on, never run `terraform apply` in the old deployment's directory.**
Its state still records the rule as enabled, and an apply would turn it back on and
fight the new deployment over the resources they now share. The only Terraform
command the old deployment receives from here is the final `destroy`, unless you
back out.

The old deployment's input-bucket notification may also invoke its
knowledge-base ingestion function on upload. The new deployment's apply replaces the
bucket's notification configuration with its own, which removes that.

To back out: the phase prints the `aws events enable-rule` command that turns the
rule back on.

### 4. Fix the configuration table

```bash
idp-cli terraform migrate-from-genai-idp-terraform fix-config \
    --stack-name my-idp --region us-west-2 --apply
```

The old deployment writes `LatestRevision` and `PublishedRevision` counters on its
`Config#<profile>` rows, but never writes the revision bodies they count (its
configuration functions point at a bucket it never creates). On its first deploy the
new deployment reads those counters as a revision history that exists, and writes the
default configuration over yours. This phase backs up every `Config#` row to
`genai-idp-terraform-migration/configuration-table-backup-<time>.json` (readable by
you only), then removes the two counters from each row. The new deployment then
starts each profile's revision history from your existing configuration: its first
deploy records what each profile holds as that profile's first revision. For a
profile the module itself ships (`default`, at least), the same deploy then saves the
module's preset over it as the next revision, as every stack deployment does, so
after `apply` that profile runs the preset and your content is the revision before
it. Step 6a puts it back.

It refuses a table that already holds a revision index (`ConfigRevIndex#` rows):
that means this repository's code has already run against the table, so its counters
are real. Run this phase before the first apply, never after.

To back out: `fix-config --restore <backup file> --apply` writes the backed-up rows
back. Once the first apply has run, the new deployment keeps a revision history for
those profiles (`ConfigRevIndex#<profile>` rows), and writing the old rows back would
replace whatever has been saved since and put the old counters on rows they no longer
describe, so `--restore` is refused then. To get a profile's old content back after
the first apply, use `restore-config` (step 6a); `--restore-after-apply` overrides the
refusal when you mean to discard the new history, as when going back to the old
deployment.

### 5. Adopt the user pool

```bash
idp-cli terraform migrate-from-genai-idp-terraform adopt-user-pool \
    --stack-name my-idp --region us-west-2 --apply
```

An imported user pool's state records every detail Cognito reports about each schema
attribute, such as `string_attribute_constraints` with a minimum length of `0` on
`email`, while the module declares only the attributes themselves. The provider reads
that difference as removing a schema item, Cognito refuses it, and the first apply
fails with `cannot modify or remove schema items`. No change to the module can satisfy
both an imported pool and one the module creates, so this phase fixes the state once,
deliberately, instead:

1. It imports the pool with `terraform import` (a state-only operation), rather than
   with an `import` block, so nothing is applied yet.
2. It saves a plan, reads from it the schema the module declares, and pulls the new
   deployment's state.
3. It backs the state up to `genai-idp-terraform-migration/new-state-backup-<time>.tfstate`,
   rewrites the pool's `schema` in state to the module's form of each attribute the
   module also declares, and pushes it with `terraform state push`.

An attribute the pool has and the module does not declare is dropped from state, not
from the pool. An attribute only the module declares (such as `idp_groups`) is left out
of state, so the apply adds it, which Cognito allows. A difference Cognito cannot
apply at all (an attribute's data type, mutability or required flag) is refused
instead of hidden, naming the parameter to set where there is one.

Without `--apply` the phase prints the `terraform import` it would run and, once the
pool is imported, each schema change.

To back out: the phase prints `terraform state push -force <backup>` and
`terraform state rm` for the pool. Neither changes anything in AWS.

### 6. Review and apply the adoption

```bash
# Plan and check, applying nothing:
idp-cli terraform migrate-from-genai-idp-terraform apply \
    --stack-name my-idp --region us-west-2

# Then apply exactly the plan it checked:
idp-cli terraform migrate-from-genai-idp-terraform apply \
    --stack-name my-idp --region us-west-2 --apply
```

When the old deployment has an agent jobs table, both runs also need
`--accept-change module.idp.aws_dynamodb_table.agent_table:ttl-changed`, the
time-to-live rename described under [Hazards](#hazards), and the disable in
[step 1a](#1a-turn-off-the-old-agent-jobs-time-to-live) must be at least an hour old.

`apply` first checks the earlier phases again: no kept bucket would expire objects
(unless accepted with `--accept-expiry`), the old upload rule exists and is disabled,
nothing is in flight or awaiting review (but the documents named with
`--ignore-document`), and the configuration counters are gone. It then saves a plan
in the new deployment's directory, checks it, and with `--apply` applies exactly that
saved plan. The plan file is deleted afterwards, because it holds the variable values.

A good plan has these properties, and the phase refuses any plan without them:

- Every resource in `adopt.tf` appears as an import, with the import id the plan
  phase wrote, and its action is no change or an in-place update. In-place updates
  are expected: the module's key policy replaces the old one, the tracking table gains
  the module's second index (which builds on adoption), and the adopted buckets get
  the module's encryption, logging, lifecycle and notification settings.
- The user pool is already in state, and its update removes or modifies no existing
  schema item.
- No adopted resource, and no setting resource the plan creates or updates on a kept
  bucket, loses a protection. The phase compares each one's `before` and `after` and
  refuses, among others: point-in-time recovery or deletion protection turned off, a
  secondary index removed, a stream turned off or the time-to-live setting changed on
  a table; versioning suspended, the KMS key removed, a public-access block relaxed or
  `force_destroy` set on a bucket; deletion protection off, multi-factor
  authentication relaxed, a Lambda trigger or a schema attribute removed on the user
  pool; key rotation off, the key disabled or its deletion window shortened. The full
  list is `REFUSED_CHANGES` in `lib/idp_sdk/idp_sdk/_core/terraform_migrate.py`. An
  attribute one of these checks reads that the plan does not record is refused too.
  Each finding names the flag that accepts it, `--accept-change <address>:<rule>`, for
  a change you have reviewed and intend. Every other in-place change to those
  resources is allowed and printed under "In-place changes to review"; read it.
- **Nothing is destroyed, replaced or forgotten**: `0 to destroy`, and no resource
  removed from state by a `removed` block. An adoption has no reason to
  delete anything. Any replace or destroy, of an adopted resource above all, means the
  new deployment would delete data the old deployment owns, so stop and find out why
  rather than working around it. The usual causes are a module that predates the
  user-pool change described under [Before you start](#before-you-start), or a stack
  parameter that differs from what the adopted resource was created with.

Everything else in the plan is created: the new deployment's functions, queues,
state machine, web UI, app client, identity pool, knowledge base and so on.

The apply is not rolled back if it fails part way, as for any Terraform apply. Fix
the cause and run `apply` again; it re-plans from what was created.

After a successful apply, delete `adopt.tf` (keep a copy if you like). Later updates
of the new deployment are meant to use `idp-cli deploy --terraform` from the same
directory, as for any Terraform deployment. **This is unverified**: whether the first
such deploy after the schema rewrite in step 5 plans cleanly against the adopted user
pool has not been measured yet. Run it without applying first and read the plan.

### 6a. Restore the configuration profiles the first deploy replaced

```bash
idp-cli terraform migrate-from-genai-idp-terraform restore-config \
    --stack-name my-idp --region us-west-2 --apply
```

For each profile in the `fix-config` backup whose published revision was cut by the
first deploy (`createdBy: stack-deployment`) right after the revision recording what
the profile held before the migration, this restores that earlier revision as a new
revision. History is not rewritten: the preset stays in the history, and
`idp-cli config-revisions` shows both. A profile the deploy did not replace is left
alone and listed as such. So is a profile with any revision between the pre-migration
one and the published one that was not cut by `stack-deployment`: that is a change
someone made on purpose, which a restore would undo, so the phase names the revision,
who cut it, and the pre-migration revision to restore by hand if wanted. A profile
that has revisions but no pre-migration one (the first deploy could not record it) is
a finding naming the `fix-config` backup file, which is then the only copy of the old
content. Without `--apply` it lists what it would restore.

When the old configuration table had no revision counters, `fix-config` has nothing
to change and writes no backup. `restore-config` then checks every profile in the
configuration table against its revision history instead. A profile with no
pre-migration revision whose history starts at revision 1, as for a profile the new
deployment created, is listed as having nothing to restore. One whose history starts
later is a finding, because a revision number was used before it and the old content
may have been replaced; if `fix-config` ran with another `--terraform-dir`, its backup
is there.

In the measured run the `default` profile was the one replaced, and a configuration
edit made on the old deployment was missing from the new one until this phase ran.

### 7. Verify the new deployment

Before you detach anything, check:

- Existing users sign in to the new web UI with their usual username and password,
  typed with the exact case of their username, and see what their role and per-user
  scope allow (see [Role-Based Access Control](./rbac.md)).
- `idp-cli config-list --stack-name my-idp` shows every configuration profile you
  had, with your content rather than the default configuration.
- A representative document uploaded to the input bucket is processed once, by the
  new deployment, and appears in the new web UI's document list. Documents processed
  before the migration also appear there, because the tracking table was adopted.
- Processing results match what the old deployment produced for the same documents.
  An [evaluation](./evaluation.md) against your baselines is the most reliable check.
- The new deployment's alerts subscription is confirmed (see
  [Who receives the alerts](./monitoring.md#who-receives-the-alerts)).
- The knowledge base, if you use it, indexes the adopted output bucket. It is a new
  knowledge base on S3 Vectors and starts empty, but its data source covers the whole
  output bucket, the deployment starts an ingestion job when it creates that data
  source, and a schedule starts another every 30 minutes, so documents processed
  before the migration are indexed without a manual job. This is read from the
  templates, not measured in a migration run; the data source's ingestion jobs in the
  Amazon Bedrock console show whether it ran. If the first job failed (the deployment
  only logs that), the next scheduled one runs it again, or start one on the data
  source yourself.

### 8. Detach the adopted resources from the old state

```bash
idp-cli terraform migrate-from-genai-idp-terraform detach \
    --stack-name my-idp --region us-west-2 --old-terraform-dir ./old-idp --apply
```

Both states now record the adopted resources, so destroying the old deployment would
delete them. This phase removes them from the old state: the adopted resources, the
resources kept but unmanaged (such as the BDA project), and the settings resources of
each kept bucket and table (public-access blocks, encryption, CORS, notifications,
lifecycle rules, bucket policies), because destroying one of those strips that setting
from the bucket even though the bucket stays. It refuses until the new deployment's
state holds every adopted resource, and refuses an old directory whose state is not
the one `plan` read (its lineage differs) or holds none of the addresses to detach
(either the detach already ran, or it is the wrong directory). With `--apply` it saves
the old state to
`genai-idp-terraform-migration/old-state-backup-before-detach-<time>.tfstate` first,
then runs `terraform state rm` in the old directory.

To back out: `terraform state push -force <backup>` in the old deployment's directory.

### 9. Destroy the old deployment

Check the old deployment's destroy plan before you run it:

```bash
cd old-idp
terraform plan -destroy -out=destroy.tfplan
terraform show -json destroy.tfplan > ../destroy-plan.json
cd ..
idp-cli terraform migrate-from-genai-idp-terraform check-destroy \
    --stack-name my-idp --region us-west-2 --destroy-plan destroy-plan.json
```

`check-destroy` first refuses anything that is not the old deployment's destroy plan:
a file without `format_version` and a non-empty `resource_changes` (a state file, an
empty object), a plan Terraform marked as errored, a plan with any change other than
a delete, and a plan none of whose deletions is an address `plan` recorded for the old
deployment. It then fails if the plan deletes anything the migration kept: an address
that was to be detached (the detach did not run), an adopted or kept bucket, table,
key, user pool, or BDA project, a setting on one of those, a user or group
membership in the adopted pool, or the Region's API Gateway account settings, the
CloudWatch role they name or one of that role's policies. The role is identified
from the destroy plan's own values, or, when the settings are no longer in the destroy
plan, from the copy of the old state saved in the migration directory before the
detach (`detach --apply` and the commands `plan` prints both save one), so this holds
when `plan` ran with an earlier version. If the settings were removed from the old
state by hand and no such copy exists, nothing names the role and its deletion is not
caught. It also fails on a deletion of an address `plan`
never saw, because nothing decided whether that may be destroyed; run `plan` again.
The old deployment's own app client, identity pool and WAF association are expected
in the plan. When it passes, apply the saved destroy plan in the old directory
(`terraform apply destroy.tfplan`).

Destroying the old deployment leaves the Region's API Gateway logging role in place:
step 8 detached the old API Gateway account settings and the CloudWatch role they
name, so there is nothing to set again afterwards. A destroy plan made after a detach
by an earlier version of `idp-cli`, which did not detach them, still deletes them, and
`check-destroy` then fails and says to run `plan` again with this version and then
`detach --apply`. The old CloudWatch role stays in the account, managed by neither
deployment. When the new deployment logs API access (its `LogLevel` is `INFO` or
`DEBUG`), its module sets the Region's setting to a role of its own; read the role
the setting names now with `aws apigateway get-account --region us-west-2` before
you delete the old one.

The upstream repository documents how its resources are deleted, including deletion
protection on its Cognito resources. The adopted pool is no longer in the old state,
so its deletion protection does not matter here. This step cannot be undone, which
is why the backups under [Before you start](#before-you-start) matter.

## Old deployments with a private network, MCP or test datasets

`plan` refuses an old state that holds a VPC or any of its parts, or any
`aws_cloudformation_stack`, because each needs a decision the command does not make
for you: whether the network stays for the new deployment, and what the stack's
custom resource does when it is deleted. Upstream creates these resources in three
places, and each has a procedure below that you run **before** [step 1](#1-plan), in
the old deployment's directory, so that the state `plan` reads no longer holds them.
For MCP the command does it (`remove-mcp`); the private network and the test datasets
are manual procedures. After that the migration is the one above, with the extra
`--parameters` each procedure names.

Run them inside the maintenance window, because each one changes the running old
deployment, and before [step 3](#3-freeze-the-old-deployment): the MCP and
test-dataset procedures run a targeted `terraform destroy` in the old directory, which
the freeze rules out afterwards. Save the old state again when you are done, so that
`plan` reads the state as it now is:

```bash
cd old-idp
terraform state pull > ../old-idp.tfstate
cd ..
```

The addresses below are those of upstream's `examples/` configurations, which call the
upstream module as `module.genai_idp_accelerator`. If your root calls it something
else, substitute that name. The commands that list addresses read them from the saved
state rather than assuming them.

How much of each procedure has been exercised is stated in its own section, under
"What has been tested". The MCP procedure passed end to end against a live old
deployment on 2026-12-23, and the private-network procedure, for upstream's
`private_network` input, on 2026-12-25; the test-dataset procedure has not been run end
to end. The live test has a variant for MCP
(`make stacktest-terraform-migration VARIANT=mcp`) and one for MCP and both datasets
(`VARIANT=mcp-datasets`), whose only run stopped at the upstream deploy because
upstream's dataset stacks did not complete (see [Test datasets](#test-datasets)). It has
no private-network variant. Rehearse in a non-production account first.

The stack names below start with upstream's name prefix, which is the `prefix` you
gave upstream followed by a random suffix (`<prefix>-<suffix>-api-...`); read the exact
names from the `name` attribute of each `aws_cloudformation_stack` in the saved state.

### Private network (VPC)

Upstream places its functions in a VPC in two ways, and the old state holds different
resources for each:

- **The upstream module's `private_network` input** (with `vpc_subnet_ids` and
  `vpc_security_group_ids`): the VPC, subnets and security groups are yours, created
  outside upstream, and upstream creates only the VPC endpoints its functions need,
  under `module.genai_idp_accelerator.module.vpc_endpoints[0]`
  (`aws_vpc_endpoint.interface["<service>"]`, and `s3_gateway[0]` and
  `dynamodb_gateway[0]` when you gave it route tables).

  Upstream `v0.6.4-tf.0` and `v0.6.9-tf.0` do not deploy this way as released, so a
  deployment of this shape differs from upstream in two places, and the migration
  handles both. With upstream's default CodeBuild builds, every CodeBuild role in the
  VPC attaches the managed policy `service-role/AWSCodeBuildVPCAccessExecutionRole`,
  which AWS does not have, so the apply fails; local builds (`build = { lambda_local
  = true, ui_local = true }` in the example) skip every one of them. And the
  `version_check_resolver` function is placed in the VPC without any network-interface
  permission on its role, so Lambda refuses to create it; a fix of your own, such as an
  `aws_iam_role_policy_attachment` of `service-role/AWSLambdaVPCAccessExecutionRole`
  to that role beside the module call, is in the old state like upstream's own
  resources, and `plan` treats it the same way, by its type.
- **Upstream's `examples/bedrock-llm-processor-vpc` configuration**, when you did not
  give it a `vpc`: it also creates the VPC itself in the example's root (`aws_vpc.main`,
  `aws_subnet.isolated`, `aws_route_table.isolated`,
  `aws_route_table_association.isolated`, `aws_security_group.lambda` and
  `aws_security_group.vpc_endpoints`) and its endpoints under `module.vpc_endpoints[0]`.
  Note that the migration command's resource mapping was measured against
  `examples/unified-processor` only, so for this example the rest of the migration is
  untried as well (see [How much of this has been tested](#how-much-of-this-has-been-tested)).

In both cases the network should outlive the old deployment, because the new
deployment is going to run in it. So these resources are removed from the old state,
which leaves them in the account managed by neither deployment, and the new deployment
is pointed at them with its VPC parameters. Nothing in the network is recreated, and
the network holds no data, so nothing is at risk; what could go wrong is that the old
destroy deletes a subnet or endpoint the new deployment now uses, which removing them
from the old state prevents.

1. List every network resource in the old state, and check the list:

   ```bash
   jq -r '.resources[] | select(.mode == "managed") | select(.type | test(
       "^aws_(vpc|subnet|route_table|route_table_association|route|security_group|security_group_rule|vpc_security_group_(ingress|egress)_rule|vpc_endpoint|vpc_endpoint_route_table_association|internet_gateway|nat_gateway|eip|network_acl)$"))
     | (if .module then .module + "." else "" end) + .type + "." + .name as $a
     | .instances[] | $a + (if has("index_key") then
         (if (.index_key | type) == "string" then "[\"" + .index_key + "\"]"
          else "[" + (.index_key | tostring) + "]" end) else "" end)' \
     old-idp.tfstate > network-addresses.txt
   cat network-addresses.txt
   ```

   Every line should be a VPC, a subnet, a route table, a security group or an
   endpoint. Look up anything else before you remove it.

2. Write down the identifiers the new deployment needs, from the same state: the VPC
   id, the subnets the functions ran in (upstream's `vpc_subnet_ids`), the security
   group they used (`vpc_security_group_ids`; the new deployment takes one), and, if
   the old REST API was private (`api.api_gateway_visibility = "PRIVATE"`), the id of
   the `execute-api` endpoint:

   ```bash
   jq -r '.resources[] | select(.type == "aws_vpc_endpoint") | .instances[]
     | .attributes | [.id, .service_name, .vpc_endpoint_type] | @tsv' old-idp.tfstate
   ```

   With the `private_network` input the VPC, subnets and security group are not
   resources in the old state, because upstream did not create them. Read them from
   the functions' network settings instead, which lists each combination with the
   number of functions using it:

   ```bash
   jq -r '.resources[] | select(.mode == "managed" and .type == "aws_lambda_function")
     | .instances[].attributes.vpc_config[]?
     | [.vpc_id, (.subnet_ids | sort | join(",")), (.security_group_ids | sort | join(","))]
     | @tsv' old-idp.tfstate | sort | uniq -c
   ```

   Every function of upstream's that is in the VPC uses the same subnets and security
   group, so expect one line. Upstream leaves its feature-platform functions and the
   knowledge base ingestion function outside the VPC, so they are not counted.

3. Remove them from the old state, saving a copy first:

   ```bash
   cd old-idp
   terraform state pull > ../old-idp-before-network-rm.tfstate
   while IFS= read -r address; do
     terraform state rm "$address"
   done < ../network-addresses.txt
   terraform state pull > ../old-idp.tfstate
   cd ..
   ```

   To back out: `terraform state push -force ../old-idp-before-network-rm.tfstate` in
   the old directory. `terraform state rm` changes nothing in AWS.

4. Run [`plan`](#1-plan) with the VPC parameters (comma-separated subnet lists are
   kept whole):

   ```bash
   idp-cli terraform migrate-from-genai-idp-terraform plan \
       --stack-name my-idp --region us-west-2 \
       --old-state old-idp.tfstate --admin-email admin@example.com \
       --parameters "DeployInVPC=true,VpcId=vpc-0123456789abcdef0,PrivateSubnetIds=subnet-0aaa,subnet-0bbb,LambdaSecurityGroupId=sg-0123456789abcdef0"
   ```

   For a private REST API add `ApiGatewayVisibility=PRIVATE`,
   `LambdaSubnetIds=<the same subnets>` and `ApiGatewayVpcEndpointId=<the execute-api
   endpoint id>`. [VPC Secured Mode](./vpc-secured-mode.md) describes each parameter.

Check two things about the network before you apply, because this repository's
deployment needs more from it than upstream's did:

- **Endpoints.** Upstream created only the endpoints its own functions used. Compare
  the list from step 2 with [the endpoints VPC Secured Mode
  requires](./vpc-secured-mode.md#required-vpc-endpoints): upstream's set does not
  include `ecr.api`, `cloudformation` or `glue` (the three the live run below had to
  create; compare the lists rather than relying on this one), and
  `bedrock-data-automation-runtime` is
  needed for Blueprint mode. Create the missing ones before `apply`, for example with
  `scripts/create_vpc_endpoints.sh`, which skips the endpoints that exist.
- **The image bootstrap's endpoints.** The deployment builds nothing: every
  function's container image is built when the release is published, and the image
  bootstrap copies the images from the artifacts bucket into the deployment's ECR
  repository. With `DeployInVPC=true` that function runs in `PrivateSubnetIds` and
  calls S3, `ecr.api` and `lambda` (under Terraform it makes no CloudFormation call),
  and `kms` when `CustomerManagedKmsKeyArn` is set, so a fully isolated network,
  such as the `bedrock-llm-processor-vpc` example's (no internet gateway and no NAT),
  needs those endpoints before `apply` (see
  [VPC Secured Mode](./vpc-secured-mode.md#environments-without-internet-access)).

After the migration the network is managed by neither deployment. To manage it with
Terraform again, import it into a root configuration of your own with `import` blocks,
by the identifiers from step 2. **Never run `terraform apply` in the old directory**
after step 3 above, as after the freeze: its configuration still declares the
endpoints, and it would try to create a second set.

#### Network interfaces the new deployment shares with the old one

Lambda gives all the functions in an account that use the same subnets and security
groups one network interface per subnet, and deletes it some time after the last of
those functions is gone, with the permissions of the role of the function that created
it (see [Deleting a deployment whose functions are in a
VPC](./terraform.md#deleting-a-deployment-whose-functions-are-in-a-vpc)). The new
deployment runs on the old deployment's subnets and security group, so its functions
use the interfaces upstream's functions created and create none of their own. Those
interfaces are named for the upstream function that created them
(`AWS Lambda VPC ENI-<upstream function>`), which carries neither deployment's stack
name, and the old deployment's destroy deletes that function and its role while the new
deployment is still using them.

That does not affect the new deployment while it runs: in the live run below, the new
deployment processed a document normally after the role was gone. It matters when the
interfaces are no longer used, which is when the new deployment is deleted or moved to
other subnets or another security group. Lambda then cannot delete them, and they stay
in the subnets as orphaned interfaces (type `interface`, status `available`), keeping
their addresses and keeping the subnets and the security group from being deleted. The
cleanup command on the [Terraform Deployment](./terraform.md#deleting-a-deployment-whose-functions-are-in-a-vpc)
page selects interfaces by the new deployment's stack name, so it does not find these.
List them by the security group instead:

```bash
aws ec2 describe-network-interfaces \
  --filters Name=group-id,Values=<security group> Name=status,Values=available \
    "Name=description,Values=AWS Lambda VPC ENI-*" \
  --query "NetworkInterfaces[?InterfaceType=='interface'].[NetworkInterfaceId,Description]" \
  --output text
```

Delete each with `aws ec2 delete-network-interface --network-interface-id <id>` once at
least 25 minutes have passed since the last function using the security group was
deleted. That wait is the check that matters here: the function the description names
is upstream's, deleted at the old destroy, so `aws lambda get-function --function-name
<name>` already answers `ResourceNotFoundException` and confirms nothing. A destroy of
a module from release 0.7.1 or later waits 25 minutes before deleting its roles, so
that time has usually passed when it returns.
A function of another deployment on the same security group keeps an interface
`in-use`, so the `available` filter leaves it alone, but an interface of a deployment
whose functions were deleted shortly before is `available` too. So before deleting one,
check that the function its description names is one of the old deployment's, which
are listed in the saved old state:

```bash
jq -r '.resources[] | select(.type == "aws_lambda_function")
  | .instances[].attributes.function_name' old-idp.tfstate
```

This assumes the security group is used only by the two deployments, as the
procedure's own steps leave it.

Giving the new deployment a security group of its own would make its functions create
their own interfaces, with their own roles, so that only the old deployment's interfaces
would be left after its destroy. The endpoints upstream created are in upstream's
security group, which must then accept HTTPS from the new one. That variant has not
been tried.

#### What has been tested

The procedure for upstream's `private_network` input passed end to end in a live run on
2026-12-25 in `us-west-2`, against upstream `v0.6.9-tf.0` (`examples/unified-processor`).
The network was a VPC created for the run, with two private subnets behind a NAT gateway
and one security group allowing HTTPS from the VPC. Upstream was given that network
through an override file setting `vpc_subnet_ids`, `vpc_security_group_ids` and
`private_network` (with the private route table), and with the local builds and the
`version_check_resolver` fix described above, because it does not deploy otherwise. It
created 18 endpoints (16 interface endpoints with private DNS, and the S3 and DynamoDB
gateways), and it was seeded as in the other runs: two documents processed in the VPC,
two users, a configuration edit, an evaluation baseline and a test set.

- Steps 1 to 3 above, with the commands as given, listed the 18 endpoints and nothing
  else, and removed them from the old state, which then held no network resource.
  `plan` with `DeployInVPC=true`, the VPC, both subnets and the security group wrote
  them into the new configuration with the subnet list whole, and refused nothing,
  including the `version_check_resolver` fix.
- `scripts/create_vpc_endpoints.sh` skipped the 13 endpoints it found and created
  `ecr.api`, `cloudformation` and `glue`.
- The adoption plan was `22 to import, 1862 to add, 21 to change, 0 to destroy`, with
  the agent-jobs time-to-live change accepted, and the apply took 31 minutes. All 127 of
  the new deployment's functions ran on the kept subnets and security group, the image
  bootstrap among them, and all 18 of upstream's endpoints were still `available`.
- The checks of the other runs passed: both users signed in with their old passwords
  and kept their scopes; the configuration edit and both seeded documents were there;
  nothing in a kept bucket or table was missing; a new upload was processed once, by
  the new deployment only; and `terraform plan` in the new directory reported no
  changes.
- The old deployment's destroy plan passed `check-destroy`, and the destroy removed 657
  resources and nothing in the network: afterwards every endpoint was still `available`,
  both users still signed in, and the seeded documents were still listed.
- The new deployment's functions used the two interfaces upstream's
  `idp-lookup-function` had created, and the old destroy deleted that function and its
  role. A document uploaded after that was processed in 80 seconds. After the new
  deployment was deleted, the interfaces stayed in use for 18 to 20 minutes, then became
  `available`, and were still `available` 25 minutes after the delete, as described in
  [the section above](#network-interfaces-the-new-deployment-shares-with-the-old-one).
  They were deleted by hand, and the VPC was then deleted without error.

Not measured: the `bedrock-llm-processor-vpc` example's shape (a VPC upstream created,
with no NAT), a network without a route to the internet, a private REST API
(`ApiGatewayVisibility=PRIVATE`), and a security group of its own for the new
deployment.

### MCP

Upstream's MCP feature (`api.enable_mcp`, the `enable_mcp` variable of
`examples/unified-processor`) lives in
`module.genai_idp_accelerator.module.mcp_integration[0]`. It creates an Amazon
Bedrock AgentCore gateway through a one-resource CloudFormation stack
(`aws_cloudformation_stack.agentcore_gateway`), the gateway's functions and roles, two
app clients in the user pool (`mcp_client` and `mcp_connector`), and an OAuth resource
server in the pool (`aws_cognito_resource_server.mcp`, identifier
`idp-mcp-connector`).

None of it holds data; it is an access path. The new deployment creates its own
gateway, clients and resource server when `EnableMCP=true`, so the old ones are
destroyed **before** `plan`, for two reasons:

- `plan` refuses an old state that still holds the resource server: it would
  otherwise be kept in the adopted pool, as `plan` keeps the pool's other settings,
  and Cognito refuses a second resource server with the same identifier, so the new
  deployment's apply would fail creating its own:
  `idp-mcp-connector already exists in user pool <id>`.
- The stack's custom resource deletes the gateway when the stack is deleted, and
  finds it by name. Deleting it now, while the old deployment's gateway manager
  function still exists to answer the delete, is the clean way to do that.

What changes for MCP users: from this step until the new deployment's apply there is
no MCP endpoint, and afterwards the endpoint has a new URL, and the app clients have
new client ids and secrets. Every MCP client has to be reconfigured with the new
values (see [MCP server](./mcp-server.md)).

**The old web UI also stops working at this step.** The targeted destroy reaches
outside the MCP module, because the old deployment's API depends on it: in the live
run on 2026-12-23 against upstream `v0.6.9-tf.0` it destroyed 27 resources, 16 in
`module.mcp_integration[0]` and 11 in `module.processing_environment_api[0]`, among
them the API's dispatcher and configuration-resolver functions, the API Gateway stage
and deployment, the dispatcher's field map parameter and its IAM propagation wait. So
from this step on the old web UI has no API to call and cannot be used, until users
move to the new deployment's web UI after its apply. Document processing does not use
any of those resources, so uploads to the input bucket are still processed by the old
deployment until the [freeze](#3-freeze-the-old-deployment). Plan the maintenance
window from this step, not from the freeze.

1. Run `remove-mcp` in the old deployment's directory, first without `--apply`:

   ```bash
   idp-cli terraform migrate-from-genai-idp-terraform remove-mcp \
       --stack-name my-idp --region us-west-2 --old-terraform-dir old-idp
   ```

   It finds every `module.mcp_integration` in the old state, plans a targeted destroy
   of it (`terraform plan -destroy -target=...`) and lists what the plan deletes, with
   a note naming how many of those resources are outside the MCP module. A targeted
   destroy also destroys whatever depends on its target, so the command refuses the
   plan when it does anything but delete, or deletes anything but a resource of a type
   the migration recreates anyway (a function, role, policy, log group, permission,
   SSM parameter, IAM propagation wait, API Gateway resource and the like) or, inside
   the MCP module, the gateway stack and the resource server. A bucket, a table, the
   user pool, a user or the KMS key in the plan is refused, and so is a queue, a state
   machine, an event rule or an event source mapping outside the MCP module, because
   the old deployment is still processing documents at this step and destroying one
   could drop work in flight; upstream's MCP integration has none among its
   dependents. The note lists every address the plan deletes outside the MCP module;
   read it, because a function the processing path shares would not be refused. If the
   state records no id for the gateway, the command says so and the gateway has to be
   looked up by hand (below). Without `--apply` it
   applies nothing and removes the saved plan again.

2. Run it again with `--apply`, then save the state again:

   ```bash
   idp-cli terraform migrate-from-genai-idp-terraform remove-mcp \
       --stack-name my-idp --region us-west-2 --old-terraform-dir old-idp --apply
   cd old-idp
   terraform state pull > ../old-idp.tfstate
   cd ..
   ```

   With `--apply` it saves the old state to
   `~/.idp-cli/terraform-backups/<directory>-<hash>/old-state-backup-before-remove-mcp-<time>.tfstate`,
   outside the old directory because that is usually a git checkout and the state holds
   secret values (the file is readable by its owner only; delete it once the migration
   is done), plans and checks the destroy again, applies exactly that plan, and then checks that the
   gateway and the resource server are gone. The gateway check matters because
   upstream's gateway manager answers the delete with success even when deleting the
   gateway failed (it logs the error and reports success), so the stack reaching
   `DELETE_COMPLETE` does not show that the gateway was deleted. If the gateway is
   still there the command fails and says how to delete it: its targets first
   (`delete-gateway-target`), then the gateway (`delete-gateway`). It does not collide
   with the new deployment's gateway, which is named after the new stack, but nothing
   would manage it. If the resource server is still in the pool, the new deployment's
   apply would fail, so remove it before `plan`. The lookups use the command's own
   credentials and `--region`, so run it with credentials for the old deployment's
   account and Region; when the gateway stack recorded in the state is elsewhere, the
   command checks nothing and says so, because a lookup in the wrong account would
   answer "not found" for a gateway that still exists.

   The stack itself ends in `DELETE_FAILED` only when the function never answered.
   Do not remove the stack from the state to get past that: it would then be left with
   a custom resource whose function the old destroy deletes.

   To do the same by hand, plan
   `terraform plan -destroy -out=mcp-destroy.tfplan
   -target='module.genai_idp_accelerator.module.mcp_integration[0]'` in the old
   directory, read `terraform show -json mcp-destroy.tfplan` against the rule above,
   apply exactly that plan with `terraform apply mcp-destroy.tfplan`, and look the
   gateway up with `aws bedrock-agentcore-control list-gateways` (it is named
   `<prefix>-<suffix>-api-analytics-gateway`).

3. Run [`plan`](#1-plan) with `--parameters "EnableMCP=true"` (together with any other
   parameters you pass), and the rest of the migration as above. `plan` refuses an old
   state that still holds the MCP integration's stack or resource server, and names
   `remove-mcp`.

4. After [step 7](#7-verify-the-new-deployment), give MCP clients the new deployment's
   endpoint and credentials.

To back out before the freeze, run `terraform apply` in the old directory, which
creates a new gateway, new clients and a new resource server (with new values, as
after the migration).

#### What has been tested

The manual procedure passed end to end in a live run on 2026-12-23 in `us-west-2`:
upstream `v0.6.9-tf.0` (`examples/unified-processor` with `enable_mcp = true`) was
deployed and seeded, the targeted destroy above was planned, checked and applied, and
the migration then ran every phase with `--apply` and `EnableMCP=true`. After it the old
gateway was gone and the new deployment's gateway was `READY`, the new deployment had
its own `idp-mcp-connector` resource server in the adopted pool, both seeded users
signed in with their old passwords and kept their scopes, both seeded documents were
listed as completed, a new upload was processed once and by the new deployment only,
and the old deployment's destroy plan passed `check-destroy` and left every adopted
bucket and table standing. The DynamoDB time-to-live interval measured in that run is
in [step 1a](#1a-turn-off-the-old-agent-jobs-time-to-live).

The `remove-mcp` command, which automates that destroy and its checks, passed the same
end-to-end run on 2026-12-24 in `us-west-2`, with the same upstream release and
configuration, used in place of the manual procedure. Without `--apply` it listed the
27 deletions (11 of them outside the MCP module, as above), refused nothing, applied
nothing and left no saved plan in the old directory. With `--apply` it wrote the old
state backup (readable by its owner only) under `~/.idp-cli/terraform-backups/`,
applied the destroy in 77 seconds and reported no finding; a separate check then found
the gateway stack, the gateway, the `idp-mcp-connector` resource server and both MCP app
clients gone, and no `mcp_integration` address left in the old state. The migration
then ran every phase with `--apply` and `EnableMCP=true` (the adoption plan was
`22 to import, 1931 to add, 21 to change, 0 to destroy`, with the agent-jobs
time-to-live change accepted), and the checks above passed again: both users signed in
with their old passwords and kept their scopes, the configuration edit and both seeded
documents were there, nothing in a kept bucket or table was missing, a new upload was
processed once and by the new deployment only, the new gateway was `READY` with its own
resource server, `terraform plan` in the new directory reported no changes, and after
the old deployment's destroy (which passed `check-destroy`) both users still signed in.
Its checks are also tested offline against a reduction of the plan the first run made,
holding one resource of each type the plan deleted inside and outside the MCP module.
Not measured: MCP clients calling the new deployment's gateway.

Also measured: Cognito refuses a second resource server with the identifier
`idp-mcp-connector` in a pool that already has one (on a throwaway pool), which is why
the old one must go.

### Test datasets

Upstream's Test Studio can deploy two labelled datasets (`api.enable_w2_dataset` and
`api.enable_fcc_dataset` on the upstream module; `examples/unified-processor` does not
expose them, so a deployment has them only when its root sets them). Each is a
one-resource CloudFormation stack under
`module.genai_idp_accelerator.module.processing_environment_api[0]`
(`aws_cloudformation_stack.w2_dataset[0]` and `fcc_dataset[0]`) whose custom resource
downloads the dataset into the test-set bucket, under `fake-w2/` and
`realkie-fcc-verified/`, and writes the test set's record (`testset#fake-w2` and
`testset#realkie-fcc-verified`, sort key `metadata`) into the tracking table.

The data is in the test-set bucket and the tracking table, both of which the migration
adopts, so it stays. The stacks themselves hold nothing, and their custom resources
leave the data in place when the stack is deleted (the deployers answer a delete
without touching anything, read from upstream's `src/lambda/w2_dataset_deployer` and
`fcc_dataset_deployer` at the pinned releases). This repository's module deploys both
datasets on every deployment, with the same test-set ids, prefixes and dataset
versions, and its deployer skips the download when the tracking table already records
that version and the bucket holds its files, so on the new deployment's first apply it
only rewrites each record's description, with the same text.

1. Plan the targeted destroy of both stacks, and read it before applying:

   ```bash
   cd old-idp
   terraform plan -destroy -out=datasets-destroy.tfplan \
       -target='module.genai_idp_accelerator.module.processing_environment_api[0].aws_cloudformation_stack.w2_dataset[0]' \
       -target='module.genai_idp_accelerator.module.processing_environment_api[0].aws_cloudformation_stack.fcc_dataset[0]'
   terraform show -json datasets-destroy.tfplan | jq -r '.resource_changes[]
     | select(.change.actions != ["no-op"]) | [(.change.actions | join(",")), .address] | @tsv'
   ```

   Leave out a `-target` for a dataset the old deployment does not have. The plan
   should list the stacks and nothing else.

2. Apply it and save the state again:

   ```bash
   terraform apply datasets-destroy.tfplan
   terraform state pull > ../old-idp.tfstate
   cd ..
   ```

3. Run [`plan`](#1-plan) and the rest of the migration as above. No parameter is
   needed.

[Step 2](#2-check-what-the-expiry-rules-would-delete) applies to the dataset files
like any other object in the test-set bucket.

**A dataset stack may never have finished creating.** In a live deployment of
upstream `v0.6.9-tf.0` with both datasets on, neither stack completed: CloudFormation
reported that it never received a response from either custom resource, both stacks
stayed in `CREATE_IN_PROGRESS` until Terraform's 30-minute timeout failed the apply,
and destroying them later failed in the same way (`DELETE_FAILED`, no response). The
logs were gone before they were read, so the cause is inferred from upstream's code at
the pinned releases rather than measured: Terraform packages each deployer from its
source directory alone, without the packages its `requirements.txt` lists
(`cfnresponse` among them), so the handler cannot import and never answers; and the
function's environment names the bucket `TEST_SET_BUCKET` while the deployer reads
`TESTSET_BUCKET`. If that is right, an upstream deployment with the datasets on never
has a dataset stack in `CREATE_COMPLETE`, and never wrote any dataset data. Check each
stack's status first:

```bash
aws cloudformation describe-stacks --region us-west-2 \
    --stack-name <prefix>-api-w2-dataset --query 'Stacks[0].StackStatus'
```

A stack in `CREATE_COMPLETE` is handled by the steps above. Any other stack's custom
resource will not answer a delete either, so the targeted destroy would hang. Wait
until the stack is no longer `..._IN_PROGRESS` (CloudFormation gives up on a custom
resource after about an hour), then delete it with `aws cloudformation delete-stack`.
Only if that ends in `DELETE_FAILED`, delete it again while keeping its custom
resource, which only tells CloudFormation to stop waiting (CloudFormation accepts
`--retain-resources` only for a stack in `DELETE_FAILED`). Then remove it from the old
state:

```bash
aws cloudformation delete-stack --region us-west-2 \
    --stack-name <prefix>-api-w2-dataset --retain-resources W2DatasetDeployment
cd old-idp
terraform state rm 'module.genai_idp_accelerator.module.processing_environment_api[0].aws_cloudformation_stack.w2_dataset[0]'
terraform state pull > ../old-idp.tfstate
cd ..
```

Use `FccDatasetDeployment` for the `<prefix>-api-fcc-dataset` stack. A deployer that
never answered may also never have written its dataset, so check the test-set bucket
and the `testset#` record before you count on it being there. The new deployment's own
deployers then download whatever is missing.

To back out before the freeze, run `terraform apply` in the old directory, which
creates the stacks again; the deployers find the datasets already there.

#### What has been tested

Measured: the failure above, and that `delete-stack --retain-resources` removes a
dataset stack in `DELETE_FAILED` (both stacks, in the same live run). Checked without
AWS: the dataset stacks are what `plan` refuses, and once they are removed from the
old state it has no refusal left. Read from the code rather than measured: that the
deployers leave the data in place on delete, and that this repository's deployers find
the data and skip the download. Not measured: the targeted destroy of a completed
dataset stack and the migration after it.

## Moving the deployment into your own root configuration

After the migration the new deployment lives in the directory `idp-cli` wrote,
`./idp-terraform/my-idp` here, with its state kept locally in that directory unless
you added a backend there. You can
keep it there and update it with `idp-cli deploy --terraform`; to keep that state in a
remote backend, put a `terraform { backend "s3" { ... } }` block in a file of its own
in the directory (not in `main.tf`, which `idp-cli` rewrites) and run
`terraform init -migrate-state` there, which copies the local state into the backend.

To manage it from a root configuration of your own instead, such as one in an
infrastructure repository, move the `module "idp"` block and its state. Do this only
after step 9: until then the migration phases read the new deployment's directory and
state.

1. Add a `module "idp"` block to your root configuration with the same `source` as
   the one in the `idp-cli` directory's `main.tf`, and the same inputs. That `main.tf`
   passes each input as `<name> = var.<name>`, and `terraform.tfvars` beside it holds
   the values, some of which can be sensitive. Keep the block's name `idp`, so that
   every resource keeps its `module.idp.` address. Configure the providers `main.tf`
   configures (`aws`, and `awscc` only if `main.tf` has it) for the same Region, and
   with the same `assume_role` if `main.tf` has one. The module's provider constraints then apply to your whole root (see
   [Using the module beside your own resources](./terraform.md#using-the-module-beside-your-own-resources)).
2. Save the deployment's state from the `idp-cli` directory:

   ```bash
   (cd idp-terraform/my-idp && terraform state pull) > idp.tfstate
   ```

3. Move it into your root's state. If your root has no state yet, run
   `terraform init` there and push the file as it is:

   ```bash
   terraform state push idp.tfstate
   ```

   If your root already has state, move the module into a copy of it, then push the
   copy back:

   ```bash
   terraform state pull > root.tfstate
   terraform state mv -state=idp.tfstate -state-out=root.tfstate module.idp module.idp
   terraform state push root.tfstate
   ```

4. Run `terraform plan` in your root. It should plan no change under `module.idp`; a
   change there means the `source` or an input differs from what the `idp-cli`
   directory applied, so fix that before you apply anything.
5. Stop using the `idp-cli` directory. Its state still records every resource, so an
   `idp-cli deploy --terraform` or `delete --terraform` against it would act on the
   deployment your root now manages. Keep it, with `idp.tfstate`, only as a backup
   until you are sure of the move, and run nothing in it.

From then on, upgrade and delete the deployment as for any deployment from your own
root configuration (see [Upgrading](./terraform.md#upgrading) and
[Deleting](./terraform.md#deleting)). The `idp-cli` commands that take
`--stack-name`, such as `process` and `config-upload`, keep working, because they find
the deployment through its label stack, which moves with the module. These steps are
ordinary Terraform state operations and have not been run against a migrated
deployment; keep the backups until `terraform plan` in your root is clean.

## What happens to each resource

**Adopt** means an `import` block (or, for the user pool, `terraform import`) puts
the existing resource under the new deployment. **Recreate** means the new deployment
creates its own and the old one is destroyed with the old deployment. **Keep
unmanaged** means it stays in the account, managed by neither.

| Old resource | Verdict | New address (under `module.idp`) | Evidence |
|---|---|---|---|
| Input, output, working buckets | Adopt | `aws_s3_bucket.input_bucket`, `output_bucket`, `working_bucket` | measured |
| Evaluation baseline bucket | Adopt | `aws_s3_bucket.evaluation_baseline_bucket[0]` | measured |
| Test-set bucket | Adopt | `aws_s3_bucket.test_set_bucket` | measured |
| Discovery bucket | Adopt | `aws_s3_bucket.discovery_bucket` | measured |
| Access-log bucket | Adopt (fixed 180-day expiry) | `aws_s3_bucket.logging_bucket` | measured |
| Reporting bucket | Kept by naming it in `ReportingBucketName` | none (not imported) | measured |
| KMS key | Adopt; the module's key policy replaces the old one | `aws_kms_key.customer_managed_encryption_key` (`awscc_kms_key.customer_managed_encryption_key` with a module that still used `awscc`) | measured, at both addresses |
| KMS key alias | Keep unmanaged, still pointing at the adopted key | none | inferred |
| Tracking table | Adopt; the module's second index builds on adoption | `aws_dynamodb_table.tracking_table` | measured |
| Configuration table | Adopt after `fix-config` | `aws_dynamodb_table.configuration_table` | measured |
| Users table | Adopt | `aws_dynamodb_table.users_table` | measured |
| Agent chat sessions table | Adopt | `aws_dynamodb_table.chat_sessions_table` | measured |
| Agent chat messages table | Adopt | `aws_dynamodb_table.chat_messages_table` | measured |
| Chat memory table | Adopt | `aws_dynamodb_table.id_helper_chat_memory_table` | measured |
| Document-chat sessions table | Adopt | `module.apiresolverstack.aws_dynamodb_table.chat_document_sessions_table` | measured |
| Agent jobs table | Adopt (see the time-to-live note below) | `aws_dynamodb_table.agent_table` | measured |
| Cognito user pool | Adopt with `adopt-user-pool` | `aws_cognito_user_pool.user_pool` | measured |
| Admin, Author, Reviewer, Viewer groups | Adopt | `aws_cognito_user_group.<role>_group` (`awscc_cognito_user_pool_group.<role>_group` with a module that still used `awscc`) | measured, at both addresses |
| Admin user and its Admin membership | Adopt, when the username is exactly `--admin-email` | `aws_cognito_user.admin_user`, `aws_cognito_user_in_group.admin_user_to_group_attachment` | measured |
| Other users and groups in the pool | Keep in the pool, unmanaged | none | measured |
| Discovery tracking table | Recreate (its key schema differs) | | measured |
| Concurrency table | Recreate | | measured |
| Queues | Recreate, after `freeze` drains them | | measured |
| Web UI bucket, app client, identity pool, settings parameters | Recreate | | measured |
| Knowledge base (OpenSearch Serverless collection and index) | Recreate on S3 Vectors, which indexes the output bucket again | | measured |
| Reporting Glue database and tables | Recreate (catalog metadata only) | | measured |
| Installed-features table | Recreate; features installed on the old deployment do not carry over | | measured |
| Test-sets table | Recreate; test-set definitions do not carry over, their documents stay in the adopted bucket | | measured |
| BDA project | Keep unmanaged; the `bda` configuration row names it | none | measured |
| API Gateway account settings (the Region's CloudWatch logging role), and the role they name with its policies | Keep unmanaged; destroying the role, or the settings with `hashicorp/aws` 6.0 or later (5.75.1 to 5.100 with `reset_on_delete = true`), would stop API Gateway logging for every API in the Region | none | inferred |
| Fine-tuning data bucket, hosted-UI domain | Not handled; `plan` refuses | | |

Functions, roles, policies, log groups, the state machine, event rules and the other
resources without data are destroyed with the old deployment and recreated by the new
one.

## Hazards

- **Usernames are case-sensitive.** The old pool was created with case-sensitive
  usernames, and Cognito cannot change that, so the adopted pool keeps it: each user
  signs in with the exact case of their username. The same applies to
  `--admin-email`.
- **Expiry rules apply to old objects.** See [step 2](#2-check-what-the-expiry-rules-would-delete).
- **Both deployments would process uploads** once the input bucket is shared, unless
  the old upload rule is off and in-flight documents have finished. See
  [step 3](#3-freeze-the-old-deployment).
- **The old deployment must never be applied again** after the freeze, and after the
  detach it may only be destroyed. An apply would re-enable its upload rule and
  rewrite settings on resources the new deployment now owns.
- **Agent jobs keep their old time-to-live attribute.** The old agent jobs table
  expires rows on `expiresAfter`; the module sets `ExpiresAfter`, so rows written
  before the migration no longer expire. `apply` refuses that time-to-live change
  until you accept it with `--accept-change
  module.idp.aws_dynamodb_table.agent_table:ttl-changed`. DynamoDB cannot move a
  table's time-to-live from one attribute to another while it is on, so `apply` also
  refuses until the old setting is off, and the disable needs about an hour to settle
  before the module's setting is accepted. [Step 1a](#1a-turn-off-the-old-agent-jobs-time-to-live)
  turns it off and says how long to wait.
- **Lambda network interfaces can be left behind** after a migration in a private
  network, when the new deployment is deleted or moved. See [Network interfaces the
  new deployment shares with the old one](#network-interfaces-the-new-deployment-shares-with-the-old-one).
- **Some history does not carry over**: discovery jobs, test-set definitions,
  installed features, and the old knowledge base's index (the new knowledge base
  builds its own from the output bucket; see [step 7](#7-verify-the-new-deployment)).

## Backing out

Until step 6 nothing the old deployment uses has changed, apart from the disabled
upload rule and the removed configuration counters, and each phase prints how to undo
its own change.

After step 6 the adopted resources carry the new deployment's settings (key policy,
bucket settings, the tracking table's second index, the pool's new attribute, app
client and domain), and both states record them. To return to the old deployment
before step 8: remove the adopted addresses from the new deployment's state with
`terraform state rm`, so that destroying it leaves them alone; destroy the new
deployment; restore the configuration rows with `fix-config --restore <backup file>
--restore-after-apply --apply`; then run
`terraform apply` in the old deployment's directory, which re-enables the upload rule
and puts back its settings. This route has not been tested, and the schema attribute
the new deployment added to the pool stays, because Cognito cannot remove one.

After step 8, push the old-state backup back first (see step 8). After step 9 there
is nothing to go back to.

## Fallback: side-by-side cutover

If the in-place migration does not fit (an old deployment from another upstream
example the command refuses, for example), deploy the new module beside the old one
and move data and users across. This keeps nothing in place, and every step can be
checked and undone until the last one.

1. **Deploy the new module under a new name**, following [Terraform
   Deployment](./terraform.md), with a `stack_name` no resource of the old deployment
   uses, and stack parameters that match the old deployment's behaviour (processing
   mode, models, log retention, VPC settings, permissions boundary). The module's
   `variables.tf` describes each one. Keep its state in its own backend key.
2. **Copy the configuration.** Upload each configuration profile with
   `idp-cli config-upload --stack-name <new-name> --config-file <file>
   --config-profile <profile>`, validating each file with `idp-cli config-validate`
   first. `idp-cli` cannot read the old deployment's configuration, because it has no
   CloudFormation stack; start from the old deployment's configuration file and
   export later web UI changes from its web UI or configuration table.
3. **Move data.** Copy pending documents, baselines and test sets into the new
   buckets with `aws s3 sync`. Copied results do not appear in the new web UI's
   document list, because the tracking table does not move with them; reprocess the
   documents you need there.
4. **Recreate users.** Passwords cannot be exported from Cognito, so recreate users
   (each gets a temporary password), import them with a Cognito user import job (each
   resets their password at first sign-in), or configure the same external identity
   provider (see [External Identity Provider](./external-idp.md)). Recreate group
   memberships and per-user scopes either way.
5. **Switch over** when the new deployment has processed a representative set of
   documents correctly: point uploaders and integrations at the new input bucket, give
   users the new web UI address, and let the old deployment finish its in-flight
   documents.
6. **Destroy the old deployment** with `terraform destroy` once nothing writes to it,
   after backing up any bucket or table you might still need.

## Related documentation

- [Terraform Deployment](./terraform.md)
- [IDP CLI: `terraform migrate-from-genai-idp-terraform`](./idp-cli.md#terraform-migrate-from-genai-idp-terraform)
- [IDP SDK: Terraform migration](./idp-sdk.md#terraform-migration)
- [Configuration Profiles](./configuration-profiles.md)
- [Role-Based Access Control](./rbac.md)
