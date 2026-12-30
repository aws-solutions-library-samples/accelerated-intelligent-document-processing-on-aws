---
title: "IDP CLI - Command Line Interface for Batch Document Processing"
description: "Command line interface for batch processing and evaluation workflows"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# IDP CLI - Command Line Interface for Batch Document Processing

A command-line tool for batch document processing with the GenAI IDP Accelerator.

## Features

✨ **Batch Processing** - Process multiple documents from CSV/JSON manifests  
📊 **Live Progress Monitoring** - Real-time updates with rich terminal UI  
🔄 **Resume Monitoring** - Stop and resume monitoring without affecting processing  
📁 **Flexible Input** - Support for local files and S3 references  
🔍 **Comprehensive Status** - Track queued, running, completed, and failed documents  
📈 **Batch Analytics** - Success rates, durations, and detailed error reporting  
🎯 **Evaluation Framework** - Validate accuracy against baselines with detailed metrics  
💬 **Agent Chat** - Interactive Agent Companion Chat from the terminal with Analytics, Error Analyzer, and more

Demo:

https://github.com/user-attachments/assets/3d448a74-ba5b-4a4a-96ad-ec03ac0b4d7d



## Table of Contents

- [Installation](#installation)
- [Quick Start](#quick-start)
  - [Machine-readable output](#machine-readable-output)
- [Commands Reference](#commands-reference)
  - [deploy](#deploy)
  - [publish](#publish)
  - [backfill-compliance](#backfill-compliance)
  - [delete](#delete)
  - [bootstrap](#bootstrap)
  - [fit-check](#fit-check)
  - [process](#process--run-inference)
  - [reprocess](#reprocess--rerun-inference)
  - [status](#status)
  - [download-results](#download-results)
  - [use-as-baseline](#use-as-baseline)
  - [list-versions](#list-versions)
  - [document-history](#document-history)
  - [delete-documents](#delete-documents)
  - [generate-manifest](#generate-manifest)
  - [validate-manifest](#validate-manifest)
  - [list-batches](#list-batches)
  - [stop-workflows](#stop-workflows)
  - [load-test](#load-test)
  - [tenancy](#tenancy)
  - [upgrade](#upgrade)
  - [Terraform deployments](#terraform-deployments-1)
  - [terraform migrate-from-genai-idp-terraform](#terraform-migrate-from-genai-idp-terraform)
  - [discover](#discover)
  - [discover-multidoc](#discover-multidoc)
  - [remove-deleted-stack-resources](#remove-deleted-stack-resources)
  - [config-create](#config-create)
  - [config-validate](#config-validate)
  - [config-download](#config-download)
  - [config-upload](#config-upload)
  - [config-list](#config-list)
  - [config-revisions](#config-revisions)
  - [config-activate](#config-activate)
  - [config-delete](#config-delete)
  - [config-routing-export and config-routing-import](#config-routing-export-and-config-routing-import)
  - [config-sync-blueprints](#config-sync-blueprints)
  - [review-queues](#review-queues)
  - [test-result](#test-result)
  - [abort-test-run](#abort-test-run)
  - [clean-test-run-reporting](#clean-test-run-reporting)
  - [test-compare](#test-compare)
  - [mcp credentials](#mcp-credentials)
  - [chat](#chat)
- [Complete Evaluation Workflow](#complete-evaluation-workflow)
  - [Step 1: Deploy Your Stack](#step-1-deploy-your-stack)
  - [Step 2: Initial Processing from Local Directory](#step-2-initial-processing-from-local-directory)
  - [Step 3: Download Extraction Results](#step-3-download-extraction-results)
  - [Step 4: Manual Validation & Baseline Preparation](#step-4-manual-validation--baseline-preparation)
  - [Step 5: Create Manifest with Baseline References](#step-5-create-manifest-with-baseline-references)
  - [Step 6: Process with Evaluation Enabled](#step-6-process-with-evaluation-enabled)
  - [Step 7: Download and Review Evaluation Results](#step-7-download-and-review-evaluation-results)
- [Evaluation Analytics](#evaluation-analytics)
  - [Query Aggregated Results with Athena](#query-aggregated-results-with-athena)
  - [Use Agent Analytics in the Web UI](#use-agent-analytics-in-the-web-ui)
- [Manifest Format Reference](#manifest-format-reference)
- [Advanced Usage](#advanced-usage)
- [Troubleshooting](#troubleshooting)

## Installation

### Prerequisites

- Python 3.12 or higher
- [`uv`](https://docs.astral.sh/uv/) on `PATH`, which `make setup-venv` uses to read the dependency lock
- AWS credentials configured (via AWS CLI or environment variables)
- An active IDP Accelerator CloudFormation stack

### Install from source

```bash
make setup-venv
source .venv/bin/activate
```

### Install with test dependencies

Run this from the repository root. The CLI requires `idp-sdk`, which requires
`idp_common`; both names on public PyPI belong to unrelated parties, so all three
packages go in a single command and all three come from a path. See
[Installing First-Party Packages Safely](dependency-confusion.md).

```bash
pip install -e lib/idp_common_pkg -e lib/idp_sdk -e "lib/idp_cli_pkg[test]"
```

## Makefile Shortcuts

The root `Makefile` provides convenience wrappers for the most common `idp-cli` commands. These use the project's `.venv` Python automatically — no need to `source .venv/bin/activate` first.

```bash
# Publish artifacts to S3
make publish REGION=us-east-1
make publish REGION=us-east-1 BUCKET_BASENAME=my-artifacts PREFIX=v1
make publish REGION=us-gov-west-1 HEADLESS=1

# Deploy / update a stack (--wait is the default)
make deploy STACK_NAME=my-idp ADMIN_EMAIL=me@example.com
make deploy STACK_NAME=my-idp-dev ADMIN_EMAIL=me@example.com FROM_CODE=1
make deploy STACK_NAME=my-idp CUSTOM_CONFIG=./my-config.yaml
make deploy STACK_NAME=my-idp TAGS="Owner=docs-team,Environment=prod"

# Delete a stack
make delete-stack STACK_NAME=test-stack FORCE=1 FORCE_DELETE_ALL=1
```

**First-class Make variables** (common flags):

| Variable | Target(s) | Maps to CLI flag |
|---|---|---|
| `REGION` | publish, deploy, delete-stack | `--region` |
| `STACK_NAME` | deploy, delete-stack | `--stack-name` |
| `ADMIN_EMAIL` | deploy | `--admin-email` |
| `FROM_CODE=1` | deploy | `--from-code .` |
| `HEADLESS=1` | publish, deploy | `--headless` |
| `PUBLIC=1` | publish | `--public` |
| `BUCKET_BASENAME` | publish | `--bucket-basename` |
| `PREFIX` | publish | `--prefix` |
| `CUSTOM_CONFIG` | deploy | `--custom-config` |
| `TAGS` | deploy | `--tags` |
| `TEMPLATE_URL` | deploy | `--template-url` |
| `TEMPLATE_FILE` | deploy | `--template-file` |
| `NO_WAIT=1` | deploy, delete-stack | omits `--wait` |
| `FORCE=1` | delete-stack | `--force` |
| `EMPTY_BUCKETS=1` | delete-stack | `--empty-buckets` |
| `FORCE_DELETE_ALL=1` | delete-stack | `--force-delete-all` |

**Uncommon flags** — pass anything else via `EXTRA_ARGS`:

```bash
make deploy STACK_NAME=my-idp EXTRA_ARGS="--role-arn arn:aws:iam::123:role/Foo --no-rollback"
make publish REGION=us-east-1 EXTRA_ARGS="--clean-build --verbose"
```

Run `make help` to see all available targets, or `idp-cli <command> --help` for the full option reference.

---

## Quick Start

### Global Options

The CLI supports an optional `--profile` parameter to specify which AWS credentials profile to use:

```bash
idp-cli --profile my-profile <command> [options]
```

- Can be placed anywhere in the command, before a `--` if the command has one
- Accepts both `--profile NAME` and `--profile=NAME`
- May be repeated with the same name; two different names on one command line
  are refused, as is a `--profile` with no name, because the profile chooses
  the AWS account and running under another one without saying so is worse
  than not running
- Only affects that specific command execution
- Applies to every AWS SDK call, and to the AWS CLI, SAM and Terraform
  processes a command starts (it sets both `AWS_PROFILE` and
  `AWS_DEFAULT_PROFILE` for the run)
- If not specified, uses default AWS credentials

**Examples:**
```bash
# Profile before command
idp-cli --profile production deploy --stack-name my-stack ...

# Profile after command
idp-cli deploy --profile production --stack-name my-stack ...

# Profile at the end
idp-cli deploy --stack-name my-stack --profile production ...

# The same, with an equals sign
idp-cli deploy --stack-name my-stack --profile=production ...
```

#### Region and its precedence

`--region` is a **per-command** option, not a global one, so it goes after the
subcommand:

```bash
idp-cli config-upload --stack-name my-stack --config-file ./config.yaml \
    --config-profile v2 --region eu-west-1
```

The resolution order is:

1. `--region` on the subcommand, if given.
2. Otherwise boto3's own chain: `AWS_DEFAULT_REGION`, then the `region`
   configured for the selected `--profile` (or `AWS_PROFILE`). boto3 does not
   read `AWS_REGION`, and it does not take the Region from EC2 instance metadata.
3. Otherwise `AWS_REGION`, for a shell that sets only that variable, as many
   environments and other AWS SDKs do. This step applies to the commands that
   work out the Region before calling AWS and pass it on: the configuration
   commands that read a stack, `test-result`, `test-compare`, `abort-test-run`,
   `clean-test-run-reporting`,
   `discover-multidoc`, `deploy` (including the upload of a local
   `--custom-config` and the `--terraform --from-code` build), `publish`, and
   `reprocess` (and its deprecated alias `rerun-inference`). Other commands rely on boto3
   alone, so in such a shell they need `--region` or `AWS_DEFAULT_REGION`.

No command substitutes a hardcoded Region. A command run with no `--region` and
no Region resolvable from the environment fails rather than guessing: the Test
Studio commands, `discover-multidoc`, `deploy`, `publish` and `rerun-inference`
say the Region could not be determined (`publish` says a Region is required), and
the others fail with boto3's `NoRegionError` ("You must specify
a region"). `remove-deleted-stack-resources` is the exception: it sweeps several
Regions, and its `--region` defaults to `us-west-2`.

`--region` applies to every AWS call a command makes, not only to the
CloudFormation lookup that resolves a resource's name. That distinction is the
whole point: a stack's `ConfigurationTable` physical id is not region-qualified, so
a command that looked the name up in one region and then read or wrote it in
another would hit a *different stack's* table on a multi-region account — and
report success. It therefore covers

- the DynamoDB read and write of the Configuration Table,
- the S3 write of configuration revision history,
- the document classes `config-sync-blueprints` derives from a BDA project, and the BDA
  project calls themselves,
- the schema and rules that `discover` and `discover-multidoc` write back,
- the model-limits read on `config-upload`'s validation path, which would
  otherwise fall back silently to the on-disk defaults and could reject a
  configuration that is legitimately above a default cap.

A whole-tree check (`scripts/tests/test_config_region_threading.py`) asserts that
no code outside a Lambda builds a configuration client without a region, so a new
command cannot reintroduce the gap.

The configuration commands that read a stack (`config-download`, `config-upload`,
`config-activate` and the rest) also set both `AWS_REGION` and
`AWS_DEFAULT_REGION` to the Region the stack was found in, for the rest of the
command. A model setting the configuration leaves out resolves to that Region's
inference profile (see [EU Region Model Support](eu-region-model-support.md)), and
that lookup reads `AWS_REGION` first, so a shell whose `AWS_REGION` names another
Region would otherwise get that Region's profiles, such as `us.` ids in a file
downloaded from an EU stack.

Three commands take no `--region` because they make no AWS calls at all:
`config-create`, `config-validate` and `validate-manifest`.

#### Printed commands name the same deployment

Every `idp-cli` command the CLI composes for you to run next (a "Next steps" line,
the command that resumes a watch, the remedy it prints beside an error) names the same
`--stack-name` and, when the command was given them, the same `--region` and
`--profile`. A stack name alone does not say which deployment it is: pasted
without them, the command reads the stack of that name in the default Region and
account. A command that works out its Region before calling AWS, such as
`deploy`, names the Region it found. An error message that comes from the SDK and
is printed as it is (such as a refused blueprint sync's pointer to
`idp-cli config-list`) can still name a command without them; add the same
`--stack-name`, `--region` and `--profile` when you run it.

```bash
idp-cli config-activate --stack-name my-stack --config-profile v3 --region eu-west-1
# ✗ Failed to activate configuration profile 'v3': ... does not exist
# Use 'idp-cli config-list --stack-name my-stack --region eu-west-1' to see available versions
```

### How idp-cli finds a deployment

`--stack-name` names a deployment, whether CloudFormation or Terraform deployed it.
The commands that work on documents (`process`, `status`, `download-results`,
`stop-workflows` and `load-test` among them, and every SDK call that goes through
`IDPClient.stack.get_resources`) find the deployment's buckets, queue, tables, state machine and lookup function in
one of two places, and use exactly one of them for each command:

1. **Parameter Store**, under `/idp/<stack-name>/`. A deployment of 0.7.1 or later
   with the Feature Platform enabled (the default) publishes every value these
   commands need there, from its CloudFormation template and its Terraform module
   alike, and says so by publishing `/idp/<stack-name>/ContractVersion` `1` and
   `ContractRevision` `2` or later. The read needs `ssm:GetParameters` on
   `arn:<partition>:ssm:<region>:<account>:parameter/idp/<stack-name>/*` and no
   CloudFormation permission, so it works for a Terraform deployment without its
   label stack (`--terraform-no-label`) and for a caller denied
   `cloudformation:DescribeStacks`.
2. **CloudFormation**, the stack's outputs (`cloudformation:DescribeStacks`) and
   resources (`cloudformation:ListStackResources`), for every other deployment: one
   deployed before 0.7.1, one with `EnableFeaturePlatform=false`, a
   `--headless` one (which has no Feature Platform), and any whose values cannot be
   read or are incomplete. This is how every deployment was found before, so a
   deployment of an earlier release keeps working with this `idp-cli` as it did.

The values are never mixed: if a deployment publishes revision 2 but one of the
values is missing, or the read is refused, the command uses CloudFormation for all
of them, and logs a warning naming what was missing. Each command logs which
source it used (`Resolved <stack-name> through its Parameter Store contract`, or
`through CloudFormation`).

Before a command runs it also checks the stack's status when it may read it (an
operation does not run against a stack in `ROLLBACK_COMPLETE`, for example). When
`DescribeStacks` is denied, or there is no stack of that name (a Terraform
deployment without a label), the published values are what say the deployment
exists.

The commands that find a table, a function, a stack parameter or an API resolver
output by its name in the stack tree read the same contract first, and fall back to
CloudFormation the same way, whole, per lookup: the `config-*` commands and
`attributes` (the configuration table and bucket, which every release from 0.7.0
publishes), and, on a deployment that publishes `ContractRevision` `3` or later,
`process --test-set` and Test Studio's `test-*` commands (the test runner and
resolver functions), `reprocess` and the review queue commands, `chat` (its
tables and the reporting database), and the tenancy commands (the tables, buckets,
user pool and web API, and the stack parameters `TenantIsolationMode`,
`TenantGrantSource` and `AllowedSignUpEmailDomain`). `chat` also reads the stack
parameter `DataRetentionInDays`, the period it keeps the conversation memory it
writes, from a deployment that publishes `ContractRevision` `7` or later; from an
earlier one it reads the stack's parameters with `cloudformation:DescribeStacks`,
and where neither answers it keeps the memory for the template's default of 365
days and logs a warning saying why. A Terraform deployment's
contract also says Terraform deployed it, so the stack-status check above is
skipped there: a label stack's status says nothing about the deployment.

Some commands still need `cloudformation:` access on any deployment, because what
they do is CloudFormation work or reads values no contract carries: `deploy`,
`delete` and `upgrade`, which work on the stack itself; `tenancy deploy-policies`,
which deploys the access points as a CloudFormation stack of their own; and the MCP
commands, which read a function in the stack by logical id that the contract does
not publish.

### Machine-readable output

Every payload the CLI writes to stdout for a program to read is written verbatim:
no colour, no syntax highlighting, and no wrapping to the terminal width. On the
commands below, stdout carries **only** that payload — progress and status lines
go to stderr — so piping and redirecting are safe:

| Command | Payload on stdout |
|---|---|
| `config-revisions --json` | JSON revision history |
| `status --format json` | JSON status document |
| `config-download` without `--output` | configuration YAML |
| `config-create` without `--output` | configuration-template YAML |
| `bootstrap` without `--stack-name` | the authored JSON schema |

```bash
# Parse JSON directly
idp-cli config-revisions --stack-name my-stack --config-profile lending --json \
    | jq -r '.revisions[] | select(.published) | .revision'

# Redirect YAML straight to a file
idp-cli config-download --stack-name my-stack > config.yaml

# Progress is on stderr, so discard it without touching the payload
idp-cli status --stack-name my-stack --batch-id batch-123 --format json 2>/dev/null \
    | jq '.exit_code'
```

`discover` and `discover-multidoc` are the exception. Their schemas are written
unrendered too, but they print a `Discovered schemas:` heading and per-document
progress to stdout alongside them, so **use `-o` / `--output`** to capture a
schema from those two rather than redirecting stdout:

```bash
idp-cli discover-multidoc --dir ./samples/ -o ./schemas/
```

Human-facing output — tables, progress, status lines — is still styled when
stdout is a terminal, and Rich disables the styling itself when it is not. Before
v0.6.9 these payloads were rendered the same way as that human output, so
`--json` carried ANSI escape codes and a long line of downloaded YAML was folded
to the console width ([#905](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/905)).

### Deploy a stack and process documents in 3 commands:

```bash
# 1. Deploy stack (10-15 minutes)
idp-cli deploy \
    --stack-name my-idp-stack \
    --admin-email your.email@example.com \
    --wait

# 2. Process documents from a local directory
idp-cli process \
    --stack-name my-idp-stack \
    --dir ./my-documents/ \
    --monitor

# 3. Download results
idp-cli download-results \
    --stack-name my-idp-stack \
    --batch-id <batch-id-from-step-2> \
    --output-dir ./results/
```

**That's it!** Your documents are processed with OCR, classification, extraction, assessment, and summarization.

For evaluation workflows with accuracy metrics, see the [Complete Evaluation Workflow](#complete-evaluation-workflow) section.

---

## Commands Reference

> **Flag naming:** the named configuration entity is a **Configuration Profile**,
> selected with `--config-profile`. The former name, `--config-version`, is kept
> as an accepted alias so existing scripts keep working — both spellings set the
> same value, and there is no plan to remove the old one. New scripts should use
> `--config-profile`. `--config-revision` is unrelated: it selects a *revision
> within* a profile. See [configuration-profiles.md](configuration-profiles.md#terminology-which-word-means-what).

> **Comma-separated options:** every option documented below as comma-separated
> (`--document-ids`, `--test-run-ids`, `--file-types`, `--check-stack-regions`,
> `--features`, `--tags`) **drops blank segments**, so a trailing or doubled comma
> is harmless — `--document-ids "a,b,"` names two documents, not three. All but
> `--features` parse through one shared helper; `--features` is parsed by the SDK's
> `config.create`, by the same rule.
>
> For all of them **except `--tags`**, a value containing **no** non-blank segment is
> **refused** with exit 1 rather than treated as one value that is the empty string.
> That matters most for a list a script built from a variable that turned out to be
> empty: `--document-ids ""` used to ask about a document whose S3 object key was `""`,
> and `--document-ids ","` used to announce "Selected 2 document(s) for deletion".
> `--tags ","` is **not** refused — it sets no tags and proceeds, which is exactly what
> omitting `--tags` does, so there is no wrong action for a refusal to prevent.

### `deploy`

Deploy or update an IDP CloudFormation stack.

**Usage:**
```bash
idp-cli deploy [OPTIONS]
```

**Required for New Stacks:**
- `--stack-name`: CloudFormation stack name
- `--admin-email`: Admin user email

**Optional Parameters:**
- `--from-code`: Deploy from local code by building and publishing artifacts (path to project root). With `--terraform`, it also publishes the Terraform module from that checkout and deploys it
- `--third-party-sources` / `--no-third-party-sources`: With `--from-code`, check the images and publish their third-party sources (default) or skip that step, as `idp-cli publish` does ([Third-party sources](./deployment.md#third-party-sources)). `--no-third-party-sources` suits a development deploy, which then does not depend on the sources' upstreams being reachable
- `--template-url`: URL to CloudFormation template in S3 (optional, auto-selected based on region)
- `--template-file`: Local path to a pre-built CloudFormation template (from a previous `publish`)
- `--custom-config`: Path to local config file or S3 URI
- `--max-concurrent`: Maximum concurrent workflows (default: 100)
- `--log-level`: Logging level (`DEBUG`, `INFO`, `WARN`, `ERROR`). No CLI default: omit it to take the template default (`WARN`) on a new stack, or to keep an existing stack's current value on an update. `INFO` and `DEBUG` can write presigned URLs, document contents and PII to CloudWatch — see [Monitoring](./monitoring.md#loglevel--what-warn-turns-off)
- `--enable-hitl`: **Deprecated and refused if `true`.** HITL is a configuration
  setting rather than a stack parameter (the `EnableHITL` parameter was removed in
  v0.4.11) — it is the **Review Routing** switch in the Web UI under
  **Configuration → Processing Settings → Review Routing (Optional)**, or
  `hitl.enabled` in the config YAML passed to `--custom-config`. A new stack turns
  it on (see [The Review Routing switch](./review-routing.md#the-review-routing-switch)).
  The flag is
  still accepted as `false` so existing scripts keep working.
- `--parameters`: Additional CloudFormation parameters as `key=value,key2=value2`. A
  new pair starts at a comma or whitespace followed by `key=` (so a space-separated
  list, as `aws cloudformation deploy --parameter-overrides` takes, also works), and
  everything up to the next pair is one value — so a value may itself contain commas
  (`SubnetIds=subnet-a,subnet-b`) and `=` signs (a metadata URL with a query string,
  a base64 value). Whitespace around the `=` is ignored. Two things it cannot read as
  a pair are printed back to you rather than passing unremarked: text before the first
  pair, which is named and not submitted, and a value that looks like it swallowed a
  pair — a key holding a character CloudFormation does not allow, or pairs separated
  with `;`, `|` or a stray backslash — which is named together with the parameter it
  landed in, since a value may contain commas and so cannot be split back apart. The
  reason for the noise is that a parameter which never reached CloudFormation is
  indistinguishable afterwards from one deliberately left at its default. Pairs
  separated with `&` or `?` are the one case read silently as a value, because that is
  exactly what a query string looks like.
- `--ecr-repository <uri>`: Use an Amazon ECR repository you own, in the stack's Region, for the stack's container images instead of the repository the stack creates. It sets the `ExternalImageRepositoryUri` parameter. The URI is `<account>.dkr.ecr.<region>.<domain>/<name>` with no tag or digest, on the standard ECR host (not the FIPS or dual-stack one), and is checked before anything is built or deployed. Fill the repository first with `idp-cli publish --ecr-repository`. The stack then creates no repository and checks, at deployment, that every image of the release is in yours, failing with the missing ones named. The repository policy must let this account's Lambda functions pull, and for a repository in another account must let this account call `ecr:DescribeImages` and `ecr:ListImages`. Do not name another stack's own image repository: that stack deletes the images of its older releases from it. An empty value switches an existing stack back to a repository of its own. Not available with `--terraform`
- `--tags`: Stack tags as `key=value,key2=value2`. CloudFormation applies these to the stack and propagates them to all taggable resources and nested stacks — useful for governance/ownership (e.g. `Owner`, `Team`, `Environment`). See [Resource tagging](#resource-tagging) below.
- `--wait`: Wait for stack operation to complete
- `--no-rollback`: Disable rollback on stack creation failure
- `--region`: AWS region (optional, auto-detected)
- `--role-arn`: CloudFormation service role ARN (optional)
- `--headless`: Deploy a **headless (no-UI) stack** — removes CloudFront, the UI REST API (the `APIRESOLVERSTACK` nested stack holding the API Gateway REST API, its dispatcher, and the UI-only resolver Lambdas), Cognito, WAF, agents, HITL, and Test Studio. Required for GovCloud; also valid in Commercial regions for API-only / pipeline integrations. See [Headless Deployment](./headless-deployment.md).
- `--govcloud`: Deploy the **GovCloud template variant** — keeps the full Web UI but removes every `AWS::CloudFront::*` resource (CloudFront does not exist in GovCloud) and forces API Gateway UI hosting. Mutually exclusive with `--headless`. If the GovCloud template cannot be produced, the deploy is **refused** rather than falling back to the commercial template: that template's CloudFront resources cannot exist in a GovCloud partition, so deploying it fails part-way through CREATE on a resource that looks unrelated to the flag. The error names the template that is missing (`.aws-sam/idp-govcloud.yaml`) and the `idp-cli publish --govcloud` command that produces it. See [GovCloud Deployment](./govcloud-deployment.md).
- `--bucket-basename`: S3 bucket basename for build artifacts (used with `--from-code`; region is appended automatically)
- `--prefix`: S3 key prefix for build artifacts (default: `idp-cli`, used with `--from-code`)
- `--public`: Make published S3 artifacts publicly readable (used with `--from-code`)
- `--build-max-workers`: Maximum concurrent build workers (used with `--from-code`)
- `--clean-build`: Force full rebuild by deleting checksum files (used with `--from-code`)
- `--no-validate-template`: Skip CloudFormation template validation
- `--terraform` (experimental): Deploy with Terraform instead of CloudFormation. See [Terraform deployments](#terraform-deployments) below and the [Terraform Deployment](./terraform.md) guide.
- `--terraform-module-url`: Terraform module source URL (used with `--terraform`; default: the latest published module for the region; not with `--from-code`, which publishes its own)
- `--terraform-module-version`: Deploy that published version of the Terraform module instead of the latest, looked up in the region's versions index (used with `--terraform`; not with `--terraform-module-url` or `--from-code`). See [Pinning a version](./terraform.md#pinning-a-version)
- `--terraform-dir`: Directory for the generated root configuration and local state (used with `--terraform`; default: `./idp-terraform/<stack-name>`)
- `--terraform-bin`: `terraform` or `tofu` (used with `--terraform`)
- `--terraform-assume-role-arn`: IAM role both Terraform providers assume (used with `--terraform`; refused without it)
- `--terraform-allow-replace-stateful`: Apply a plan that deletes or replaces a resource holding data or one CloudFormation would retain, losing that data; without it such a plan is refused and nothing is applied (used with `--terraform`; `--terraform-allow-replace-retained` is the earlier name)
- `--terraform-state`: `s3` keeps the Terraform state in an encrypted, versioned S3 bucket `idp-tf-<stack-name>-<account>-<region>` that the CLI creates if missing (and never deletes), locked with the DynamoDB table `idp-tf-lock-<stack-name>`; on a directory that holds a local `terraform.tfstate` it first moves that state into the bucket (`terraform init -migrate-state`), refusing if the bucket already holds a state for the name. `local` keeps it in `terraform.tfstate` in `--terraform-dir`. Without the option a new directory gets `s3` and a directory a deploy already used keeps its backend, so an existing local-state deployment stays local until deployed once with `--terraform-state s3`. Used with `--terraform`; refused without it. See [Keeping the state in S3](./terraform.md#keeping-the-state-in-s3)
- `--terraform-plan-only`: plan and check the deploy, write the plan as text to `idp-cli-plan.txt` in `--terraform-dir`, print its counts and stop; nothing is applied, the state is put back as it was, and no AWS resource is created, so a directory whose S3 state bucket or lock table does not exist yet is refused. `idp-cli-plan.txt` stays in the directory until you delete it and names the resources the plan touches and their attribute values; delete it once you have read it. Used with `--terraform`. See [Checking an upgrade before it runs](./terraform.md#checking-an-upgrade-before-it-runs)
- `--allow-stale-extensions`: Update even when an installed extension that reads a host value the update changes cannot be applied again afterwards; the extensions and values left stale are printed. Without it such an update is refused and nothing is changed. See [When a host update changes a host value](./feature-platform-developer-guide.md#when-a-host-update-changes-a-host-value)

**Note:** `--from-code`, `--template-url`, and `--template-file` are mutually exclusive. Use `--from-code` for development/testing from local source, `--template-url` for production deployments from a pre-published template, and `--template-file` to deploy a locally-built template.

**Headless mode:**

- `--headless` can be combined with `--from-code .` (builds both variants and deploys the headless one) or used standalone against a pre-published template (the CLI downloads, transforms to headless, uploads to `idp-accelerator-artifacts-<account>-<region>` in your account, and deploys). `--govcloud` without `--from-code` works the same way, in the regions that have a pre-published template. That bucket is the one `idp-cli publish` uses; if it does not exist yet, the deploy creates it the same way publish does (versioned, with the `EnforceSSLOnly` policy), and if a bucket of that name exists but belongs to another account, the deploy stops before uploading. This path always uses that default bucket name; `--bucket-basename` applies only with `--from-code`.
- When `--headless` or `--govcloud` is used without `--from-code`, the region **must** have a pre-published `idp-main.yaml`. If no template is published for your region, add `--from-code .`. For GovCloud deployments, use the supported region, `us-gov-west-1`.
- The transform reads the template's `Metadata.IdpTransformFormat` and refuses a template that declares a format this `idp-cli` does not read, or none, before writing anything (with `--from-code` the template is the checkout's own, so the check always passes): a template from a later release stops with `Upgrade idp-cli to the release of the template`. Use the `idp-cli` of the release you deploy; one from v0.6.18 or earlier transforms a v0.7.0 template into one CloudFormation refuses (see [v0.6.18 → v0.7.0 Migration](./migration-v0618-to-v070.md#headless-and-govcloud-deployments-with-an-older-idp-cli)).
- GovCloud regions are auto-detected and receive GovCloud-appropriate configuration defaults (ARN partition fixes, GovCloud Bedrock models, `lending-package-sample-govcloud` configuration preset).
- See the [Headless Deployment Guide](./headless-deployment.md) and [GovCloud Deployment Guide](./govcloud-deployment.md) for details.

**Auto-Monitoring for In-Progress Operations:**

If you run `deploy` on a stack that already has an operation in progress (CREATE, UPDATE, ROLLBACK), the command automatically switches to monitoring mode instead of failing. This is useful if you forgot to use `--wait` on the initial deploy - simply run the same command again to monitor progress:

```bash
# First run without --wait starts the deployment
$ idp-cli deploy --stack-name my-stack --admin-email user@example.com
✓ Stack CREATE initiated successfully!

# Second run - automatically monitors the in-progress operation
$ idp-cli deploy --stack-name my-stack
Stack 'my-stack' has an operation in progress
Current status: CREATE_IN_PROGRESS

Switching to monitoring mode...

[Live progress display...]

✓ Stack CREATE completed successfully!
```

Supported in-progress states: `CREATE_IN_PROGRESS`, `UPDATE_IN_PROGRESS`, `DELETE_IN_PROGRESS`, `ROLLBACK_IN_PROGRESS`, `UPDATE_ROLLBACK_IN_PROGRESS`, and cleanup states.

**Examples:**

```bash
# Create new stack
idp-cli deploy \
    --stack-name my-idp \
    --admin-email user@example.com \
    --wait

# Update with custom config
idp-cli deploy \
    --stack-name my-idp \
    --custom-config ./updated-config.yaml \
    --wait

# Update parameters
idp-cli deploy \
    --stack-name my-idp \
    --max-concurrent 200 \
    --log-level DEBUG \
    --wait

# Deploy with governance/ownership tags (propagated to all resources)
idp-cli deploy \
    --stack-name my-idp \
    --admin-email user@example.com \
    --tags "Owner=docs-team,Team=idp,Environment=prod" \
    --wait

# Deploy with custom template URL (for regions not auto-supported)
idp-cli deploy \
    --stack-name my-idp \
    --admin-email user@example.com \
    --template-url https://s3.eu-west-1.amazonaws.com/my-bucket/idp-main.yaml \
    --region eu-west-1 \
    --wait

# Deploy with CloudFormation service role and permissions boundary.
# If you use the example service role from iam-roles/cloudformation-management/,
# the stack name must start with its ManagedStackNamePrefix (default `idp`) and
# PermissionsBoundaryArn must match the boundary that role requires — role
# creation is denied otherwise. Both values are stack outputs of that role.
idp-cli deploy \
    --stack-name idp-demo \
    --admin-email user@example.com \
    --role-arn arn:aws:iam::123456789012:role/idp-service-role-CFServiceRole \
    --parameters "PermissionsBoundaryArn=arn:aws:iam::123456789012:policy/MyPermissionsBoundary" \
    --wait

# Deploy from local source code (for development/testing)
idp-cli deploy \
    --stack-name my-idp-dev \
    --from-code . \
    --admin-email user@example.com \
    --wait

# Update existing stack from local code changes
idp-cli deploy \
    --stack-name my-idp-dev \
    --from-code . \
    --wait

# Deploy with rollback disabled (useful for debugging failed deployments)
idp-cli deploy \
    --stack-name my-idp \
    --admin-email user@example.com \
    --no-rollback \
    --wait

# Deploy a HEADLESS stack in a commercial region (no UI — API-only)
# The CLI downloads the published template, transforms it to headless,
# uploads it to your account's artifacts bucket (created if needed), and deploys.
idp-cli deploy \
    --stack-name my-idp-headless \
    --region us-east-1 \
    --headless \
    --wait

# Deploy a HEADLESS stack from local source (development iteration)
idp-cli deploy \
    --stack-name my-idp-headless-dev \
    --region us-east-1 \
    --from-code . \
    --headless \
    --wait

# Deploy to GovCloud WITH the full Web UI (--govcloud; --from-code is required)
idp-cli deploy \
    --stack-name my-idp-govcloud \
    --region us-gov-west-1 \
    --from-code . \
    --govcloud \
    --admin-email user@example.com \
    --wait

# Deploy to GovCloud headless (no UI; --from-code is required)
idp-cli deploy \
    --stack-name my-idp-govcloud \
    --region us-gov-west-1 \
    --from-code . \
    --headless \
    --wait
```

> **Headless?** See the [Headless Deployment Guide](./headless-deployment.md) for when to use it (not just GovCloud — also API-only / pipeline integrations in Commercial regions) and the [GovCloud Deployment Guide](./govcloud-deployment.md) for GovCloud-specific considerations.

#### Resource tagging

`--tags "key=value,key2=value2"` applies **CloudFormation stack-level tags**. CloudFormation adds them to the stack and automatically propagates them to all taggable resources it creates — including the nested stacks (pattern, API resolvers, KB, discovery, feature platform) and their resources — so you tag the whole deployment in one place.

Notes and caveats:

- **Format:** comma-separated `key=value` pairs. Tag keys may contain spaces and the characters `. : / + - _` (a value may itself contain `=`; only the first `=` splits key from value). Commas inside a tag value are not supported.
- **Update behavior:** re-running `deploy` with `--tags` **replaces** the stack's entire tag set with what you pass. Omitting `--tags` on an update **preserves** the existing tags (unlike a bare AWS API call, which would clear them).
- **Not every resource type accepts propagated tags.** CloudFormation propagation is best-effort — a small number of resource types (e.g. some Cognito, CloudFront, and custom resources) do not receive stack tags. This is an AWS platform limitation, not a configuration option.
- **With `--terraform`:** the Terraform module applies the tags to every taggable resource the same way; omitting `--tags` keeps the tags of the previous deploy from the same `--terraform-dir`. See [Tagging the deployment](terraform.md#tagging-the-deployment).
- **Cost allocation:** to use these tags in AWS Cost Explorer / cost allocation reports you must additionally activate them as *cost allocation tags* in the Billing console (a one-time, account-level step); this CLI option does not do that for you.

```bash
idp-cli deploy \
    --stack-name my-idp \
    --admin-email user@example.com \
    --tags "Owner=docs-team,Team=idp,Environment=prod" \
    --wait
```

#### Updating an existing stack

`deploy` on a stack that exists first runs the upgrade pre-flight that [`upgrade check`](#upgrade) prints, against the template it is about to deploy, and submits nothing when the pre-flight refuses: a stack in a state an update cannot start from, a deployed release older than 0.5.16, a table whose live indexes differ from the new template's by more than one (a stack on 0.6.13 or earlier, which must update to 0.6.16 first), another stack importing an export the new template changes, a function still carrying the upgrade shim, or a previous-release function that cannot carry it. A pre-flight that cannot run (no permission, a template it cannot read) is printed as a warning and the update goes ahead, because the template checks the export and image repository conditions at its first step; it does not check the index count, so without `dynamodb:DescribeTable` an update from 0.6.13 or earlier is not refused in advance and fails at `TrackingTable`. After an upgrade that replaced the previous release's zip functions, with `--wait`, it reports whether any function still carries the shim. On a stack with installed extensions it also runs the host-value pre-flight of `upgrade check`, refuses the update when an extension reading a value the update changes cannot be applied again afterwards (including when `--wait` is not given, since it then cannot re-apply anything), and with `--wait` applies each affected extension again after the update and reports each result. `--allow-stale-extensions` updates anyway and prints which extensions and values stay stale. `deploy --terraform` does the same from its saved plan. See [Upgrading from a release whose functions were zip files](./deployment.md#upgrading-from-a-release-whose-functions-were-zip-files).

#### Terraform deployments

`deploy --terraform` deploys the experimental Terraform module instead of a CloudFormation stack. Its options, and how it writes and reuses the Terraform directory, are under [Terraform deployments](#terraform-deployments-1) below; parameters, the label stack and upgrading are in the [Terraform Deployment](./terraform.md) guide.

---

### `publish`

Build IDP CloudFormation artifacts locally and publish them to S3. Produces a `template_url` and a 1-click CloudFormation launch URL. Optionally also produces a **headless** (no-UI) template variant.

Use `publish` when you want to build and stage artifacts without deploying immediately — for example, to share the template with other accounts, keep a known-good build, or run a separate deploy step later.

**Usage:**
```bash
idp-cli publish [OPTIONS]
```

**Options:**
- `--source-dir` (default: `.`): Path to the IDP project root directory
- `--region` (required): AWS region where artifacts will be uploaded and deployed
- `--bucket-basename`: S3 bucket basename for artifacts (region is appended automatically; auto-generated if not provided). Without it, publish uses `idp-accelerator-artifacts-<account>-<region>`, and an existing bucket of that name is used only if your account owns it: every request publish makes to it, and the `sam package` and `aws s3 sync` runs that upload to it, are preceded by a check that it does. If a bucket of that name belongs to another account, publish stops with an error naming the bucket and uploads nothing. A bucket whose name is not this account's default artifacts bucket is used as given
- `--prefix`: S3 key prefix for artifacts (default: `idp-cli`)
- `--headless`: Also generate a **headless (no-UI) template variant**. For commercial regions this produces `idp-main.yaml` **and** `idp-headless.yaml`; for GovCloud (`us-gov-*`) the headless template is additionally updated with GovCloud configuration defaults (ARN partition, GovCloud Bedrock models, `lending-package-sample-govcloud` preset).
- `--govcloud`: Also generate the **GovCloud template variant** — the full Web UI with every `AWS::CloudFront::*` resource removed and API Gateway UI hosting forced. Writes `.aws-sam/idp-govcloud.yaml` beside `idp-main.yaml` and uploads it as `idp-govcloud.yaml`. The transform is linted against a GovCloud region, so an unsupported resource type that survived it fails the publish with the `cfn-lint` finding rather than at deploy time. Deploy the result with `idp-cli deploy --template-file .aws-sam/idp-govcloud.yaml`, or build and deploy in one step with `idp-cli deploy --from-code . --govcloud`.
- `--public`: Make S3 artifacts publicly readable (for shared deployments)
- `--terraform` (experimental): After the CloudFormation publish, also generate the Terraform module from the published main template and upload it beside the templates: `<prefix>/<version>/terraform/idp-terraform-<version>.zip`, its `.zip.sha256` checksum, an entry in the versions index `<prefix>/terraform/idp-terraform-versions.json`, and `<prefix>/terraform/idp-terraform-latest.json` (`{"version", "moduleUrl", "sha256"}`). A release version (`X.Y.Z`) whose index entry or existing zip has a different checksum is refused before any module object is written (the CloudFormation templates are already published by then); a pre-release version is replaced. The command prints the module source URL, an HTTPS S3 URL ending `.zip` that Terraform accepts as a module `source`. See [Terraform Deployment](./terraform.md#getting-the-module). It runs the translator in `terraform/translator` of the source checkout, which needs the SDK's `terraform` extra (`pip install -e "lib/idp_sdk[terraform]"`; `make setup` installs it).
- `--ecr-repository <uri>`: Push every container image the publish builds to an Amazon ECR repository you own, given as `<account>.dkr.ecr.<region>.amazonaws.com/<name>`, instead of uploading the image layout to the artifacts bucket. Only `images.json` and the image manifests go to `<prefix>/<version>/images/` then, because they are all a stack needs to check its images, so deploy a stack from this publish with `idp-cli deploy --ecr-repository <the same URI>`: without it, the stack has no image blobs to copy and fails at its `ImageBootstrap` resource. The push runs right after the images are built and before any template is uploaded, so a failed push fails the publish with no template published, and the error names the call, the repository and the remedy. The option is refused before anything is built when the templates declare no function image in the digest form (`ImageUri: ${ImageRepositoryUri}@<IMAGE_DIGEST:<key>>`), because the publish would then build no image to push. The repository must be in `--region` (Lambda pulls images only from its own Region), and a URI with a tag or digest is refused. The push is byte-preserving: it uses ECR's layer-upload API and stores each manifest verbatim, so every image keeps the digest the published templates pin, and it needs only the `ecr.api` endpoint, not Docker. Blobs already in the repository are skipped, so pushing the same build twice uploads nothing. Each image is tagged `sha256-<hex of its digest>`, a tag that never moves, so the repository can use `IMMUTABLE` tags (recommended); nothing is ever deleted from it. The caller needs `ecr:BatchCheckLayerAvailability`, `ecr:InitiateLayerUpload`, `ecr:UploadLayerPart`, `ecr:CompleteLayerUpload`, `ecr:PutImage`, `ecr:ListImages` and `ecr:DescribeImages` on the repository. No KMS permission is needed to push to a repository encrypted with a KMS key; a key that is disabled, or whose policy does not let ECR use it, fails the push with an error that names KMS. The stack's side (the repository policy Lambda needs) is under `deploy --ecr-repository`
- `--python-index-url <url>`, `--python-extra-index-url <url>` (repeatable), `--npm-registry <url>`, `--node-mirror <url>`, `--maven-mirror-url <url>`: Package and download mirrors for every tool the publish runs, the container image build included. Each defaults from its standard environment variable (`UV_INDEX_URL` or `PIP_INDEX_URL`, `npm_config_registry`, `NODE_MIRROR`, `MAVEN_MIRROR_URL`, and the others listed in [Dependency Mirroring](./dependency-mirroring.md#publish-flags-for-mirrors-and-registries))
- `--lambda-python-base-image <ref>`, `--lambda-java-base-image <ref>`, `--maven-image <ref>`, `--lambda-adapter-image <ref>`, `--buildkit-image <ref>`: Replace a container image pinned in `images/base-images.lock.json`. Give `<ref>@sha256:<digest>`; a base, Maven or adapter image without a digest is pinned by asking the registry when the build starts, and a BuildKit image without one is used as given. Each defaults from an environment variable (`IDP_LAMBDA_PYTHON_BASE_IMAGE`, `IDP_LAMBDA_JAVA_BASE_IMAGE`, `IDP_MAVEN_IMAGE`, `IDP_LAMBDA_ADAPTER_IMAGE`, `BUILDKIT_IMAGE`)
- `--registry-mirror <prefix>=<replacement>` (repeatable): Rewrite every container image reference that starts with the prefix, keeping its digest, for a mirror that serves the public registries under one host. Default: `IDP_REGISTRY_MIRRORS`, comma-separated. Because the digest is kept, an image built through a mirror is byte-identical to one built without it
- `--remote-arm64-builder auto|always|never`: Where an image whose build steps run arm64 code (the Strands Decider image, and the Test Set Generator's container) is built. `auto`, the default, builds it locally on an arm64 host, locally under QEMU when the image is declared safe there, and otherwise in an AWS CodeBuild arm64 build in the publishing account, whose log the publish prints as it runs; `always` builds it in CodeBuild even on an arm64 host; `never` makes the publish stop with an error where CodeBuild would be needed. Default: `IDP_REMOTE_ARM64_BUILDER`, then `auto`. `IDP_SKIP_DOCKERFILE_IMAGES=1` leaves those images out instead. What the CodeBuild build creates in your account, the permissions it needs and its network access are in [Deployment](./deployment.md#images-whose-build-runs-arm64-code-the-remote-arm64-builder)
- `--third-party-sources` / `--no-third-party-sources`: Check the images against `third-party-sources.json` and publish the source of their third-party components (readline, gdbm and libxcrypt in the Python base image, the Corretto JDK in the Java one) under `<prefix>/<version>/sources/`, with `SOURCES-MANIFEST.json` listing each file. Default: on; `--no-third-party-sources` is for a developer publish. The step downloads each source from the address the spec pins (`cdn.amazonlinux.com`, `github.com`) and checks its SHA-256, and fails the publish, naming the image, when an image holds a component the spec does not list or lacks its licence files. See [Deployment](./deployment.md#third-party-sources)
- `--max-workers`: Maximum concurrent build workers (default: auto-detect)
- `--clean-build`: Force full rebuild by deleting all checksum files
- `--no-validate`: Skip CloudFormation template validation
- `--lint / --no-lint`: Enable/disable ruff linting and cfn-lint (default: enabled). Both run at the versions the repository `Makefile` pins, through `uv tool run` when the copy on `PATH` is a different version or absent; a linter that cannot be run at its pinned version fails the publish rather than being skipped
- `--verbose`, `-v`: Enable verbose build output
- `--terraform`: After the CloudFormation publish, translate the published main template into a Terraform module (nested templates are fetched by their `TemplateURL`) and upload it to the same bucket and prefix: `<prefix>/<version>/terraform/idp-terraform-<version>.zip`, its `.zip.sha256`, an entry in the [versions index](./terraform.md#the-versions-index) `<prefix>/terraform/idp-terraform-versions.json`, and the pointer `<prefix>/terraform/idp-terraform-latest.json` (`{"version", "moduleUrl", "sha256"}`). The zip is deterministic, so republishing unchanged files gives the same checksum. Prints the module's HTTPS URL. With `--headless` and/or `--govcloud` as well, each variant template is also translated and published as its own module, named `idp-terraform-<variant>-<version>.zip` (plus `.sha256`) with its own index `idp-terraform-<variant>-versions.json` and pointer `<prefix>/terraform/idp-terraform-<variant>-latest.json`; if a variant's translation fails, the publish fails and names the variant. Needs the source checkout's `terraform/translator`. See [Terraform deployments](#terraform-deployments).

**What it uploads for the container images.** Every image goes into one OCI image layout, uploaded to `<prefix>/<version>/images/` of the artifacts bucket (`blobs/sha256/<hex>` for each manifest, config and layer, then `images.json`), which is where a stack's `ImageBootstrap` copies them from at deployment. A blob already present with the same size is not uploaded again and `images.json` is rewritten only when it changes, so a second publish of the same checkout uploads no image data, and a publish to another Region reuses every image from the local cache. Each function's `ImageUri` in the published templates names its image by digest. The publish refuses to upload a template that still holds an unresolved publish token (`<IMAGE_DIGEST:...>` or `<..._TOKEN>`), and fails if it built an image no uploaded template names. With `IDP_SKIP_DOCKERFILE_IMAGES=1` the extensions that use the two left-out images are left out of the catalog, and their templates are not uploaded. See [Deployment](./deployment.md#what-the-publish-uploads-for-the-images).

**Prerequisites** (same as `--from-code` deployments):
- **AWS permissions.** On the artifacts bucket: `s3:CreateBucket` (when it does not exist yet), `s3:ListBucket`, `s3:GetObject`, `s3:PutObject`, `s3:PutBucketVersioning`, `s3:GetBucketPolicy`, `s3:PutBucketPolicy`, `s3:AbortMultipartUpload`, and `s3:PutObjectAcl` with `--public`; `cloudformation:ValidateTemplate`; the ECR push actions with `--ecr-repository`; and, when the remote arm64 builder runs (an x86_64 host building the Strands Decider or Test Set Generator image), CodeBuild, CloudWatch Logs and S3 staging actions on its own resources and `iam:PassRole` of its service role; when that role is not created in advance and named with `IDP_REMOTE_ARM64_ROLE_ARN`, also IAM actions on it, `s3:GetEncryptionConfiguration` and possibly `kms:DescribeKey`, listed in [Deployment](./deployment.md#images-whose-build-runs-arm64-code-the-remote-arm64-builder). [`iam-roles/publisher/IDP-Publisher-Role.yaml`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/iam-roles/publisher/README.md) is a least-privilege publisher role for the first case, with no IAM write: it creates the builder's role itself, and a test keeps its actions in step with the code.
- AWS SAM CLI, Python 3.12, Node.js ≥ 26 with npm ≥ 10, and Docker with a running daemon and the buildx plugin. The publish checks for a docker-container builder named `idp-publish` running BuildKit 0.13 or later and creates it if it is missing; `make check-build-tools` reports the whole toolchain with the install command for your host.

**Examples:**

```bash
# Standard build and publish (UI + backend)
idp-cli publish --source-dir . --region us-east-1

# With custom bucket and prefix
idp-cli publish \
    --source-dir . \
    --region us-east-1 \
    --bucket-basename my-idp-artifacts \
    --prefix v1

# Build BOTH standard and headless templates
idp-cli publish --source-dir . --region us-east-1 --headless

# Build a headless template for GovCloud (GovCloud-specific config applied automatically)
idp-cli publish --source-dir . --region us-gov-west-1 --headless

# Full rebuild with verbose output
idp-cli publish --source-dir . --region us-east-1 --clean-build --verbose

# Make artifacts publicly readable (shared template)
idp-cli publish --source-dir . --region us-east-1 --public

# Also generate and upload the Terraform module (experimental)
idp-cli publish --source-dir . --region us-east-1 --terraform
```

**Output:**

On success, `publish` prints:

```
📦 Template URL (for updating existing stack):
  https://s3.us-east-1.amazonaws.com/<bucket>/<prefix>/idp-main.yaml

🚀 1-Click Launch (creates new stack):
  https://us-east-1.console.aws.amazon.com/cloudformation/home?...

🔧 Headless Template URL:                    # only with --headless
  https://s3.us-east-1.amazonaws.com/<bucket>/<prefix>/idp-headless.yaml

🚀 Headless 1-Click Launch:                  # only with --headless
  https://us-east-1.console.aws.amazon.com/cloudformation/home?...
```

**Relationship to `deploy --from-code`:**

`deploy --from-code .` internally runs the same build + publish pipeline and then creates/updates the CloudFormation stack. Use `publish` when you want to decouple the build from the deployment step or share the template with other accounts/regions.

> **Legacy**: The standalone `publish.py` script and `scripts/generate_govcloud_template.py` are deprecated. Use `idp-cli publish` (with or without `--headless`) instead.

---

### `backfill-compliance`

Add the third-party sources to a release that was published without them. Beside each target's `sources/` it also writes the third-party notice, `THIRD-PARTY-LICENSES.txt` and `third-party-inventory.json`, generated from the same images; the plan lists both keys under each target, and the `Notice:` line says what was, or would be, written. It describes exactly what the release holds: the template, the image list it names and every blob are read anonymously from the release bucket and checked by digest, and the images are checked against this checkout's `third-party-sources.json`, with the base images of the release's `v<version>` tag, as a publish checks them, except for the notice files the release's images predate. See [Third-party sources](./deployment.md#third-party-sources).

```bash
# Plan only (the default): reads the public release, writes nothing
idp-cli backfill-compliance --version 0.7.0 --region us-west-2

# Upload, with credentials that may write to the release bucket
idp-cli backfill-compliance --version 0.7.0 --region us-west-2 --upload
```

- `--version` (required), `--region` (required): The release and its Region
- `--bucket`, `--prefix`: The release bucket and key prefix. Default: read from the release's template URLs in `CHANGELOG.md`
- `--source-dir`: A checkout holding the release tag and `CHANGELOG.md` (default: `.`)
- `--dry-run` / `--upload`: Plan only (default), or upload
- `--seed-layout <dir>` (repeatable): A local OCI layout whose blobs are used when they hash to the release's digests, to avoid downloading them again

The upload writes only keys that do not exist yet, under `sources/` of the release and of each open-source extension in its catalog (`<artifactPrefix>/<latestVersion>/sources/`, the extension's own version), with the `public-read` ACL. It stops before writing anything when a notice it generates has anything a strict `--public` publish refuses: a blocker, an item it could not read, or what no release may ship (an AGPL component, a JavaScript package manager) (the same check; the dry run's `Notice:` line and its failures name them). For the web UI the notice lists every production package of the release tag's `package-lock.json`, with each licence file read from the package tarball the lockfile pins, checked against its integrity hash and cached under the backfill's cache directory, and from the UI's licence registry for a package that ships none. It also stops when a key already holds other bytes, a notice file already exists, an image holds a component the spec does not list, or a source cannot be fetched, and it never writes the images, templates or catalog. The caller needs `s3:GetObject`, `s3:PutObject` and `s3:PutObjectAcl` on the release bucket.

### `delete`

Delete an IDP CloudFormation stack.

**⚠️ WARNING:** This permanently deletes all stack resources.

**Usage:**
```bash
idp-cli delete [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--force`: Skip confirmation prompt
- `--empty-buckets`: Empty S3 buckets before deletion (required if buckets contain data)
- `--force-delete-all`: Force delete ALL remaining resources after CloudFormation deletion (S3 buckets, CloudWatch logs, DynamoDB tables)
- `--wait`: Wait for deletion to complete (default: no-wait)
- `--region`: AWS region (optional)
- `--terraform` (experimental): Delete a Terraform deployment made with `deploy --terraform`, from its `--terraform-dir`. See [Deleting a Terraform deployment](#deleting-a-terraform-deployment) below.
- `--terraform-dir`: The directory `deploy --terraform` wrote (used with `--terraform`)
- `--terraform-assume-role-arn`: IAM role both Terraform providers assume during the delete (used with `--terraform`)

**S3 Bucket Behavior:**
- **LoggingBucket, ConfigurationBucket, TestSetBucket and WebUIBucket**: `DeletionPolicy: Retain` - kept when the stack is deleted (unless using `--force-delete-all`)
- **The other data buckets** (input, output, working, discovery, reporting, evaluation baseline, MCP content and fine-tuning data): `DeletionPolicy: RetainExceptOnCreate` - also kept when the stack is deleted; CloudFormation deletes them only when the stack's own creation fails and rolls back. The API Gateway hosting staging bucket is the exception: it is deleted with the stack
- Use `--empty-buckets` to automatically empty buckets before deletion
- Use `--force-delete-all` to delete ALL remaining resources after CloudFormation completes
- The KMS key that encrypts the buckets is retained too, and costs about $1 a month until you schedule its deletion; see [The retained KMS key](#the-retained-kms-key)
- A stack with a Knowledge Base has two IAM roles that CloudFormation retains; `delete` removes them once it sees the stack gone (with `--wait`, or run again on a delete in progress). See [The Knowledge Base roles](#the-knowledge-base-roles)

**Glue crawlers:** CloudFormation cannot delete a Glue crawler while it runs, and the
stack's `DocumentSectionsCrawler` runs daily. Before it deletes the stack, `delete`
stops every running crawler in the stack and its nested stacks and waits up to ten
minutes for each one to be `READY`; `delete --terraform` does the same for the crawlers
in the Terraform state before `terraform destroy`, which cannot delete a running crawler
either. This needs `glue:GetCrawler` and `glue:StopCrawler` on the deployment's
crawlers. A crawler whose first state read is throttled or hits a service error is read
again within those ten minutes; any other refusal is reported at once. If a crawler
cannot be stopped, or is not `READY` in time, the CLI logs a warning and still attempts
the delete.

**Lambda network interfaces:** in a stack with `DeployInVPC=true`, Lambda releases
a network interface after the last function using it is deleted, with the role of the
function that created it. When that function went first, in an earlier update or in
the delete, its role is gone and the interface was left behind in the subnet. When
`delete` waits for the delete (`--wait`, which `--force-delete-all` implies), it reads
first the names of every function the stack and its nested stacks hold or, according
to their events, held, and once the stack is `DELETE_COMPLETE` it deletes each
interface whose description names one of them exactly once it is `available`, waiting
up to 25 minutes while one is still attached; after a failed delete it makes one pass
without waiting. It runs last, after the `--force-delete-all` cleanup, and not at all
for a stack with `DeployInVPC=false`. This needs `cloudformation:DescribeStackEvents`,
`ec2:DescribeNetworkInterfaces` and `ec2:DeleteNetworkInterface`, and what it cannot
do is printed as a warning. Without `--wait` it warns that interfaces may be left
behind. See
[Network interfaces after a delete](deployment-private-network.md#network-interfaces-after-a-delete).

**Textract Insights projects and blueprints:** a configuration profile in Blueprint
mode with `blueprint_service: textract-insights` gets an Amazon Textract Insights
project from the blueprint sync, named `<stack>-<version>`, and one blueprint per
document class, none of which is a CloudFormation resource. When `delete` waits for
the delete (`--wait`, which `--force-delete-all` implies), it deletes them once the
stack is `DELETE_COMPLETE`: every project the stack's configuration table records
as created by the stack, and then each blueprint those projects pinned, its versions
first. A blueprint is deleted only if its name starts with `<stack>-` and no other
project in the account still pins it, and nothing is deleted when the stack delete
fails. This needs `dynamodb:Scan` on the configuration table (read before the delete)
and `textract:GetProject`, `textract:DeleteProject`, `textract:ListProjects`,
`textract:GetBlueprint` and `textract:DeleteBlueprint`. Without `--wait` they are left
in place and named in a warning, because they can be deleted safely only once the
stack is gone. What it cannot do is logged as a warning; the stack
delete itself is not affected.

**Bedrock Data Automation projects and blueprints:** a configuration profile in
Blueprint mode with Bedrock Data Automation (the default `blueprint_service`) gets a
BDA project from the blueprint sync, named `<stack>-<version>`, and one blueprint per
document class, named `<stack>-<class>-<hash>`, none of which is a CloudFormation
resource. They are deleted the same way as Textract Insights ones: with `--wait`,
once the stack is `DELETE_COMPLETE`, every project the stack's configuration table
records as created by the stack (`BdaProject#<version>`), and then each blueprint
those projects associated, its versions first. A blueprint is deleted only if its
name starts with `<stack>-`, it is not an AWS-managed blueprint, and no other project
in the account still associates it, in either stage. Nothing is matched by name
alone, because `<stack>-` is also the start of the name of every stack whose name
extends yours (`IDP` and `IDP-DEV`), so a blueprint the sync created that no
recorded project associates any more is left in place. This needs `dynamodb:Scan` on the configuration table
(read before the delete) and `bedrock:GetDataAutomationProject`,
`bedrock:DeleteDataAutomationProject`, `bedrock:ListDataAutomationProjects`,
`bedrock:GetBlueprint` and `bedrock:DeleteBlueprint`. Without `--wait`, or when the
stack delete fails, they are left in place and named in a warning. The BDA project
that Pipeline mode's `bda` OCR backend uses is a CloudFormation custom resource and
is deleted with the stack.

**Knowledge base ingestion:** Amazon Bedrock refuses to delete a knowledge base data
source while an ingestion job runs on it, and the stack's schedule starts one every 30
minutes. Before it deletes the stack, `delete` (and `delete --terraform`, before it
empties any bucket) disables each EventBridge Scheduler schedule in the deployment that
starts an ingestion job, stops every running job on the deployment's data sources, and
waits up to 15 minutes until none runs, listing the jobs again on every poll so that a
job started during the wait is stopped too. This needs `scheduler:GetSchedule` and
`scheduler:UpdateSchedule` on those schedules (with `iam:PassRole` on the role each
one runs as), and `bedrock:ListIngestionJobs` and `bedrock:StopIngestionJob` on the
knowledge base. A disabled schedule stays disabled
until the delete removes it; if the delete fails and you keep the deployment, turn
ingestion back on with `aws scheduler update-schedule` and `--state ENABLED` (it takes
the schedule's other settings again, as `aws scheduler get-schedule` prints them).
If a schedule or a job cannot be read or stopped, or a job
is still running at the end of the wait, the CLI logs a warning and still attempts the
delete. The stack itself also removes each schedule before its custom resource stops the
running jobs, so a schedule cannot start a job between that stop and the data source's
delete.

**Force Delete All Behavior:**

The `--force-delete-all` flag performs a comprehensive cleanup AFTER CloudFormation deletion completes:

1. **CloudFormation Deletion Phase**: Standard stack deletion
2. **Additional Resource Cleanup Phase** (happens with `--wait` on all deletions and always with `--force-delete-all`): Removes stack-specific resources not tracked by CloudFormation:
   - CloudWatch Log Groups (Lambda functions, Glue crawlers). The groups of an extension still installed beside the stack (`/<StackName>-feature-<FeatureId>/...`, and `<StackName>-<FeatureId>-...` such as the Test Set Generator's `runtime-manager`) belong to the extension and are left alone, as are those of any other live stack whose name begins with this one's
   - AppSync APIs and their log groups (only ever present in stacks created before AppSync was removed; current stacks create none)
   - This stack's own CloudFront distributions, identified from the stack's resource list rather than by their comment, which carries only the stack name and so is shared by a same-named stack in another Region. A distribution has to be disabled, and finish deploying (15-20 minutes), before it can be deleted, so each pass moves it one step: an enabled one is disabled, a disabled and deployed one is deleted, and one still deploying is left with a message to re-run. Other stacks' distributions, including disabled orphans, are `remove-deleted-stack-resources`'s job
   - This stack's own CloudFront Response Headers Policy, identified from the stack's resource list rather than by name. No other stack's policy is touched: CloudFront is global, so the account's policy list includes those of IDP stacks in every Region, and sweeping orphans out of it is `remove-deleted-stack-resources`'s job. A policy is usually already gone, because CloudFormation deletes it with the stack; one left by a failed stack deletion cannot be deleted until its distribution has finished deleting (15-20 minutes after it is disabled), and the CLI logs that and says to re-run rather than reporting a failure
   - IAM custom policies and permissions boundaries
   - CloudWatch Logs resource policies
3. **Retained Resource Cleanup Phase** (only with `--force-delete-all`): Deletes remaining resources in order:
   - DynamoDB tables (disables PITR, then deletes)
   - CloudWatch Log Groups (matching stack name pattern)
   - S3 buckets (regular buckets first, LoggingBucket last)

⚠️ **A CloudFormation deletion that failed exits 1 even under `--force-delete-all`.** The
cleanup phase still runs — that is what the flag is for — and the non-zero exit comes
after it, so you get both. Before this, `--force-delete-all` printed "Stack deletion
failed!" and exited 0, so a CI teardown job could not tell a stack that failed to delete
from one that deleted cleanly.

A stack deleted through the solution's CloudFormation service role can end
`DELETE_FAILED` with `AccessDenied` on `iam:DeleteRolePolicy` for a role that has
already been deleted. This has been seen while IAM was throttling the account, when
CloudFormation can repeat a call after the role is gone: the service role allows that
action only on roles that carry its permissions boundary, which a deleted role no
longer does. Run the same `idp-cli delete` again; CloudFormation finds the role gone
and the deletion completes. See
[the service role's notes](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/iam-roles/cloudformation-management/README.md#a-existing-roles-carry-no-permissions-boundary).

**Resources Always Cleaned Up (with `--wait` or `--force-delete-all`):**
- IAM custom policies (containing stack name)
- IAM permissions boundary policies
- This stack's own CloudFront distributions, one step per pass: disabled if enabled, deleted once disabled and deployed
- This stack's own CloudFront response headers policy, once its distribution is gone
- CloudWatch Logs resource policies (stack-specific)
- AppSync log groups (pre-migration stacks only)
- Additional log groups containing stack name, except those of an extension still installed beside the stack and of any other live stack whose name begins with this one's
- Gracefully handles missing/already-deleted resources

**Resources Deleted Only by --force-delete-all:**
- All DynamoDB tables from stack
- All CloudWatch Log Groups (retained by CloudFormation)
- All S3 buckets including LoggingBucket
- Handles nested stack resources automatically

The retained KMS key is **not** deleted by `--force-delete-all`; the cleanup summary
names it and prints the `aws kms schedule-key-deletion` command. See
[The retained KMS key](#the-retained-kms-key) below.

**Examples:**

```bash
# Interactive deletion with confirmation
idp-cli delete --stack-name test-stack

# Automated deletion (CI/CD)
idp-cli delete --stack-name test-stack --force

# Delete with automatic bucket emptying
idp-cli delete --stack-name test-stack --empty-buckets --force

# Force delete ALL remaining resources (comprehensive cleanup)
idp-cli delete --stack-name test-stack --force-delete-all --force

# Wait for the deletion to reach DELETE_COMPLETE before returning
idp-cli delete --stack-name test-stack --force --wait

# Delete a Terraform deployment (experimental)
idp-cli delete --terraform --stack-name idp-tf --force
```

Deletion does **not** wait by default: without `--wait` the command initiates the
delete and returns, printing the console link and the `--wait` form to follow it with.
There is no `--no-wait` flag — omitting `--wait` is already the no-wait path.

**What you'll see (standard deletion):**
```
⚠️  WARNING: Stack Deletion
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Stack: test-stack
Region: us-east-1

S3 Buckets:
  • InputBucket: 20 objects (45.3 MB)
  • OutputBucket: 20 objects (123.7 MB)
  • WorkingBucket: empty

⚠️  Buckets contain data!
This action cannot be undone.

Are you sure you want to delete this stack? [y/N]: _
```

**What you'll see (force-delete-all):**
```
⚠️  WARNING: FORCE DELETE ALL RESOURCES
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Stack: test-stack
Region: us-east-1

S3 Buckets:
  • InputBucket: 20 objects (45.3 MB)
  • OutputBucket: 20 objects (123.7 MB)
  • LoggingBucket: 5000 objects (2.3 GB)

⚠️  FORCE DELETE ALL will remove:
  • All S3 buckets (including LoggingBucket)
  • All CloudWatch Log Groups
  • All DynamoDB Tables
  • Any other retained resources

This happens AFTER CloudFormation deletion completes

This action cannot be undone.
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Are you ABSOLUTELY sure you want to force delete ALL resources? [y/N]: y

Deleting CloudFormation stack...
✓ Stack deleted successfully!

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Starting force cleanup of retained resources...
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Analyzing retained resources...
Found 4 retained resources:
  • DynamoDB Tables: 0
  • CloudWatch Logs: 0
  • S3 Buckets: 3

⠋ Deleting S3 buckets... 3/3

✓ Cleanup phase complete!

Resources deleted:
  • S3 Buckets: 3
    - test-stack-inputbucket-abc123
    - test-stack-outputbucket-def456
    - test-stack-loggingbucket-ghi789

Stack 'test-stack' and all resources completely removed.
```

**Use Cases:**
- Cleanup test/development environments to avoid charges
- CI/CD pipelines that provision and teardown stacks
- Automated testing with temporary stack creation
- Complete removal of failed stacks with retained resources
- Cleanup of stacks with LoggingBucket and CloudWatch logs

**Important Notes:**
- `--force-delete-all` automatically includes `--empty-buckets` behavior
- Cleanup phase runs even if CloudFormation deletion fails
- Includes resources from nested stacks automatically
- Safe to run - only deletes resources that weren't deleted by CloudFormation
- Progress bars show real-time deletion status

**Auto-Monitoring for In-Progress Deletions:**

If you run `delete` on a stack that already has a DELETE operation in progress, the command automatically switches to monitoring mode instead of failing. This is useful if you started a deletion without `--wait` - simply run the command again to monitor:

```bash
# First run: no --wait, so the deletion is initiated and the command returns
$ idp-cli delete --stack-name test-stack --force
✓ Stack deletion initiated!
Stack: test-stack
Region: us-east-1

Monitor progress in the AWS Console:
  CloudFormation → Stacks → test-stack

Or wait for it with:
  idp-cli delete --stack-name test-stack --force --wait

# Second run - automatically monitors the in-progress deletion
$ idp-cli delete --stack-name test-stack
Stack 'test-stack' is already being deleted
Current status: DELETE_IN_PROGRESS

Switching to monitoring mode...

[Live progress display...]

✓ Stack deleted successfully!
```

**Canceling In-Progress Operations:**

If a non-delete operation is in progress (CREATE, UPDATE), the delete command offers options to handle it:

```bash
$ idp-cli delete --stack-name test-stack
Stack 'test-stack' has an operation in progress: CREATE_IN_PROGRESS

Options:
  1. Wait for CREATE to complete first
  2. Cancel the CREATE and proceed with deletion

Do you want to cancel the CREATE and delete the stack? [yes/no/wait]: _
```

- **yes**: Cancel the operation (if possible) and proceed with deletion
- **no**: Exit without making changes
- **wait**: Wait for the current operation to complete, then delete

With `--force` flag, the command automatically cancels the operation and proceeds with deletion:

```bash
# Force mode - automatically cancels and deletes
$ idp-cli delete --stack-name test-stack --force
Force mode: Canceling operation and proceeding with deletion...

✓ Stack reached stable state: ROLLBACK_COMPLETE

Proceeding with stack deletion...
```

**Note:** CREATE operations cannot be cancelled directly - they must complete or roll back naturally. UPDATE operations can be cancelled immediately.

#### The retained KMS key

A stack deployed with a key of your own ([`CustomerManagedKmsKeyArn`](./customer-managed-kms-key.md))
created no key, so nothing in this section applies to it: `delete` names the supplied
key, says it is yours and that the retained data stays encrypted with it, and prints
no deletion steps.

The stack's customer-managed KMS key (`CustomerManagedEncryptionKey`) encrypts the
deployment's data, so it is retained too (`DeletionPolicy: Retain`): a deleted key
would leave everything retained that it encrypts unreadable once its deletion window
ended. That is more than the buckets. The retained resources encrypted with it are:

| Resource | Template | Deletion policy | Removed by `--force-delete-all` |
|---|---|---|---|
| `ConfigurationBucket`, `TestSetBucket`, `WebUIBucket` | `template.yaml` | `Retain` | yes |
| The other data buckets: `InputBucket`, `OutputBucket`, `WorkingBucket`, `DiscoveryBucket`, `ReportingBucket`, `EvaluationBaselineBucket`, `MCPContentBucket`, `FinetuningDataBucket` (see [S3 Bucket Behavior](#delete)) | `template.yaml` | `RetainExceptOnCreate` | yes |
| `InstalledFeaturesTable` (DynamoDB) | the `FeaturePlatformStack` nested stack (`feature-platform/main-stack-extensions/template.yaml`) | `Retain` | yes |
| `ExtensionTerraformStateBucket`, on a Terraform deployment with `EnableExtensionTerraformRunner=true` (the state of the extensions the runner, removed in 0.7.1, installed) | the `FeaturePlatformStack` nested stack | `Retain` | no: `--force-delete-all` is refused with `--terraform`, and `delete --terraform` keeps retained resources |
| `WorkflowsTable`, `CasesTable`, `PoliciesTable` (DynamoDB), when the workflows stack is enabled | the `WORKFLOWSSTACK` nested stack (`nested/workflows/template.yaml`) | `RetainExceptOnCreate` | yes |
| An installed PII anonymizer's `RestrictedBucket` | the extension's own stack, which encrypts it with the host's key | `Retain`, when the extension's stack is deleted | no; it belongs to the extension's stack |

`LoggingBucket` is retained too and encrypted with an S3 managed key, so the KMS key
does not affect it. A DynamoDB table whose key is scheduled for deletion becomes
`INACCESSIBLE_ENCRYPTION_CREDENTIALS`, and AWS emails the account about it.

When the stack is gone, `delete` reads what is still encrypted with the key from the
resources themselves: every DynamoDB table and S3 bucket the stack and its nested
stacks retained, and every table and bucket whose name begins with the stack's name,
which takes in an extension stack's. It prints the `aws kms schedule-key-deletion`
command only for a key nothing it found uses. For any other key it names each table
and bucket still encrypted with it, and anything it could not read, and prints no
command. This runs with `--wait` and `--force-delete-all` and after a Terraform
delete. Without `--wait`, `delete` says nothing about the key; follow the steps
below. With `--wait`, a key whose stack's resource list could not be read is
printed with these steps instead. The check calls `dynamodb:ListTables`,
`dynamodb:DescribeTable`, `s3:ListAllMyBuckets`, `s3:GetEncryptionConfiguration` and
`kms:DescribeKey`; what a missing permission keeps it from reading is listed under
"Not checked", and the command is then not printed. The
`remove-deleted-stack-resources` sweep does not remove an `ExtensionTerraformStateBucket`,
because CloudFormation shortens a nested stack's bucket names unpredictably. Keep it
while any extension the runner installed is still deployed: it holds their Terraform
state, which `idp-feature-cli deploy --terraform --terraform-state runner` reads to
update or uninstall them. Delete it yourself only after those extensions are
uninstalled.

Its alias, `alias/<stack-name>-customer-encryption-key`, is deleted with the stack, so
a new stack with the same name creates its own key and alias. The key's description
names the stack it belonged to.

A retained key costs about $1 a month, rising to at most $3 a month once its yearly
automatic rotation has run twice. A key scheduled for deletion is not charged. `delete`
does not delete it, with or without `--force-delete-all`, because scheduling a key's
deletion makes everything it encrypted unreadable, including data copied out of the
buckets with its encryption intact. Once you no longer need any of the retained data:

1. Find the key id. After `--wait`, `--force-delete-all` or a Terraform delete the
   CLI prints it. Otherwise it is the `KMSMasterKeyID` of a retained bucket's default encryption
   (`aws s3api get-bucket-encryption --bucket <retained-bucket-name>`), or the physical
   id of `CustomerManagedEncryptionKey` in
   `aws cloudformation list-stack-resources --stack-name <stack-id>`, which works for a
   deleted stack when given its stack id.
2. Delete every retained resource in the table above that still exists: every
   retained bucket, and the tables of the nested stacks, such as
   `<stack-name>-FeaturePlatformStack-<id>-InstalledFeaturesTable-<id>`. Or make sure
   nothing you still need is encrypted with the key. A table's key is the
   `SSEDescription.KMSMasterKeyArn` of `aws dynamodb describe-table --table-name <name>`.
3. Schedule the key's deletion. The waiting period is 7 to 30 days, and
   `aws kms cancel-key-deletion` undoes it until then:

   ```bash
   aws kms schedule-key-deletion --key-id <key-id> --pending-window-in-days 7
   ```

#### The Knowledge Base roles

A stack deployed with a Knowledge Base (`DocumentKnowledgeBase` left at
`BEDROCK_KNOWLEDGE_BASE (Create)`, the default) has two IAM roles with
`DeletionPolicy: Retain` in `nested/bedrockkb/template.yaml`:
`StartIngestionJobFunctionRole`, the role of the function that starts the Knowledge
Base ingestion jobs, and `DataSourceSchedulerRole`, the role EventBridge Scheduler
uses to start them on a schedule. They are retained so that an update that removes
the Knowledge Base does not fail for a deploying principal that may not call
`iam:DeleteRole`, which also makes CloudFormation skip them when the whole stack is
deleted. Nothing uses either role once the stack is gone.

`delete` removes them once the stack is deleted, when it sees the delete finish:
with `--wait` or `--force-delete-all`, or when it is run again on a delete already in
progress, which it then watches to the end (`delete` without `--wait` suggests
`delete --wait` for that). It finds them in the deleted stack's own `DOCUMENTKB` nested
stack, by logical id and the `DELETE_SKIPPED` status CloudFormation records, never by
name, and deletes their policies and then the roles. The caller needs
`iam:DeleteRole`, `iam:DeleteRolePolicy` and `iam:DetachRolePolicy` on them; when it
is refused, the stack is still deleted and the command logs the role it could not
delete. `delete --terraform` destroys them with the rest of the deployment: the
Terraform module does not count them as retained.

A stack deleted with an earlier release of `idp-cli`, by a `delete` nobody waited
for, from the CloudFormation console, or by a principal refused the role deletion
leaves the pair behind, and each
pair counts against the account's IAM role quota. A Terraform deployment applied from
an earlier module keeps them too until the deployment is updated to this release's
module, because `delete --terraform` reads which resources to keep from the module in
the directory.

To remove a deleted stack's pair:

1. Find the role names. They are the physical ids of the two resources in the
   stack's `DOCUMENTKB` nested stack, which CloudFormation still answers for about 90
   days after the delete when given the stack id. Find the deleted root stack's id
   with `aws cloudformation list-stacks --stack-status-filter DELETE_COMPLETE`, then:

   ```bash
   aws cloudformation describe-stack-resource --stack-name <root-stack-id> \
     --logical-resource-id DOCUMENTKB --query StackResourceDetail.PhysicalResourceId
   aws cloudformation list-stack-resources --stack-name <nested-stack-id> \
     --query "StackResourceSummaries[?LogicalResourceId=='StartIngestionJobFunctionRole' || LogicalResourceId=='DataSourceSchedulerRole'].PhysicalResourceId"
   ```

   Run the same two commands before you delete the stack if you want the names in
   hand first. After the 90 days, the names start with the stack name and contain
   `StartIngestionJob` or `DataSourceScheduler`; check that no stack with that name
   exists in any Region you use before deleting a role found that way.
2. Delete each role's inline policies and detach its managed policy, then delete it:

   ```bash
   aws iam list-role-policies --role-name <role-name>
   aws iam delete-role-policy --role-name <role-name> --policy-name <policy-name>
   aws iam list-attached-role-policies --role-name <role-name>
   aws iam detach-role-policy --role-name <role-name> --policy-arn <policy-arn>
   aws iam delete-role --role-name <role-name>
   ```

A role deployed with a [permissions boundary](./aws-services-and-roles.md#enterprise-deployment-considerations) (`PermissionsBoundaryArn`) names that
policy, and IAM refuses to delete a policy a role still names, so delete the roles
before the boundary policy if you are removing both.

#### The API Gateway logging role

A deployment with `ManageApiGatewayAccountSettings=true` (the default) at
`LogLevel` `INFO` or `DEBUG` creates `ApiGatewayCloudWatchRole` and points the
Region's API Gateway account setting at it. Every REST API in the Region uses the
role that setting names for its logs, so both are retained when the deployment is
deleted, and `delete --terraform` keeps the role's policy attachment with it.

When `delete` sees the delete finish (as for the Knowledge Base roles above), and
after every `delete --terraform`, it reads the setting with `apigateway:GetAccount`.
While the setting names this deployment's role, the role is kept and the command
prints a warning saying so. Once the setting names another role, or none, the role
is deleted. If the setting names a role that no longer exists, it is pointed at this
deployment's role (`apigateway:UpdateAccount`, which needs `iam:PassRole` on it),
and the role is kept. The role is found by its logical id and its `DELETE_SKIPPED`
status in the deleted stack or its `APIRESOLVERSTACK`, or from the Terraform state,
never by name. A role someone has already deleted is not listed as retained, and if
the setting still names it the command warns that API Gateway logging in the Region
is not working. The warnings are printed once, whether this command started the
delete, found one already in progress and watched it, or ran the second cleanup of
`--force-delete-all`.
[Monitoring](./monitoring.md#manageapigatewayaccountsettings--one-deployment-per-region-owns-the-api-gateway-logging-role)
has the table of cases and how to hand the setting to another role.

#### Deleting a Terraform deployment

`delete --terraform` removes a Terraform deployment, keeping the resources CloudFormation would retain. See [Terraform deployments](#terraform-deployments-1) below and [Terraform Deployment](./terraform.md#deleting).

---

### Terraform deployments

`deploy --terraform` and `delete --terraform` deploy and remove the accelerator with Terraform (or OpenTofu) from a module `publish --terraform` produced. The `terraform` (or `tofu`) binary must be on `PATH`, or named with `--terraform-bin`; the command refuses to start without it.

```bash
idp-cli deploy --terraform --stack-name my-idp --admin-email user@example.com \
    --region us-west-2 --parameters "MaxConcurrentWorkflows=50"
idp-cli delete --terraform --stack-name my-idp --region us-west-2 --force

# Build and deploy with Terraform from a local checkout
idp-cli deploy --terraform --from-code . --stack-name my-idp \
    --admin-email user@example.com --region us-west-2
```

With `--from-code`, `deploy --terraform` first builds and publishes the templates and the Terraform module from that checkout (as `publish --source-dir <dir> --terraform` does, honouring `--bucket-basename`, `--prefix`, `--public`, `--build-max-workers`, `--clean-build` and `--no-validate-template`), then deploys that module. With `--headless` or `--govcloud` it builds and deploys that variant's module. It cannot be combined with `--terraform-module-url`.

`deploy --terraform` options: `--stack-name` (at most 25 characters; it names the deployment's CloudFormation label stack, so no CloudFormation stack may already use it; for a new deployment given `--terraform-no-label`, and for a directory whose label is already off, that is not checked, because checking it is a CloudFormation call), `--admin-email` (required on the first deploy), `--parameters` (CloudFormation parameter names, mapped to module variables through the module's `idp-terraform.json`; an unknown name is an error, `Number` values become numbers and list-typed values are split on commas), `--terraform-module-url` (default: the `moduleUrl` in `<prefix>/terraform/idp-terraform-latest.json` beside the region's default template), `--terraform-module-version X.Y.Z` (deploy that published version instead of the latest: it is looked up in the region's `idp-terraform-versions.json`, or the variant's with `--headless`/`--govcloud`, and the zip is refused before anything is written if its sha256 differs from the index entry; not with `--terraform-module-url` or `--from-code`; see [Pinning a version](./terraform.md#pinning-a-version)), `--terraform-dir` (default `./idp-terraform/<stack-name>`), `--terraform-bin`, `--terraform-assume-role-arn` (an IAM role the providers assume, written into each provider block of `main.tf` in that provider's own `assume_role` syntax; the resources are then created as that role, and you need `sts:AssumeRole` on it), `--terraform-allow-replace-stateful` (see below; `--terraform-allow-replace-retained` is the earlier name), `--terraform-no-label` (create no CloudFormation label stack, so the deployment makes no CloudFormation call, for an account that denies `cloudformation:` actions; `idp-cli` and the SDK then address the deployment by `--stack-name` through its Parameter Store values only, so the commands listed under [How idp-cli finds a deployment](#how-idp-cli-finds-a-deployment) work and those that still read CloudFormation do not, and a later deploy from the directory keeps the label off unless given `--terraform-label`. Once the label is off (a new deployment given this flag, or a directory whose `main.tf` already records it off), `deploy --terraform` itself makes no CloudFormation call: it reads no label, keeps the parameters of an earlier deploy from the directory's `idp-cli-parameters.json`, and prints no outputs. Turning off an existing label reads it once more before the apply; see [What still uses CloudFormation](./terraform.md#what-still-uses-cloudformation)), `--terraform-state local|s3` (where the state is kept; see the next paragraph and [Keeping the state in S3](./terraform.md#keeping-the-state-in-s3)), `--terraform-plan-only` (plan, check, write `idp-cli-plan.txt` and stop), `--headless` or `--govcloud` (deploy the latest module of that variant, from `idp-terraform-<variant>-latest.json`; the two cannot be combined with each other or with `--terraform-module-url`, and `--admin-email` is ignored with `--headless`, whose module has no Cognito), and `--region`. `--wait` is accepted and always implied. The CloudFormation-only options `--template-url`, `--template-file`, `--custom-config`, `--tags`, `--role-arn`, `--no-rollback`, `--log-level` and a non-default `--max-concurrent` are refused with `--terraform`; pass the settings they stand for with `--parameters`. `--from-code` is not among them (see above).

When the module comes from the pointer, idp-cli downloads the zip to read its `idp-terraform.json` and refuses it if its SHA-256 differs from the pointer's `sha256`. Terraform runs the copy idp-cli checked: the zip is extracted into `.idp-module/` in the deployment directory and `main.tf` names that local path as the module `source`, so `terraform init` makes no module download (it can still download providers). Keep `.idp-module/` with the directory: `delete --terraform` needs it. A module named with `--terraform-module-url` is not checked at all, because there is no pointer to compare it with; to verify an archive, see [Verifying the archive](./terraform.md#verifying-the-archive).

The command writes `main.tf` (the aws provider in the region, plus the awscc provider for a module published before the module stopped using it, and `module "idp"`), `terraform.tfvars` and `idp-cli-parameters.json` (both created readable by their owner only, as they can hold `NoEcho` values) into the directory. It then runs `init` (with `-upgrade` only when the module changed since the last deploy from that directory, compared by the sha256 of its zip because `main.tf` always names `./.idp-module`, so providers do not float otherwise), `plan -out`, and `show -json` on the saved plan, and refuses the plan, applying nothing and listing the addresses, if it deletes or replaces a resource that holds data or that CloudFormation would retain (the `statefulAddresses` and `retainedAddresses` of the installed and the new module). `--terraform-allow-replace-stateful` applies such a plan anyway, losing those resources' data. Otherwise it applies exactly the saved plan. When a plan is refused with `Error: Cycle` on an update, it rewrites the dependencies the state recorded (first those on resources the module no longer declares, then, if the plan still cycles, every one of the resources it declares, which a state written by 0.6.15 or 0.6.16 needs) and plans again, printing each rewrite. After an upgrade from a module before 0.6.16 onto 0.6.16 or later it plans once more and, if that plan only creates `aws_iam_role_policy` resources (an inline policy the upgrade's apply removed), applies it and plans again to confirm; a plan that changes anything else is not applied, and it warns, naming each policy, so run the same command again, then `terraform plan` in the directory to confirm nothing is left to create (that second deploy does not repeat the check). When an update cannot read which module the directory was on (neither `.terraform/` nor `.idp-module/` there), it warns that the check did not run instead, which matters only if the deployment was ever on a module before 0.6.16. A follow-up plan that fails is a warning, not an error. Output streams to stderr. A new directory keeps its state in an encrypted, versioned S3 bucket `idp-tf-<stack-name>-<account>-<region>`, which the CLI creates if missing and never deletes, locked with the DynamoDB table `idp-tf-lock-<stack-name>`; a directory an earlier deploy used keeps the backend it has, a local state included, until a deploy with `--terraform-state s3` moves it. A first deploy, one that finds no state, of a name whose label stack exists is refused before anything is planned. You can instead add your own backend block in another `.tf` file there. `main.tf` carries an idp-cli marker comment, and a `main.tf` without it is never overwritten. On a later deploy, as on a CloudFormation update, every parameter not passed keeps the value the deployment has, whether it was set or defaulted, and the new `--parameters` are applied over them; a parameter new in the release takes its default. The values are read from the deployment's label stack, which records each parameter's value in effect, so a second operator deploying from another directory against the same state gets the same settings, and a deployment made by an earlier `idp-cli` keeps its defaulted values on its first upgrade. `NoEcho` values, which the label stack leaves out, come from the directory's `idp-cli-parameters.json`, which after each apply records every parameter's value in effect by CloudFormation parameter name. Before the plan the command lists the kept values that differ from the new module's defaults and the new parameters that took their defaults. Without a label stack (`enable_cfn_stack_label = false`), a directory an earlier `idp-cli` wrote holds only the passed values, so the parameters never passed take the new defaults, and the command warns, naming each whose default changed (see [Upgrading](./terraform.md#upgrading)). An S3 module URL is read with your AWS credentials first, so a private bucket works; if S3 refuses that read (`AccessDenied` or 403) the object is read again unsigned, so a public module deploys even when your identity policy grants no `s3:GetObject` on its bucket, and if both fail the error names both attempts.

`delete --terraform` (options `--stack-name`, `--terraform-dir`, `--terraform-bin`, `--terraform-assume-role-arn`, `--region`, `--force`) needs the deployment directory's `.idp-module/`, the module `main.tf` names, and refuses before running anything if it is missing or is not the module `main.tf` records. It uses the role the deploy wrote into `main.tf`, or, with `--terraform-assume-role-arn`, rewrites the two provider blocks to assume that one first; then it runs `init`, empties every bucket in the state that `destroy` will delete except those with `force_destroy` (the custom-resource bridge buckets, which `destroy` empties itself, after the custom resources that read them are gone), removes the resources CloudFormation would retain (the module's `retainedAddresses`, under `module.idp.`) from the state so they stay, then runs `destroy -auto-approve` (which, for a deployment whose functions are in a VPC, waits 25 minutes before deleting their roles; see [Deleting a deployment whose functions are in a VPC](./terraform.md#deleting-a-deployment-whose-functions-are-in-a-vpc)), and lists what was retained, plus the log groups AWS services created for the deployment's resources, which the destroy leaves (see [Deleting](./terraform.md#deleting)). `--force-delete-all` does not apply.

Plain `deploy` and `delete` (without `--terraform`) refuse a Terraform deployment's label stack.

---

### `upgrade`

Checks an in-place upgrade before it runs, and recovers from a rollback whose restore did not complete. Both commands read the stack tree with `ListStackResources` and its functions with `ListFunctions` and `ListTags`. `upgrade check` with a template also calls `dynamodb:DescribeTable` on each table of the tree, and reads the nested templates the new template names (`s3:GetObject`, or over HTTPS when they are public).

```bash
# The upgrade plan; exits 1 when the update would be refused.
idp-cli upgrade check --stack-name my-idp --template-url <the new template URL>

# Remove the upgrade shim from every function of the stack that still carries it.
idp-cli upgrade restore-shims --stack-name my-idp
```

`upgrade check` options: `--stack-name` (required), `--template-url` or `--template-path` (the template the update will deploy; without one only the stack-side checks run), `--region`. It prints the deployed and target releases, each previous-release function the update will shim, the old Deletes that still run, and every refusal with its remedy.

For a Terraform deployment, pass `--terraform-dir` (the directory it is deployed from) instead of a template, and optionally `--terraform-module-url` or `--terraform-module-version` (default: the latest module for the Region), `--terraform-bin` and `--terraform-assume-role-arn`. The check then runs `deploy --terraform --terraform-plan-only`: it plans the update against the deployment's state with every check the deploy makes, writes the plan to `idp-cli-plan.txt` in the directory, prints its counts, applies nothing, creates no AWS resource and puts the state back as it was, and exits 1 when the deploy would refuse the plan. A directory whose S3 state bucket or lock table does not exist, such as a mistyped `--terraform-dir`, is refused before anything is written to it. The plan file stays in the directory until you delete it, and it names the resources the plan touches and their attribute values, so delete it once you have read it. Pointed at a Terraform deployment's label stack without `--terraform-dir`, `upgrade check` exits 1 saying so, because its CloudFormation checks would read nothing of the deployment. See [Checking an upgrade before it runs](./terraform.md#checking-an-upgrade-before-it-runs).

With a template, `upgrade check` also runs the host-value pre-flight: it creates a change set of the update (`IncludeNestedStacks`), reads which values the host publishes for extensions (`/idp/<stack>/<Name>`) the update changes, deletes the change set, and names each installed extension that reads one, rehearsing its re-apply with a change set of its own. It exits 1 when such an extension cannot be applied again afterwards, unless given `--allow-stale-extensions`, which prints what would stay stale. Without a template it reports each installed extension already holding a value other than the one the stack publishes now. See [When a host update changes a host value](./feature-platform-developer-guide.md#when-a-host-update-changes-a-host-value).

`upgrade reapply-extensions` options: `--stack-name` (required), `--extension <feature id>` (repeatable; default: every extension holding an old host value), `--host-value-source ssm` (with `--extension`: also switch it to read Parameter Store, which replaces nothing while the values are equal), `--keep-exports` (without `--extension`: do not switch the extensions still on `HostValueSource=exports`), `--region`. Without `--extension`, and when the host publishes `/idp/<host>/ContractVersion`, it also applies every extension still on `HostValueSource=exports` again with `ssm`; a switch that fails is reported as skipped, and the extension keeps reading the exports. It updates each extension stack with the template it runs now (`GetTemplate`, Original stage, staged in S3) and every parameter's previous value, waits, and exits 1 if any update fails. Run it after updating the host in the CloudFormation console.

`upgrade restore-shims` options: `--stack-name` (required), `--yes` (do not ask), `--region`. It lists the functions that carry the shim, sets each one's handler back to the one encoded in the shimmed handler and removes the shim layer from its layer list, leaving the other layers in their order and the code untouched. It refuses while the stack is being updated.

---

### `terraform adopt-awscc`

Prepares a root configuration **you wrote yourself** for its first plan against a
module that no longer creates resources through the `hashicorp/awscc` provider.
`idp-cli deploy --terraform` does the same on its own, so a directory it wrote never
needs this.

```bash
idp-cli terraform adopt-awscc --terraform-dir ./infra \
    --module ./infra/.terraform/modules/idp --module-address module.idp --apply
```

It reads the state with `terraform state pull` in `--terraform-dir`, and writes
`idp-adopt-awscc.tf` there: one `import` block for each resource the new module
(`--module`: its directory, its zip, or its `idp-terraform.json`) writes with
`hashicorp/aws` where the state holds an `awscc` one, at `--module-address`. With
`--apply` it then removes those `awscc` addresses from state, and also earlier API
Gateway deployments the new module has no address for, which stay in their API
unused. Without `--apply` it removes nothing and lists what it would remove. The
resources stay in AWS throughout. Then run `terraform plan`, which must import every
address in the file and replace none, apply it, and delete the file. The output lists
any `awscc` resource the module no longer has; the plan destroys those through
`awscc`, so keep that provider configured for the one apply. `--terraform-bin` and
`--json` work as for the other commands. See
[Upgrading from a module that used awscc](./terraform.md#upgrading-from-a-module-that-used-awscc).

---

### `terraform rewrite-dependencies`

Clears the `Error: Cycle` an upgrade's plan can report, for a root configuration **you
wrote yourself**. `idp-cli deploy --terraform` does the same on its own when its plan
reports the cycle, so a directory it wrote never needs this.

```bash
idp-cli terraform rewrite-dependencies --terraform-dir ./infra --apply
```

Run it after `terraform plan` reports `Error: Cycle` on an upgrade. It reads the
configuration in `--terraform-dir`, following each module where `terraform init`
installed it, and the state, and removes the dependencies the state recorded between
resources the configuration still declares and resources it no longer declares, which
is what makes the plan order those deletes in a cycle. With `--apply` it first writes
the state it pulled to `idp-rewrite-dependencies-backup-<timestamp>.tfstate` under
`~/.idp-cli/terraform-backups/<root directory name>-<hash of its path>/`, readable by
its owner only and outside `--terraform-dir`, which is often a git repository, and
then pushes the rewritten state; without, it counts the records and pushes nothing.
It prints the backup's absolute path. Then plan again. Only recorded dependencies
change, and the next apply records them again from the configuration;
`terraform state push -force <backup>` before that apply puts the state back as it
was. The backup holds every value in the state, secret ones included, so delete it
once the upgrade has applied.

It refuses, and exits non-zero:

- a `--terraform-dir` that declares no resources, such as the parent of your root
  directory; pass the directory where you run `terraform plan`;
- a configuration whose module `terraform init` has not installed;
- a state that still holds `awscc` resources the module adopts. Run
  [`terraform adopt-awscc`](#terraform-adopt-awscc) with `--apply` first: rewritten
  before it, the records of resources about to be adopted would be dropped as if
  those resources were being deleted. The module's `idp-terraform.json` says which
  resources it adopts. When the installed module has none, any `awscc` resource
  the configuration does not declare is refused the same way, and
  `--awscc-adopted` confirms that the adoption has already run.

It reports nothing to rewrite when no record crosses, in which case the cycle has
another cause. `--terraform-bin` and `--json` work as for the other commands. See
[Upgrading to the release whose functions are container images](./terraform.md#upgrading-to-the-release-whose-functions-are-container-images).

---

### `terraform migrate-from-genai-idp-terraform`

Moves a deployment of the separate
[`awslabs/genai-idp-terraform`](https://github.com/awslabs/genai-idp-terraform)
implementation onto this repository's Terraform module **in place**: a new deployment
adopts the old one's buckets, tables, KMS key and Cognito user pool, so documents,
configuration, users and passwords stay, and recreates everything else. It applies
only to that implementation; it is not a CloudFormation or a configuration migration.
The procedure, what each phase checks and how to back out of it are in
[Migrating from genai-idp-terraform](./terraform-migration.md).

Run the phases in this order. Each takes `--stack-name` (the **new** deployment's
name), `--region`, `--terraform-dir` (the new deployment's root configuration
directory, default `./idp-terraform/<stack-name>`; not `remove-mcp`, which runs before
that directory exists and takes `--old-terraform-dir` instead) and `--json` (the phase's result
as JSON on stdout; progress and the human-readable report go to stderr). A phase that
changes something only lists the changes unless given `--apply`, and every phase exits
1 when it finds something that blocks the next step.

| Phase | Changes | Options |
|---|---|---|
| `remove-mcp` | Before `plan`, only for an old deployment with upstream's MCP integration: a checked, targeted `terraform destroy` of it in the old directory, after backing up the old state (see [MCP](./terraform-migration.md#mcp)) | `--old-terraform-dir` (required), `--apply`, `--terraform-bin` |
| `plan` | Local files only: `main.tf`, `terraform.tfvars`, `adopt.tf` and `genai-idp-terraform-migration/`; runs `terraform init` | `--old-state` (the old `terraform.tfstate` or `terraform state pull` output), `--admin-email` (an existing user of exactly this name in the old pool is adopted), `--parameters`, `--terraform-module-url` (default: the region's latest module), `--terraform-bin`, `--terraform-assume-role-arn` |
| `check-retention` | Nothing (lists every object, and every object version of a versioned bucket, in each kept bucket) | `--accept-expiry KIND` (repeatable) |
| `freeze` | Disables the old deployment's EventBridge upload rule | `--apply`, `--wait`, `--timeout` (seconds, default 1800), `--ignore-document KEY` (repeatable) |
| `fix-config` | Backs up, then removes `LatestRevision` and `PublishedRevision` from the old `Config#` rows | `--apply`, `--restore <backup>`, `--restore-after-apply` (with `--restore`, once the first apply has run) |
| `adopt-user-pool` | `terraform import` of the user pool, then a backed-up rewrite of its `schema` in the new state | `--apply`, `--terraform-bin` |
| `apply` | Applies the checked adoption plan | `--apply`, `--accept-expiry KIND`, `--accept-change ADDRESS:RULE`, `--ignore-document KEY` (all repeatable), `--terraform-bin` |
| `restore-config` | Restores, as a new revision, each kept configuration profile the first deploy replaced with the module preset. Without a `fix-config` backup in the migration directory it checks every profile in the configuration table against its revision history | `--apply` |
| `detach` | Backs up the old state, then removes the adopted and kept resources from it | `--old-terraform-dir` (required), `--apply`, `--terraform-bin` |
| `check-destroy` | Nothing | `--destroy-plan` (`terraform show -json` of the old deployment's `terraform plan -destroy -out=<file>`) |

```bash
idp-cli terraform migrate-from-genai-idp-terraform plan --stack-name my-idp \
    --region us-west-2 --old-state old-idp.tfstate --admin-email admin@example.com
# Turn off the old agent-jobs table's time-to-live at least an hour before `apply`
# (see step 1a of the migration guide for finding the table's name):
aws dynamodb update-time-to-live --region us-west-2 --table-name <agent jobs table> \
    --time-to-live-specification Enabled=false,AttributeName=expiresAfter
idp-cli terraform migrate-from-genai-idp-terraform check-retention --stack-name my-idp --region us-west-2
idp-cli terraform migrate-from-genai-idp-terraform freeze --stack-name my-idp --region us-west-2 --apply --wait
idp-cli terraform migrate-from-genai-idp-terraform fix-config --stack-name my-idp --region us-west-2 --apply
idp-cli terraform migrate-from-genai-idp-terraform adopt-user-pool --stack-name my-idp --region us-west-2 --apply
# An hour or more after the time-to-live disable; without an agent jobs table, omit
# --accept-change:
idp-cli terraform migrate-from-genai-idp-terraform apply --stack-name my-idp --region us-west-2 \
    --accept-change module.idp.aws_dynamodb_table.agent_table:ttl-changed --apply
idp-cli terraform migrate-from-genai-idp-terraform restore-config --stack-name my-idp --region us-west-2 --apply
idp-cli terraform migrate-from-genai-idp-terraform detach --stack-name my-idp --region us-west-2 \
    --old-terraform-dir ./old-idp --apply
idp-cli terraform migrate-from-genai-idp-terraform check-destroy --stack-name my-idp \
    --region us-west-2 --destroy-plan destroy-plan.json
```

`plan` refuses, writing no adoption files, when the old state holds a resource that
holds data and has no verdict, or a resource of a type it does not know is safe to
destroy, and names each one. `apply` re-checks the earlier phases, then refuses a plan
in which any adopted resource is not imported in place, the user pool is not yet in
state or would lose a schema item, anything at all is replaced, destroyed or
forgotten, or an adopted resource (or a setting on a kept bucket) would lose a
protection such as point-in-time recovery, versioning or its KMS key. It lists every
other in-place change to those resources for you to read. `check-destroy` refuses
anything but the old deployment's destroy plan.

When `plan` was given `--terraform-assume-role-arn`, every later phase's own AWS calls
assume the same role (read back from the providers in `main.tf`), so they act in the
account Terraform deploys to.

---

### `bootstrap`

Bootstrap a configuration (and optional synthetic test set) from a plain-language
description — the scriptable equivalent of the web UI [Quick Start](./quick-start.md)
widget. Authors a document-class schema from your prompt (reusing a catalog match
when one fits), creates a config profile, and — when the document generator is
available — generates a small labeled synthetic test set attached to it.

**Usage:**
```bash
idp-cli bootstrap --prompt "<description>" [--stack-name <stack>] [OPTIONS]
```

**Example:**
```bash
idp-cli bootstrap \
    --prompt "Invoices with vendor name, invoice number, date, and total amount" \
    --stack-name my-idp-stack
```

**Local mode** — omit `--stack-name` to author and print the schema as JSON without
saving anything to a stack:
```bash
idp-cli bootstrap --prompt "Bank statements with account holder and transactions"
```

**Options:**
- `--prompt`, `-p`: **(required)** Natural-language description of the document type.
- `--stack-name`: Target CloudFormation stack. **Omit for local mode** (print schema, no save).
- `--class-name`: Document class name to use as the schema `$id` / document type.
- `--field-hint`: A field the schema must include. Repeatable: `--field-hint X --field-hint Y`.
- `--config-profile` (alias: `--config-version`): Existing configuration profile whose classes are searched for a template to adapt. Nothing is written to it.
- `--target-profile` (alias: `--target-version`): Configuration profile to create, or to add the class to (default: `bootstrap-<class>`). `default` and stack-managed profiles are refused.
- `--count`, `-c`: Number of synthetic documents to generate (default: `3`).
- `--threshold`: Generation quality threshold, 1–10 (default: `7`).
- `--augment`: Apply scan/fax-style image augmentation to generated documents.
- `--model-id`: Bedrock model id override for schema authoring / generation.
- `--model-lambda-hook-arn`: Send every catalog-matching and schema-authoring model
  call to this Lambda function (name must start with `GENAIIDP-`) instead of Bedrock;
  see [Lambda Hook Inference](./lambda-hook-inference.md). It implies
  `--model-id LambdaHook`, and any other `--model-id` with it is refused. The
  synthetic test set is skipped, with a message saying so, because the document
  generator calls Bedrock directly.
- `--region`: AWS region (optional).

**Note:** The created profile is **not** activated automatically (unlike the web UI
Quick Start). Activate it from **Configuration › View/Edit Configuration** in the UI
when you're ready to process documents with it. Synthetic generation is optional and
requires the Test Set Generator extension (deployed stack) or, locally, the separate
`seed-data` package (`pip install seed-data`), which
`pip install -e "lib/idp_common_pkg[synthesis]"` does not install; without it, the config is still
created and you can upload your own documents to build a test set. See the
[Quick Start guide](./quick-start.md) for the full workflow.

---

### `fit-check`

Run a folder of sample documents through a deployed stack and write a structured
fit report (`fit-report.json` and `fit-report.md`): per document its class, each
field's presence and confidence, the solution-profile limitations the run observed,
latency and an estimated cost. Without `--config-profile` it generates a **new**
configuration profile with Discovery (or Quick Start from `--description`) and never
changes the active one. See [Fit Check](./fit-check.md) for every option, the report
fields, and what is uploaded, kept and removed by `--cleanup`.

```bash
idp-cli fit-check --stack-name my-idp-stack --samples ./samples-to-check/ --cleanup
```

---

### `process` / `run-inference`

Process a batch of documents.

**Usage:**
```bash
idp-cli process [OPTIONS]
# or (deprecated alias)
idp-cli run-inference [OPTIONS]
```

**Document Source (choose ONE):**
- `--manifest`: Path to manifest file (CSV or JSON)
- `--dir`: Local directory containing documents
- `--s3-uri`: S3 URI in InputBucket
- `--test-set`: Test set ID from test set bucket

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--batch-id`: Custom batch ID (auto-generated if omitted, ignored with --test-set)
- `--batch-prefix`: Prefix for auto-generated batch ID (default: `cli-batch`). A generated batch ID is `<prefix>-<YYYYMMDD-HHMMSS>-<8 hex characters>`: the UTC time it was created, then a random suffix, so two batches started with the same prefix in the same second get different IDs. Pass `--batch-id` to choose the ID yourself.
- `--file-pattern`: File pattern for directory/S3 scanning (default: `*.pdf`)
- `--recursive/--no-recursive`: Include subdirectories (default: recursive)
- `--number-of-files`: Limit number of files to process
- `--config`: **Refused.** A configuration file is not applied to a batch submission, so passing one exits non-zero rather than running under the stack's existing configuration. Upload the file as a profile with [`config-upload`](#config-upload), then pass `--config-profile`.
- `--config-profile` (alias: `--config-version`): Configuration profile to use for processing (e.g., `default`, `lending`)
- `--config-revision`: Revision of `--config-profile` to pin (e.g. `7`). Omit it to process under the profile's current configuration; pinning reproduces exactly what that revision recorded
- `--context`: Context description for test run (used with --test-set, e.g., "Model v2.1", "Production validation")
- `--test-set-version`: Published version of `--test-set` to score the run against (e.g. `3`), the same pin as **Test set version** on the Test Studio run form ([Run pinning](./test-studio.md#run-pinning)). Omit it to score the set's current labels, including corrections still in progress. Only with `--test-set`; the stack refuses a version the set has not published. A published version with no stored labels (the web UI's run form marks it *No stored labels*) is scored against the current labels while the run records the version, and the command prints a warning before the run starts
- `--attribute KEY=VALUE` (repeatable) and `--attributes-file <json>`: [Document attributes](./document-attributes.md) stored with every document and returned with its results. Values given with `--attribute` are strings and override the file's value for the same key; a manifest's `attributes` column overrides both per row. An invalid set is refused before anything is uploaded. Not accepted with `--test-set`
- `--monitor`: Monitor progress until completion
- `--refresh-interval`: Seconds between status checks (default: 5)
- `--region`: AWS region (optional)

**A document shows as Queued before it has a tracking row.**

A document's tracking row is not written by the upload. The upload puts the
object in the input bucket, and EventBridge then invokes the queue sender, which
writes the row — asynchronously, so for the first seconds of a batch the status
lookup has no record of a document that is about to process normally.

Monitoring reports such a document as **Queued** for up to 60 seconds after the
batch was submitted. Past that it is reported as failed, with
`Document not found in tracking table`, which at that point means the document
really did not reach the pipeline — check the input bucket's EventBridge
notifications and the queue sender's logs. Set `IDP_NOT_FOUND_GRACE_SECONDS` to
widen or narrow the window.

⚠️ **This does not apply to [`status`](#status) for a single document**, which
answers immediately: a document id that is not in the table is reported missing
straight away rather than after a minute, so a typo or a document whose data
retention has elapsed does not look like a slow query.

**A document waiting for human review ends the monitor.**

With Review Routing on (`hitl.enabled: true`), a document that a routing rule
holds for review (with the built-in routing rules, one that raises a confidence
alert, for example) ends its first processing run as `HITL_IN_PROGRESS` and waits
for a reviewer. Nothing more happens to it until someone works it, so
`--monitor` counts it under **Awaiting Review** rather than **Running**, and
stops once no document is queued or running. The final summary says how many
documents are awaiting review, lists them, and says where to work them: the
web UI's review queues (**Home › Queues**, or **Review Studio › Review
Management** for an Admin). The document moves on when its review ends
(completed, rejected or sent back); run `idp-cli status --batch-id <id>`
afterwards to see the outcome.

**Test Set Integration:**
For test runs to appear properly in the Test Studio UI, use either:
- `--test-set`: Process test set directly by ID (recommended for test sets)
- `--manifest`: Use manifest file with populated baseline_source column for evaluation tracking

Other options (`--dir`, `--s3-uri`) are for general document processing but won't integrate with test studio tracking.

With `--test-set ... --monitor`, and with `status --batch-id <test run id>`, the run
is read from its record in the stack's tracking table, which needs
`dynamodb:GetItem` on that table. Until the run reaches a terminal status
(`COMPLETE`, `PARTIAL_COMPLETE`, `ABORTED` or `FAILED`), a document it has not
copied yet is shown as queued, so the monitor keeps waiting while the run is in
progress; press Ctrl+C to stop watching, and the run continues. See
[batch.get_status()](./idp-sdk.md#batchget_status).

`--monitor` shows document progress only. A test run is scored after its
documents finish, so a `--test-set` run ends, with or without `--monitor`, by
printing the [`test-result`](#test-result) command that reads its scores, which
takes the run's id as `--test-run-id`:

```bash
idp-cli test-result --stack-name my-stack --test-run-id fcc-example-test-20261225-042357 --wait
```

Every follow-up command the command prints (that one, and the `idp-cli status`
commands shown when a watch stops) names the same stack and, when the command
was given them, the same `--region` and `--profile` (see
[Printed commands name the same deployment](#printed-commands-name-the-same-deployment)).

**Examples:**

```bash
# Process from local directory
idp-cli process \
    --stack-name my-stack \
    --dir ./documents/ \
    --monitor

# Process from manifest with baselines (enables evaluation)
idp-cli process \
    --stack-name my-stack \
    --manifest documents-with-baselines.csv \
    --monitor

# Process from manifest with limited files
idp-cli process \
    --stack-name my-stack \
    --manifest documents-with-baselines.csv \
    --number-of-files 10 \
    --monitor

# Process test set (integrates with Test Studio UI - use test set ID)
idp-cli process \
    --stack-name my-stack \
    --test-set fcc-example-test \
    --monitor

# Process test set with limited files for quick testing
idp-cli process \
    --stack-name my-stack \
    --test-set fcc-example-test \
    --number-of-files 5 \
    --monitor

# Process test set with custom context (for tracking in Test Studio)
idp-cli process \
    --stack-name my-stack \
    --test-set fcc-example-test \
    --context "Model v2.1 - improved prompts" \
    --monitor

# Process S3 URI
idp-cli process \
    --stack-name my-stack \
    --s3-uri archive/2024/ \
    --monitor

# Process with specific configuration profile
idp-cli process \
    --stack-name my-stack \
    --dir ./documents/ \
    --config-profile lending \
    --monitor

# Process test set with configuration profile
idp-cli process \
    --stack-name my-stack \
    --test-set fcc-example-test \
    --config-profile lending \
    --context "Testing with the lending profile" \
    --monitor

# Score a test set run against published version 3 of its labels, under
# revision 7 of a profile, so a later run pinned the same way is comparable
idp-cli process \
    --stack-name my-stack \
    --test-set fcc-example-test \
    --test-set-version 3 \
    --config-profile lending \
    --config-revision 7 \
    --monitor
```

---

### `reprocess` / `rerun-inference`

Process existing documents again, starting at a step.

**Usage:**
```bash
idp-cli reprocess [OPTIONS]
# or (deprecated alias)
idp-cli rerun-inference [OPTIONS]
```

The stack does the work. For each document it checks that the document can start at
the step, clears the outputs the run will produce again and queues the run, so the
CLI, the SDK, the web UI's **Reprocess** dialog and the MCP tool offer the same steps
and refuse the same requests. See
[Reprocessing](./document-versions.md#reprocessing).

**Use Cases:**
- Test different classification or extraction configurations without re-running OCR
- Fix classification errors and reprocess extraction
- Run policy rule validation, summarization or evaluation again after a configuration change
- Finish documents that failed part-way (`--step resume`)

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--step` (required): The step the run starts at: `beginning` (alias `ocr`),
  `classification`, `extraction`, `assessment`, `policy_rule_validation`,
  `summarization`, `evaluation`, or `resume`, which starts each failed document at the
  first step it has no output for
- `--skip`: An optional step to leave out of the run (`assessment`,
  `policy_rule_validation`, `summarization`, `evaluation`); repeat for several. A
  skipped step keeps the output it has
- `--config-profile`: Configuration profile to process the documents under (default:
  the profile each document was processed with). A profile with a preprocessing hook
  or another processing mode starts at the beginning only. (`--profile` is the AWS
  profile on every command.)
- `--config-revision`: Revision of `--config-profile` to process the documents under
- **Document Source** (choose ONE):
  - `--document-ids`: Comma-separated document IDs
  - `--batch-id`: Batch ID to get all documents from
- `--force`: Skip confirmation prompt (useful for automation)
- `--monitor`: Monitor the documents this reprocess queued until they finish. A
  document the server refused is not watched, since its status is still that of its
  previous run. With `--document-ids` there is no batch, so if monitoring stops, the
  command it prints to check again is `idp-cli status --document-id <id>` for each
  document
- `--refresh-interval`: Seconds between status checks (default: 5)
- `--region`: AWS region (optional)

**Examples:**

```bash
# Start again at classification for specific documents
idp-cli reprocess \
    --stack-name my-stack \
    --step classification \
    --document-ids "batch-123/doc1.pdf,batch-123/doc2.pdf" \
    --monitor

# Run extraction again for a batch, without summarization and evaluation
idp-cli reprocess \
    --stack-name my-stack \
    --step extraction \
    --skip summarization --skip evaluation \
    --batch-id cli-batch-20251015-143000-7f3a9c1e \
    --monitor

# Finish documents that stopped part-way (skip confirmation - for CI/CD)
idp-cli reprocess \
    --stack-name my-stack \
    --step resume \
    --batch-id test-set \
    --force \
    --monitor
```

**What a start step does:**

| Step | The run does | Kept |
|------|--------------|------|
| `beginning` | Every step | Nothing: the output is cleared, except the version history |
| `classification` | Classification and every later step | OCR data (pages, images, text) |
| `extraction` | Extraction and every later step | OCR data, page classifications, section structure |
| `assessment` | Assessment and every later step | The extracted values |
| `policy_rule_validation` | Policy rule validation, Review Routing, summarization, evaluation | Extraction and assessment results |
| `summarization` | Review Routing, summarization, evaluation | The policy rule validation result as well |
| `evaluation` | Review Routing, evaluation | The summary as well |

`classification`, `extraction` and `assessment` are steps of Pipeline mode. For a
Blueprint-mode document `classification` and `extraction` mean the beginning, and
`assessment` is refused.

**Before it asks for confirmation**, the command prints what the run does to the
outputs a document has, once for Pipeline mode and once for Blueprint mode, because the
stack decides which mode a document is in: **What will be cleared and produced
again** (the output of the start step and of every later step) and **What will be
kept** (the outputs of the earlier steps, and of a step left out with `--skip`,
marked `(skipped)`). A step that does not exist in a mode is reported as refused for
documents of that mode. For `--step resume` it says that each document starts at the
first step it has no output for. `--force` skips the confirmation; the description
is still printed.

**Results.** After the summary each document is listed on its own line: queued, with
the step its run starts at, or not queued, with the stack's message and a reason code
(`RUN_IN_PROGRESS`, `OUTPUT_MISSING`, `STEP_NOT_IN_MODE`, `NOT_FAILED`,
`OTHER_PROFILE_BEGINNING_ONLY`, `MALWARE_GATE`, …). Each failure carries its own
message: a document the stack has no record of cannot start at a later step
(`OUTPUT_MISSING`), a document the malware gate refuses, or whose status could not be
read, is `MALWARE_GATE`, and a document whose file is not in the input bucket is
reported as not found there. A document that cannot be reprocessed does not stop the
others.

**Permissions.** The caller's credentials need `lambda:InvokeFunction` on the stack's
reprocess resolver function, and `cloudformation:DescribeStackResources` and
`cloudformation:DescribeStacks` on the stack, which is how the CLI finds the function.
A stack deployed from a release that has no such function is reported as such.

**Demo:**

https://github.com/user-attachments/assets/28deadbb-378b-42b7-a5e2-f929af9b0e41


---

### `status`

Check status of documents by batch ID, document ID, or search criteria.

**Usage:**
```bash
idp-cli status [OPTIONS]
```

**Document Source (choose ONE):**
- `--batch-id`: Batch identifier or PK substring to search for (searches tracking table)
- `--document-id`: Single document ID (check individual document)

**Optional Filters and Display:**
- `--object-status`: Only show documents whose current status is exactly this value, for example `COMPLETED`, `FAILED`, `QUEUED`, `RUNNING` or a step such as `OCR` or `EXTRACTING`. The accepted values are the statuses a document can be recorded with, and `idp-cli status --help` lists them. Without it, documents in every status are shown.
- `--show-details`: Show detailed document information in table format
- `--get-time`: Calculate and display timing statistics (processing time, queue time, total time)
- `--include-metering`: Include Lambda metering statistics (GB-seconds by stage) - requires `--get-time`

**Other Options:**
- `--stack-name` (required): CloudFormation stack name
- `--wait`: Wait for all documents to complete
- `--refresh-interval`: Seconds between status checks (default: 5)
- `--format`: Output format - `table` (default) or `json`
- `--region`: AWS region (optional)

A single document's status also shows its review, when it has one: the review status
(`in_review`, `complete` or `rejected`), **Review queue** (the queue's name),
**Routed by** (the routing rule that placed the document; see
[Review Routing](./review-routing.md)), **Reason** (what the reviewer is told: the
routing rule's [reason](./review-routing.md#the-reason) with the document's values
in it) and **Failed policy rules** (how many policy rules the document failed):

```
Review queue: Approvals
Routed by: rule 'Invoices over 1000'
Reason: Invoice total 1250.00 is over 1000. Check the total against the line items.
Failed policy rules: 1
FINAL STATUS: HITL_IN_PROGRESS | Duration: 84.2s | Exit Code: 2
```

Each line is printed only when the document has that value. The reason can hold
extracted values, so treat the output as document content.

**How --batch-id Works:**

The `--batch-id` option performs a PK substring search in the DynamoDB tracking table. This means:
- It searches for all documents where the PK (Primary Key) contains your search string
- You can search for exact batch IDs: `cli-batch-20251015-143000-7f3a9c1e`
- You can search for partial matches: `batch-123` finds all documents with "batch-123" in their path
- You can search across multiple batches: `invoice` finds all documents with "invoice" in their name

When the search finds no document and neither `--object-status` nor `--get-time` is
given, the command asks the SDK whether the id is a batch or a test run it knows,
and reports that batch's status, with its documents queued, instead of "No documents
found". That is the state of a test run whose files are not copied yet, or a batch
submitted moments ago.

**Examples:**

```bash
# Search for all documents in a batch (PK substring search)
idp-cli status \
    --stack-name my-stack \
    --batch-id cli-batch-20251015-143000-7f3a9c1e

# Search for documents across batches with partial match
idp-cli status \
    --stack-name my-stack \
    --batch-id batch-123

# Search for completed documents only
idp-cli status \
    --stack-name my-stack \
    --batch-id batch-123 \
    --object-status COMPLETED

# Search for failed documents with details
idp-cli status \
    --stack-name my-stack \
    --batch-id batch-123 \
    --object-status FAILED \
    --show-details

# Search with timing statistics
idp-cli status \
    --stack-name my-stack \
    --batch-id batch-123 \
    --object-status COMPLETED \
    --get-time

# Search with timing and Lambda metering data
idp-cli status \
    --stack-name my-stack \
    --batch-id test \
    --object-status COMPLETED \
    --get-time \
    --include-metering

# Check single document status
idp-cli status \
    --stack-name my-stack \
    --document-id batch-123/invoice.pdf

# Monitor documents until completion
idp-cli status \
    --stack-name my-stack \
    --batch-id batch-123 \
    --wait

# Get JSON output for scripting
idp-cli status \
    --stack-name my-stack \
    --batch-id batch-123 \
    --format json
```

**Timing Statistics:**

When using `--get-time`, the command calculates:
- **Processing Time**: WorkflowStartTime → CompletionTime (actual processing duration)
- **Queue Time**: QueuedTime → WorkflowStartTime (time waiting in queue)
- **Total Time**: QueuedTime → CompletionTime (end-to-end duration)

For each metric, you'll see:
- Average, Median, Min, Max, Standard Deviation, Total
- ObjectKey for min/max values (helps identify outliers)

With `--format json`, `--get-time` writes these statistics to stdout as one JSON object
instead of the tables: `processing_time`, `queue_time` and `total_time` (each with
`average`, `median`, `min`, `min_key`, `max`, `max_key`, `stdev` and `total`, in
seconds), `valid_count` and `missing_data_count`, plus `metering` and `metering_count`
when `--include-metering` is given. `success` is `false`, with an `error` message, when
no matching document has the timestamps the statistics need. The exit code is `0` in
either case, as it is for the table form. `--format json` is still ignored with
`--wait`.

**Lambda Metering:**

When using `--include-metering` with `--get-time`, you'll see GB-seconds usage by stage:
- Assessment, OCR, Classification, Extraction, Summarization
- Statistics: Average, Median, Min, Max, Std Dev, Total
- Cost estimates based on the arm64 AWS Lambda price in `us-east-1` ($0.0000133334 per GB-second), since every function in the solution is arm64

**Example Output with Timing:**

```bash
$ idp-cli status --stack-name my-stack --batch-id test-batch --object-status COMPLETED --get-time

Searching for documents with PK containing 'test-batch'...
✓ Found 25 matching documents

Timing Statistics:
  Valid documents: 25

Processing Time (WorkflowStartTime → CompletionTime):
┏━━━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ Metric   ┃ Value       ┃ ObjectKey                    ┃
┡━━━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ Average  │ 45.23s      │                              │
│ Median   │ 43.10s      │                              │
│ Minimum  │ 32.45s      │ test-batch/small-doc.pdf     │
│ Maximum  │ 78.90s      │ test-batch/large-doc.pdf     │
│ Std Dev  │ 12.34s      │                              │
│ Total    │ 18m 50.75s  │                              │
└──────────┴─────────────┴──────────────────────────────┘
```

**Programmatic Use:**

The command returns exit codes for scripting:
- `0` - Document(s) completed successfully
- `1` - Document(s) failed
- `2` - Document(s) still processing, waiting for human review, or the outcome could not be established

`--wait` returns once no document is queued or running, so a batch that is only
waiting on reviewers ends the wait. It exits `2` rather than `0` in that case,
because "every document completed" is not yet true; a batch with a failure still
exits `1`. `--format json` reports the count as `awaiting_review`, and the table
output's final line reads `AWAITING REVIEW (<n> awaiting review)`.

⚠️ **`--wait`, the polled table form and `--format json` all derive their code from the
same place.** A
batch that finished with failures exits `1` whether you polled it or waited on it; it
used to exit `0` when waited on. For a single document the code comes from the progress
bucket the SDK put it in, so the three forms cannot disagree about it. They did for four
document statuses — a redacted-and-superseded original, a document with no tracking row
past the window in which one could still arrive, and the two the malware gate refuses —
because `--format json` matched the status *string* against `COMPLETED`, `FAILED` and
`ABORTED` and answered `2` for anything else. Those four are terminal, and `2` is this
CLI's code for "still processing", so a script waiting for the code to stop being `2`
waited forever. Before this change
`--wait` exited `0` on
that batch while the poll exited `1`, which meant `idp-cli status --wait && deploy`
proceeded after a batch in which every document failed. If you have a script that
relied on `--wait` always exiting `0`, it will now stop on a failed batch — that is
the intended behaviour, but it is a change.

`--wait` also exits `2` when the watch ended without a verdict: a monitoring error, or
Ctrl-C. Nothing about the batch was measured on those paths, so `0` would assert a
success and `1` would report failures that may not exist.

`process --monitor` and `rerun --monitor` deliberately still exit `0` regardless of
what the monitored batch did. Their work is the submission, which succeeded; exiting
non-zero because 1 of 100 documents failed would stop `process --monitor &&
download-results` from collecting the 99 that worked. Ask for the batch's verdict with
`idp-cli status --batch-id <id>`, which answers exactly that.

**JSON Output Format:**

```bash
# Single document
$ idp-cli status --stack-name my-stack --document-id batch-123/invoice.pdf --format json
{
  "document_id": "batch-123/invoice.pdf",
  "status": "COMPLETED",
  "duration": 125.4,
  "start_time": "2025-01-01T10:30:45Z",
  "end_time": "2025-01-01T10:32:50Z",
  "num_sections": 2,
  "exit_code": 0
}

# A document held in a review queue also carries its review
$ idp-cli status --stack-name my-stack --document-id batch-123/big-invoice.pdf --format json
{
  "document_id": "batch-123/big-invoice.pdf",
  "status": "HITL_IN_PROGRESS",
  "duration": 84.2,
  "start_time": "2025-01-01T10:30:45Z",
  "end_time": "2025-01-01T10:32:09Z",
  "review_status": "in_review",
  "review_queue": "Approvals",
  "routed_by": "rule 'Invoices over 1000'",
  "routing_reason": "Invoice total 1250.00 is over 1000. Check the total against the line items.",
  "policy_failures": [
    {
      "rule_id": "invoice_controls.total_matches_lines",
      "policy": "invoice_controls",
      "name": "total_matches_lines",
      "reason": "The line items add up to 1200.00, not 1250.00.",
      "pages": [1]
    }
  ],
  "policy_failure_count": 1,
  "current_step": "HITL_IN_PROGRESS",
  "exit_code": 2
}

# Table output includes final status summary
$ idp-cli status --stack-name my-stack --document-id batch-123/invoice.pdf
[status table]

FINAL STATUS: COMPLETED | Duration: 125.4s | Exit Code: 0
```

`review_queue`, `routed_by`, `routing_reason`, `policy_failures` and
`policy_failure_count` are present only for a document that was placed in a review
queue and has that value. Once a review has ended, the status also shows the latest
[review result](./review-queues.md#review-results): the review result, the review
reason (with a reroute's target), the review note, who reviewed it and when, and the
earlier reviews. The note and the earlier reviews come from the document's review
status object, so they appear for a single document only. In `--format json` these
are `review_result`, `review_reason`, `review_reason_label`, `review_target`,
`review_note`, `reviewed_by`, `reviewed_at` and `review_results` (each earlier
result carries its own `review_queue`). `policy_failures` lists the first failed policy rules and
`policy_failure_count` counts all of them.

**Scripting Examples:**

```bash
#!/bin/bash
# Wait for document completion and check result
idp-cli status --stack-name prod --document-id batch-001/invoice.pdf --wait
exit_code=$?

if [ $exit_code -eq 0 ]; then
  echo "Document processed successfully"
  # Proceed with downstream processing
else
  echo "Document processing failed"
  exit 1
fi
```

```bash
#!/bin/bash
# Poll document status in script.
#
# Branch on `.exit_code`, not on `.status`. The code is 0 done, 1 failed, 2 not
# established yet, and it is decided from the progress bucket — so it covers every
# way a document can finish, including the terminal ones whose status string is
# neither COMPLETED nor FAILED (a redacted copy superseding the original, a refusal
# at the malware gate, a document that never acquired a tracking row). A loop
# comparing `.status` against those two literals never exits on any of them.
while true; do
  status=$(idp-cli status --stack-name prod --document-id batch-001/invoice.pdf --format json)
  code=$(echo "$status" | jq -r '.exit_code')

  if [ "$code" = "0" ]; then
    echo "Processing complete!"
    break
  elif [ "$code" = "1" ]; then
    # `error` is always present on a failure but can be an empty string: the
    # reason is the pipeline's, and some terminal states record none. jq's `//`
    # falls back on null and false only, so test for emptiness in the shell.
    reason=$(echo "$status" | jq -r '.error // ""')
    [ -n "$reason" ] || reason="no reason recorded"
    echo "Processing failed: $(echo "$status" | jq -r '.status') — $reason"
    exit 1
  fi

  sleep 5
done
```

---

### `download-results`

Download processing results to local directory.

**Usage:**
```bash
idp-cli download-results [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--batch-id`: Batch identifier (mutually exclusive with `--document-id`/`--run-id`)
- `--document-id`: Document object key — required with `--run-id` to download a specific [document version](document-versions.md)
- `--run-id`: Version run id (from `idp-cli list-versions`). Downloads the exact pinned S3 bytes of that processing run. Requires `--document-id`.
- `--output-dir` (required): Local directory to download to
- `--file-types`: File types to download (default: `all`)
  - Options: `pages`, `sections`, `summary`, `evaluation`, or `all`
- `--region`: AWS region (optional)

**Examples:**

```bash
# Download all results
idp-cli download-results \
    --stack-name my-stack \
    --batch-id cli-batch-20251015-143000-7f3a9c1e \
    --output-dir ./results/

# Download only extraction results
idp-cli download-results \
    --stack-name my-stack \
    --batch-id cli-batch-20251015-143000-7f3a9c1e \
    --output-dir ./results/ \
    --file-types sections

# Download evaluation results only
idp-cli download-results \
    --stack-name my-stack \
    --batch-id eval-batch-20251015 \
    --output-dir ./eval-results/ \
    --file-types evaluation

# Download a specific document VERSION (exact bytes of one processing run)
idp-cli download-results \
    --stack-name my-stack \
    --document-id loan-12345/package.pdf \
    --run-id 20250707T141530Z-exec-abc \
    --output-dir ./results/
```

**Output Structure:**

```
./results/
└── cli-batch-20251015-143000-7f3a9c1e/
    └── invoice.pdf/
        ├── pages/
        │   └── 1/
        │       ├── image.jpg
        │       ├── rawText.json
        │       └── result.json
        ├── sections/
        │   └── 1/
        │       ├── result.json          # Extracted structured data
        │       └── summary.json
        ├── summary/
        │   ├── fulltext.txt
        │   └── summary.json
        └── evaluation/                  # Only present if baseline provided
            ├── report.json              # Detailed metrics
            └── report.md                # Human-readable report
```

---

### `use-as-baseline`

Promote a processed document's output to the evaluation baseline — the
scriptable equivalent of the web UI's **More Actions › Use As Evaluation Baseline** (Admin, Author).
Copies the document's own output objects into the evaluation baseline bucket,
leaving out the outputs of any document stored beneath its key, and sets the
existing tracking record's `EvaluationStatus` to `BASELINE_AVAILABLE` (it never
creates a record). Runs synchronously (returns once the copy is complete). Unlike
the web UI action, it does not refuse a document that is still processing or one
belonging to a Test Studio run, so check those yourself.

Use this to capture a manually validated result as the "ground truth" that
future re-runs of the same document are evaluated against.

**Usage:**
```bash
idp-cli use-as-baseline [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--document-id` (required): Document object key (S3 key) of a processed document, e.g. `loan-12345/package.pdf`
- `--region`: AWS region (optional)

**Example:**

```bash
idp-cli use-as-baseline \
    --stack-name my-stack \
    --document-id loan-12345/package.pdf
```

The document must have finished processing (its output prefix must exist); the
caller's IAM credentials need read on the output bucket and write on the
evaluation baseline bucket and tracking table.

---

### `list-versions`

List the retained processing-run [versions](document-versions.md) of a document, newest first. Each successful run of a document is retained as a version whose output bytes are pinned by S3 object version; use a version's `Run ID` with `download-results --run-id` to fetch that exact version.

**Usage:**
```bash
idp-cli list-versions [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--document-id` (required): Document object key (its tracking id)
- `--region`: AWS region (optional)

**Example:**

```bash
idp-cli list-versions \
    --stack-name my-stack \
    --document-id loan-12345/package.pdf
```

Output is a table of `Run ID`, `Completed`, `Config Profile`, `Pages`, and `Files`. See the [Document Versions guide](document-versions.md) for how versioning works and the Web UI / API surfaces.

---

### `document-history`

Print a document's [History](human-review.md#review-history), newest first, a page at
a time: every upload, processing run, review event, review result and saved field
edit the server recorded, then the history the document recorded before durable
history existed, marked `(legacy)`. The entries, event codes and labels are the ones
**Reports › History** shows in the web UI, read through the SDK's
[`document.get_history()`](idp-sdk.md#documentget_history).

It runs with your AWS credentials, which a Cognito user's configuration-profile scope
does not limit. Entries can hold review notes and field values.

**Usage:**
```bash
idp-cli document-history [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--document-id` (required): Document ID (its S3 input key)
- `--kind`: `all` (default), `field_edits`, `review` (every review event) or
  `review_results` (the events that ended a review)
- `--limit`: Entries read per page (default 50, at most 200). A page can list fewer,
  because the limit bounds the entries read before `--kind` is applied
- `--next-token`: Continue from the token a previous page printed
- `--all`: Read every page
- `--json`: Print the result (`document_id`, `entries`, `next_token`) as JSON to
  stdout
- `--region`: AWS region (optional)

Without `--json` the entries are printed as a table (**Time**, **Event**, **By**,
**Details**, **Run or cycle**) on stderr, followed by `More entries: --next-token …`
when there are more. With `--json`, stdout holds only the JSON, so it can be piped;
everything else goes to stderr. An unknown kind, a bad token or a failed read prints
the error and exits 1.

**Examples:**
```bash
# The latest entries of a document
idp-cli document-history --stack-name my-stack --document-id batch/inv.pdf

# Every review result, with its reason and review note, as JSON
idp-cli document-history --stack-name my-stack --document-id batch/inv.pdf \
    --kind review_results --all --json
```

### `delete-documents`

Delete documents and all associated data from the IDP system.

**⚠️ WARNING:** This action cannot be undone.

**Usage:**
```bash
idp-cli delete-documents [OPTIONS]
```

**Document Selection (choose ONE):**
- `--document-ids`: Comma-separated list of document IDs (S3 object keys) to delete
- `--batch-id`: Delete all documents in this batch
- `--pattern`: Wildcard pattern to match document keys (e.g. `"batch-123/*.pdf"`, `"*invoice*"`)

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--status-filter`: Only delete documents whose current status is exactly this value (use with --batch-id or --pattern).
  - Accepts any status a document can be recorded with, for example `FAILED`, `COMPLETED` or `QUEUED`; `idp-cli delete-documents --help` lists them all.
  - A document still being processed carries the name of its current step, such as `RUNNING`, `OCR` or `EXTRACTING`. There is no `PROCESSING` status, and the option refuses that value.
- `--dry-run`: Show what would be deleted without actually deleting
- `--force`, `-y`: Skip confirmation prompt
- `--region`: AWS region (optional)

**What Gets Deleted:**
- Source files from input bucket, **every version** of the exact key. The input bucket is
  versioned, so the uploaded file is not kept as a recoverable noncurrent version; a
  deleted upload cannot be restored from the bucket afterwards.
- Processed outputs from output bucket, including every version (document version history)
- DynamoDB tracking records, including the document's run records and its
  [History](human-review.md#review-history) entries
- List entries in tracking table
- The document's review queue items (the item, its drafts and its history), on a
  stack with review queues

The input purge needs `s3:ListBucketVersions` on the input bucket and
`s3:DeleteObjectVersion` on its objects, in addition to the unversioned permissions. With
credentials that lack them, the upload is still removed the versionless way, so it is no
longer the current object, but versions the purge could not delete (all of them, if the
listing itself is refused) stay in the bucket, and the document is reported as failed with
the input bucket named. Use `--dry-run` first: nothing a delete
removes can be recovered.

Before deleting anything, each document's delete also lists `<key>/` in the input bucket
(`s3:ListBucket`), to find documents stored beneath the key, whose outputs share its
output prefix and are left alone. If that listing is refused, nothing of the document is
deleted and it is reported as failed, so the delete can be run again once the permission
is in place.

**Exit codes:** `No documents found for batch …` with exit 0 means the selector matched
nothing, and that is all it means. A failure while finding the documents — a throttled or
rejected table scan, a table that is not there — prints the cause and exits 1 instead of
reporting that there was nothing to delete.

A document is found by its tracking record's key, so one record whose `ObjectKey`
attribute is a number, null or missing is still
selected with the rest of its batch rather than failing the whole command, and a
warning in the log names it. A document with several processing runs is listed and
counted once.

**A delete that could not finish says so.** Each document's cleanup has several steps —
the input object, every output version, the tracking-list row, the run records, the
tracking record — and a step that fails is reported per document rather than being
reported as a completed delete. A transient throttle is retried first — four attempts, and no
further attempt starts once five seconds of retrying is spent — so what is reported is a
sustained failure rather than a momentary one.

Two things to expect when a delete is reported as failed:

- **The document's tracking record is kept on purpose** if its tracking-list row could
  not be cleared, because that record is what a retry needs to find the row. The document
  therefore still appears in the document list, while its input file and outputs may
  already be gone — so the entry can open a document whose content is no longer there.
  Run the same delete again: the retry picks up where the first attempt stopped.
- **`--dry-run` is unaffected** and still issues no delete of any kind.

A run in which **every** deletion failed also exits 1; it used to exit 0 after printing
"Deleted 0/2 document(s)", so an automated cleanup step reported success having deleted
nothing.

⚠️ A **partial** failure still exits 0. Read the per-document "Failed deletions:" list
rather than the exit code when some documents may have survived.

**Examples:**

```bash
# Delete specific documents by ID
idp-cli delete-documents \
    --stack-name my-stack \
    --document-ids "batch-123/doc1.pdf,batch-123/doc2.pdf"

# Delete all documents in a batch
idp-cli delete-documents \
    --stack-name my-stack \
    --batch-id cli-batch-20250123-091500-2b8e4d60

# Delete only failed documents in a batch
idp-cli delete-documents \
    --stack-name my-stack \
    --batch-id cli-batch-20250123-091500-2b8e4d60 \
    --status-filter FAILED

# Dry run to see what would be deleted
idp-cli delete-documents \
    --stack-name my-stack \
    --batch-id cli-batch-20250123-091500-2b8e4d60 \
    --dry-run

# Delete documents matching a wildcard pattern
idp-cli delete-documents \
    --stack-name my-stack \
    --pattern "batch-123/*.pdf"

# Delete all failed invoice documents across batches
idp-cli delete-documents \
    --stack-name my-stack \
    --pattern "*invoice*" \
    --status-filter FAILED

# Dry run with pattern to preview matches
idp-cli delete-documents \
    --stack-name my-stack \
    --pattern "*2024*" \
    --dry-run

# Force delete without confirmation
idp-cli delete-documents \
    --stack-name my-stack \
    --document-ids "batch-123/doc1.pdf" \
    --force
```

**Output Example:**
```
Connecting to stack: my-stack
Getting documents for batch: cli-batch-20250123-091500-2b8e4d60
Found 15 document(s) in batch
  (filtered by status: FAILED)

⚠️  Documents to be deleted:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  • cli-batch-20250123-091500-2b8e4d60/doc1.pdf
  • cli-batch-20250123-091500-2b8e4d60/doc2.pdf
  • cli-batch-20250123-091500-2b8e4d60/doc3.pdf
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Delete 3 document(s) permanently? [y/N]: y

✓ Successfully deleted 3 document(s)
```

**Use Cases:**
- Clean up failed documents after fixing issues
- Remove test documents from a batch
- Free up storage by removing old processed documents
- Prepare for reprocessing by removing previous results

---

### `generate-manifest`

Generate a manifest file from directory or S3 URI, or create a test set in the test set bucket.

**Usage:**
```bash
idp-cli generate-manifest [OPTIONS]
```

**Options:**
- **Source** (choose ONE):
  - `--dir`: Local directory to scan
  - `--s3-uri`: S3 URI to scan
- `--baseline-dir`: Baseline directory for automatic matching (only with --dir)
- `--output`: Output manifest file path (CSV) - optional when using --test-set
- `--file-pattern`: File pattern (default: `*.pdf`)
- `--case-sensitive/--no-case-sensitive`: Match `--file-pattern` exactly as written (default: `--no-case-sensitive`)
- `--recursive/--no-recursive`: Include subdirectories (default: recursive)
- `--region`: AWS region (optional)
- **Test Set Creation:**
  - `--test-set`: Test set name - creates folder in test set bucket and uploads files
  - `--stack-name`: CloudFormation stack name (required with --test-set)
  - `--force` / `-y`: Overwrite an existing test set without the confirmation prompt

**Examples:**

```bash
# Generate from directory
idp-cli generate-manifest \
    --dir ./documents/ \
    --output manifest.csv

# Generate with automatic baseline matching
idp-cli generate-manifest \
    --dir ./documents/ \
    --baseline-dir ./validated-baselines/ \
    --output manifest-with-baselines.csv

# Create test set and upload files (no manifest needed - use test set name)
idp-cli generate-manifest \
    --dir ./documents/ \
    --baseline-dir ./baselines/ \
    --test-set "fcc example test" \
    --stack-name IDP

# Create test set with manifest output
idp-cli generate-manifest \
    --dir ./documents/ \
    --baseline-dir ./baselines/ \
    --test-set "fcc example test" \
    --stack-name IDP \
    --output test-manifest.csv

# Refresh an existing test set from a script or CI job (asks nothing)
idp-cli generate-manifest \
    --dir ./documents/ \
    --baseline-dir ./baselines/ \
    --test-set "fcc example test" \
    --stack-name IDP \
    --force
```

**How `--file-pattern` selects documents:** the pattern is matched against each
file's **base name**, on both the `--dir` and the `--s3-uri` path, and the match
**ignores case**. So the default `*.pdf` selects `statement.PDF` and `Statement.Pdf`
as well, which is the point — a corpus exported from a system that uppercases
extensions used to produce a valid-looking manifest with no rows in it, at exit 0.
Case folding covers the whole pattern rather than an extension picked out of it, so
`Invoice*.pdf` also selects `INVOICE01.PDF`. Pass `--case-sensitive` for a pattern
whose case is deliberate — distinguishing an `Invoice-*.pdf` family from an
`invoice-*.pdf` one, say. A pattern containing a directory component
(`--file-pattern "sub/*.pdf"`) is **refused**: point `--dir` or `--s3-uri` at the
directory and use `--recursive` / `--no-recursive` to choose the depth.

On the `--dir` path, hidden files follow the usual shell rule and are excluded unless
the pattern itself starts with a dot. The `--s3-uri` path has **no** such rule — it
filters keys by base name only — so `--file-pattern "*"` against a test-set prefix
selects the `.uploading` marker object as though it were a document. Name the extension
you want rather than relying on `*` when scanning a bucket.

⚠️ `--file-pattern` on `process` and `run-inference` is a **different** scan, in
`idp_sdk`, and it is still case-sensitive. Pass the extension's actual case there, or
generate a manifest with this command and process that.

**How `--baseline-dir` is matched:** a baseline sub-directory must be named after the
document file it labels, **extension included** (`invoice.pdf/`, not `invoice/`). The
match uses the same rule as `--file-pattern`, so it ignores case unless
`--case-sensitive` is given, and `W2-A.PDF` is therefore labelled by `w2-a.pdf/`. Two
baseline directories differing only in case are **refused** as ambiguous. A baseline
directory matching no document is named and skipped rather than uploaded; if **no**
document matched a baseline, `--test-set` refuses before anything is cleared or
uploaded, and a manifest-only run warns and leaves `baseline_source` empty for you to
fill in.

**Test Set Creation:**
When using `--test-set`, the command:
1. Requires `--stack-name`, `--baseline-dir`, and `--dir`
2. Uploads input files to `s3://test-set-bucket/{test-set-id}/input/`
3. Uploads baseline files to `s3://test-set-bucket/{test-set-id}/baseline/`
4. Creates proper test set structure for evaluation workflows
5. Test set will be auto-detected by the Test Studio UI

**If the upload fails partway through,** the `.uploading` marker object the command
places under the test set's prefix is removed before it exits. That marker is what
stops the Test Studio resolver registering a folder that is still being filled, so a
marker left behind makes a folder invisible to the backend — and re-running the upload
does not clear it, because the new run writes it again. The command exits non-zero and
names what went wrong.

Be precise about what that leaves behind, because it is not nothing: the objects
uploaded before the failure **stay**, and with the marker gone the resolver may
register them as a partial, unlabeled set (a set with documents and no baselines is a
legitimate shape, so the backend cannot tell the two apart). That is deliberate —
re-running clears the prefix first, so the state is recoverable, whereas a surviving
marker made the folder invisible *permanently*. If you do not want the partial set
visible, delete the prefix before retrying.

In the one case where the marker itself cannot be deleted (an IAM policy with
`s3:PutObject` but not `s3:DeleteObject` on the test set bucket) the command **fails**
rather than reporting success, and the error names the S3 object to delete by hand.

**Overwriting an existing test set:** if the test set name already exists, everything
under its prefix — including the baselines a previous evaluation was scored against —
is deleted before the new files are uploaded, so the command asks for confirmation
first. Answer `y` to proceed, anything else to abort. Run non-interactively (a CI job,
a `make` target, stdin from `/dev/null`) there is no answer to read, and the command
**aborts with exit 1 and changes nothing**; pass `--force` to overwrite without the
prompt. Baselines cleared this way are not recoverable from the CLI.

Process the created test set:
```bash
# Using test set ID (from UI or after creation)
idp-cli process --stack-name IDP --test-set fcc-example-test --monitor

# Or using S3 URI to process input files directly
idp-cli run-inference --stack-name IDP --s3-uri s3://test-set-bucket/fcc-example-test/input/

# Or using manifest if generated
idp-cli run-inference --stack-name IDP --manifest test-manifest.csv
```

---

### `validate-manifest`

Validate a manifest file without processing.

**Usage:**
```bash
idp-cli validate-manifest [OPTIONS]
```

**Options:**
- `--manifest` (required): Path to manifest file to validate (CSV or JSON)

**Examples:**

```bash
# Validate a CSV manifest
idp-cli validate-manifest --manifest documents.csv

# Validate a JSON manifest
idp-cli validate-manifest --manifest documents.json
```

---

### `attributes`

Look documents up by a [document attribute](./document-attributes.md#looking-documents-up-by-attribute).
Every subcommand takes `--stack-name` and `--region`, and `--json` prints the
result to stdout.

| Command | What it does |
|---|---|
| `attributes indexed-keys [--set KEY ...] [--clear]` | Show the indexed keys, or replace them. Nothing is indexed by default |
| `attributes lookup --key KEY --value VALUE [--type string\|number\|boolean] [--limit N] [--next-token T]` | One page of the documents whose attribute holds the value. The type defaults to `string`; `42` as a number and `"42"` as a string are different values |
| `attributes backfill-index [--dry-run]` | Index documents ingested before a key was added, and drop entries for keys no longer indexed. Scans the whole tracking table |

```bash
idp-cli attributes indexed-keys --stack-name my-stack --set account_id
idp-cli attributes backfill-index --stack-name my-stack
idp-cli attributes lookup --stack-name my-stack --key account_id --value ACME-0042
```

### `list-batches`

List recent batch processing jobs.

**Usage:**
```bash
idp-cli list-batches [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--limit`: Maximum number of batches to list (default: 10)
- `--region`: AWS region (optional)

**Examples:**

```bash
# List last 10 batches (default)
idp-cli list-batches --stack-name my-stack

# List last 5 batches
idp-cli list-batches --stack-name my-stack --limit 5

# List with specific region
idp-cli list-batches --stack-name my-stack --limit 20 --region us-west-2
```

---

## Complete Evaluation Workflow

This workflow demonstrates how to process documents, manually validate results, and then reprocess with evaluation to measure accuracy.

### Step 1: Deploy Your Stack

Deploy an IDP stack if you haven't already:

```bash
idp-cli deploy \
    --stack-name eval-testing \
    --admin-email your.email@example.com \
    --max-concurrent 50 \
    --wait
```

**What happens:** CloudFormation creates ~120 resources including S3 buckets, Lambda functions, Step Functions, and DynamoDB tables. This takes 10-15 minutes.

---

### Step 2: Initial Processing from Local Directory

Process your test documents to generate initial extraction results:

```bash
# Prepare test documents
mkdir -p ~/test-documents
cp /path/to/your/invoice.pdf ~/test-documents/
cp /path/to/your/w2.pdf ~/test-documents/
cp /path/to/your/paystub.pdf ~/test-documents/

# Process documents
idp-cli run-inference \
    --stack-name eval-testing \
    --dir ~/test-documents/ \
    --batch-id initial-run \
    --monitor
```

**What happens:** Documents are uploaded to S3, processed through OCR, classification, extraction, assessment, and summarization. Results are stored in OutputBucket.

**Monitor output:**
```
✓ Uploaded 3 documents to InputBucket
✓ Sent 3 messages to processing queue

Monitoring Batch: initial-run
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
 Status Summary
 ─────────────────────────────────────
 ✓ Completed         3     100%
 ⟳ Running           0       0%
 ⏸ Queued            0       0%
 ✗ Failed            0       0%
 ◐ Awaiting Review   0       0%
```

---

### Step 3: Download Extraction Results

Download the extraction results (sections) for manual review:

```bash
idp-cli download-results \
    --stack-name eval-testing \
    --batch-id initial-run \
    --output-dir ~/initial-results/ \
    --file-types sections
```

**Result structure:**
```
~/initial-results/initial-run/
├── invoice.pdf/
│   └── sections/
│       └── 1/
│           └── result.json      # Extracted data to validate
├── w2.pdf/
│   └── sections/
│       └── 1/
│           └── result.json
└── paystub.pdf/
    └── sections/
        └── 1/
            └── result.json
```

---

### Step 4: Manual Validation & Baseline Preparation

Review and correct the extraction results to create validated baselines.

**4.1 Review extraction results:**

```bash
# View extracted data for invoice
cat ~/initial-results/initial-run/invoice.pdf/sections/1/result.json | jq .

# Example output:
{
  "attributes": {
    "Invoice Number": "INV-2024-001",
    "Invoice Date": "2024-01-15",
    "Total Amount": "$1,250.00",
    "Vendor Name": "Acme Corp"
  }
}
```

**4.2 Validate and correct:**

Compare extracted values against the actual documents. If you find errors, create corrected baseline files:

```bash
# Create baseline directory structure
mkdir -p ~/validated-baselines/invoice.pdf/sections/1/
mkdir -p ~/validated-baselines/w2.pdf/sections/1/
mkdir -p ~/validated-baselines/paystub.pdf/sections/1/

# Copy and edit result files
cp ~/initial-results/initial-run/invoice.pdf/sections/1/result.json \
   ~/validated-baselines/invoice.pdf/sections/1/result.json

# Edit the baseline to correct any errors
vi ~/validated-baselines/invoice.pdf/sections/1/result.json

# Repeat for other documents...
```

**Baseline directory structure:**
```
~/validated-baselines/
├── invoice.pdf/
│   └── sections/
│       └── 1/
│           └── result.json      # Corrected/validated data
├── w2.pdf/
│   └── sections/
│       └── 1/
│           └── result.json
└── paystub.pdf/
    └── sections/
        └── 1/
            └── result.json
```

---

### Step 5: Create Manifest with Baseline References

Create a manifest that links each document to its validated baseline:

```bash
cat > ~/evaluation-manifest.csv << EOF
document_path,baseline_source
/home/user/test-documents/invoice.pdf,/home/user/validated-baselines/invoice.pdf/
/home/user/test-documents/w2.pdf,/home/user/validated-baselines/w2.pdf/
/home/user/test-documents/paystub.pdf,/home/user/validated-baselines/paystub.pdf/
EOF
```

**Manifest format:**
- `document_path`: Path to original document
- `baseline_source`: Path to directory containing validated sections

**Alternative using auto-matching:**

```bash
# Generate manifest with automatic baseline matching
idp-cli generate-manifest \
    --dir ~/test-documents/ \
    --baseline-dir ~/validated-baselines/ \
    --output ~/evaluation-manifest.csv
```

---

### Step 6: Process with Evaluation Enabled

Reprocess documents with the baseline-enabled manifest. The accelerator will automatically run evaluation:

```bash
idp-cli run-inference \
    --stack-name eval-testing \
    --manifest ~/evaluation-manifest.csv \
    --batch-id eval-run-001 \
    --monitor
```

**What happens:** 
1. Documents are processed through the pipeline as before
2. **Evaluation step is automatically triggered** because baselines are provided
3. The evaluation module compares extracted values against baseline values
4. Detailed metrics are calculated per attribute and per document

**Processing time:** Similar to initial run, plus ~5-10 seconds per document for evaluation.

---

### Step 7: Download and Review Evaluation Results

Download the evaluation results to analyze accuracy:

**✓ Synchronous Evaluation:** Evaluation runs as the final step in the workflow before completion. When a document shows status "COMPLETE", all processing including evaluation is finished - results are immediately available for download.

```bash
# Download evaluation results (no waiting needed)
idp-cli download-results \
    --stack-name eval-testing \
    --batch-id eval-run-001 \
    --output-dir ~/eval-results/ \
    --file-types evaluation

# Verify evaluation data is present
ls -la ~/eval-results/eval-run-001/invoice.pdf/evaluation/
# Should show: report.json and report.md
```

**Review evaluation report:**

```bash
# View detailed evaluation metrics
cat ~/eval-results/eval-run-001/invoice.pdf/evaluation/report.json | jq .
```

**View human-readable report:**

```bash
# Markdown report with visual formatting
cat ~/eval-results/eval-run-001/invoice.pdf/evaluation/report.md
```

---

## Evaluation Analytics

The IDP Accelerator provides multiple ways to analyze evaluation results across batches and at scale.

### Query Aggregated Results with Athena

The accelerator automatically stores evaluation metrics in Athena tables for SQL-based analysis.

**Available Tables:**
- `evaluation_results` - Per-document evaluation metrics
- `evaluation_attributes` - Per-attribute scores
- `evaluation_summary` - Aggregated statistics

**Example Queries:**

```sql
-- Overall accuracy across all batches
SELECT 
    AVG(overall_accuracy) as avg_accuracy,
    COUNT(*) as total_documents,
    SUM(CASE WHEN overall_accuracy >= 0.95 THEN 1 ELSE 0 END) as high_accuracy_count
FROM evaluation_results
WHERE batch_id LIKE 'eval-run-%';

-- Attribute-level accuracy
SELECT 
    attribute_name,
    AVG(score) as avg_score,
    COUNT(*) as total_occurrences,
    SUM(CASE WHEN match = true THEN 1 ELSE 0 END) as correct_count
FROM evaluation_attributes
GROUP BY attribute_name
ORDER BY avg_score DESC;

-- Compare accuracy across different configurations
SELECT 
    batch_id,
    AVG(overall_accuracy) as accuracy,
    COUNT(*) as doc_count
FROM evaluation_results
WHERE batch_id IN ('config-v1', 'config-v2', 'config-v3')
GROUP BY batch_id;
```

**Access Athena:**
```bash
# Get Athena database name from stack outputs
aws cloudformation describe-stacks \
    --stack-name eval-testing \
    --query 'Stacks[0].Outputs[?OutputKey==`ReportingDatabase`].OutputValue' \
    --output text

# Query via AWS Console or CLI
aws athena start-query-execution \
    --query-string "SELECT * FROM evaluation_results LIMIT 10" \
    --result-configuration OutputLocation=s3://your-results-bucket/
```

**For detailed Athena table schemas and query examples, see:**
- [`../docs/reporting-database.md`](../docs/reporting-database.md) - Complete Athena table reference
- [`../docs/evaluation.md`](../docs/evaluation.md) - Evaluation methodology and metrics

---

### Use Agent Analytics in the Web UI

The IDP web UI provides an Agent Analytics feature for visual analysis of evaluation results.

**Access the UI:**

1. Get web UI URL from stack outputs:
```bash
aws cloudformation describe-stacks \
    --stack-name eval-testing \
    --query 'Stacks[0].Outputs[?OutputKey==`ApplicationWebURL`].OutputValue' \
    --output text
```

2. Login with admin credentials (from deployment email)

3. Navigate to **Analytics** → **Agent Analytics**

**Available Analytics:**
- **Accuracy Trends** - Track accuracy over time across batches
- **Attribute Heatmaps** - Visualize which attributes perform best/worst
- **Batch Comparisons** - Compare different configurations side-by-side
- **Error Analysis** - Identify common error patterns
- **Confidence Correlation** - Analyze relationship between assessment confidence and accuracy

**Key Features:**
- Interactive charts and visualizations
- Filter by batch, date range, document type, or attribute
- Export results to CSV for further analysis
- Drill-down to individual document details

**For complete Agent Analytics documentation, see:**
- [`../docs/agent-analysis.md`](../docs/agent-analysis.md) - Agent Analytics user guide

---

## Manifest Format Reference

### CSV Format

**Required Field:**
- `document_path`: Local file path or full S3 URI (s3://bucket/key)

**Optional Field:**
- `baseline_source`: Path or S3 URI to validated baseline for evaluation

**Note:** Document IDs are auto-generated from filenames (e.g., `invoice.pdf` → `invoice`)

**Examples:**

```csv
document_path
/home/user/docs/invoice.pdf
/home/user/docs/w2.pdf
s3://external-bucket/statement.pdf
```

```csv
document_path,baseline_source
/local/invoice.pdf,s3://baselines/invoice/
/local/w2.pdf,/local/validated-baselines/w2/
s3://docs/statement.pdf,s3://baselines/statement/
```

### JSON Format

```json
[
  {
    "document_path": "/local/invoice.pdf",
    "baseline_source": "s3://baselines/invoice/"
  },
  {
    "document_path": "s3://bucket/w2.pdf",
    "baseline_source": "/local/baselines/w2/"
  }
]
```

### Path Rules

**Document Type (Auto-detected):**
- `s3://...` → S3 file (copied to InputBucket)
- Absolute/relative path → Local file (uploaded to InputBucket)

**Document ID (Auto-generated):**
- From filename without extension
- Example: `invoice-2024.pdf` → `invoice-2024`
- Subdirectories preserved: `W2s/john.pdf` → `W2s/john`

**Baseline Source Type (Auto-detected):**
- Local path → the directory is uploaded recursively
- `s3://bucket/prefix/` → every object under the prefix is copied, keeping its
  directory shape. This is the form `generate-manifest --test-set` writes

⚠️ **A `baseline_source` naming a single S3 object copies nothing.** When
`idp-cli process --manifest` consumes the manifest, an `s3://` value is treated as a
**prefix** — a trailing `/` is appended if absent — so `s3://bucket/gt/invoice.json`
becomes a prefix that matches no object and the document is processed with no baseline
to score against. Point `baseline_source` at the directory holding the baseline files,
not at one of them.

**Important:**
- ⚠️ Duplicate filenames not allowed
- ✅ Use directory structure for organization (e.g., `clientA/invoice.pdf`, `clientB/invoice.pdf`)
- ✅ S3 URIs can reference any bucket (automatically copied)

---

## Advanced Usage

### Iterative Configuration Testing

Test different extraction prompts or configurations without redeploying the stack.
Upload each attempt to one profile — every upload cuts a new **revision** — and
process under that revision
([Iterating on one profile instead of many](#iterating-on-one-profile-instead-of-many)):

```bash
# Attempt 1: upload, then process under the revision it printed (here r1)
idp-cli config-upload --stack-name my-stack --config-file ./attempt-1.yaml \
    --config-profile tuning --revision-notes "baseline prompts"
idp-cli run-inference --stack-name my-stack --dir ./test-set/ --batch-id tuning-r1 \
    --config-profile tuning --config-revision 1 --monitor

# Download and analyze results
idp-cli download-results --stack-name my-stack --batch-id tuning-r1 --output-dir ./results-r1/

# Attempt 2: upload the change to the same profile, then process under its revision (here r2)
idp-cli config-upload --stack-name my-stack --config-file ./attempt-2.yaml \
    --config-profile tuning --revision-notes "improved extraction prompt"
idp-cli run-inference --stack-name my-stack --dir ./test-set/ --batch-id tuning-r2 \
    --config-profile tuning --config-revision 2 --monitor

# Compare in Athena
# SELECT batch_id, AVG(overall_accuracy) FROM evaluation_results 
# WHERE batch_id IN ('tuning-r1', 'tuning-r2') GROUP BY batch_id;
```

### Large-Scale Batch Processing

Process thousands of documents efficiently:

```bash
# Generate manifest for large dataset
idp-cli generate-manifest \
    --dir ./production-documents/ \
    --output large-batch-manifest.csv

# Validate before processing
idp-cli validate-manifest --manifest large-batch-manifest.csv

# Process in background (no --monitor flag)
idp-cli run-inference \
    --stack-name production-stack \
    --manifest large-batch-manifest.csv \
    --batch-id production-batch-001

# Check status later
idp-cli status \
    --stack-name production-stack \
    --batch-id production-batch-001
```

### CI/CD Integration

Integrate into automated pipelines:

```bash
#!/bin/bash
# ci-test.sh - Automated accuracy testing

# Run processing with evaluation
idp-cli run-inference \
    --stack-name ci-stack \
    --manifest test-suite-with-baselines.csv \
    --batch-id ci-test-$BUILD_ID \
    --monitor

# Download evaluation results
idp-cli download-results \
    --stack-name ci-stack \
    --batch-id ci-test-$BUILD_ID \
    --output-dir ./ci-results/ \
    --file-types evaluation

# Parse results and fail if accuracy below threshold
python check_accuracy.py ./ci-results/ --min-accuracy 0.90

# Exit code 0 if passed, 1 if failed
exit $?
```

---

### `stop-workflows`

Stop all running workflows for a stack. Useful for halting processing during development or when issues are detected.

Unless `--skip-purge` is given, it also aborts every document that has not started: those in `QUEUED`, and those in `MALWARE_SCANNING`, held at the malware-scanning gate, whose verdict would otherwise admit them after the purge. Each is set to `ABORTED` only if it is still in that status. See [Malware Scanning](malware-scanning.md#aborting-a-document-that-is-waiting-for-its-verdict).

**Usage:**
```bash
idp-cli stop-workflows [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--skip-purge`: Skip purging the SQS queue
- `--skip-stop`: Skip stopping Step Function executions
- `--region`: AWS region (optional)

**Examples:**

```bash
# Stop all workflows (purge queue + stop executions)
idp-cli stop-workflows --stack-name my-stack

# Only purge the queue (don't stop running executions)
idp-cli stop-workflows --stack-name my-stack --skip-stop

# Only stop executions (don't purge queue)
idp-cli stop-workflows --stack-name my-stack --skip-purge
```

---

### `load-test`

Run load tests by copying files to the input bucket at specified rates.

**Usage:**
```bash
idp-cli load-test [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--source-file` (required): Source file to copy (local path or s3://bucket/key)
- `--rate`: Files per minute (default: 100)
- `--duration`: Duration in minutes (default: 1)
- `--schedule`: CSV schedule file (minute,count) - overrides --rate and --duration
- `--dest-prefix`: Destination prefix in input bucket (default: load-test)
- `--config-profile` (alias: `--config-version`): Configuration profile to use for processing (default: active profile)
- `--region`: AWS region (optional)

**Examples:**

```bash
# Constant rate: 100 files/minute for 5 minutes
idp-cli load-test --stack-name my-stack --source-file samples/invoice.pdf --rate 100 --duration 5

# High volume: 2500 files/minute for 1 minute
idp-cli load-test --stack-name my-stack --source-file samples/invoice.pdf --rate 2500

# Use schedule file for variable rates
idp-cli load-test --stack-name my-stack --source-file samples/invoice.pdf --schedule schedule.csv

# Use S3 source file
idp-cli load-test --stack-name my-stack --source-file s3://my-bucket/test.pdf --rate 500

# Load test with a specific config profile
idp-cli load-test --stack-name my-stack --source-file samples/invoice.pdf --rate 100 --config-profile v2
```

**Schedule File Format (CSV):**
```csv
minute,count
1,100
2,200
3,500
4,1000
5,500
```

See `lib/idp_cli_pkg/examples/load-test-schedule.csv` for a sample schedule file.

---

### `remove-deleted-stack-resources`

Remove residual AWS resources left behind from deleted IDP CloudFormation stacks.

**⚠️ CAUTION:** This command permanently deletes AWS resources. Always run with `--dry-run` first.

> **Intended Use:** This command is designed for **development and test accounts** where IDP stacks are frequently created and deleted, and where the consequences of accidentally deleting resources or data are low. **Do not use this command in production accounts** where data retention is critical. For production cleanup, manually review and delete resources through the AWS Console.

**Usage:**
```bash
idp-cli remove-deleted-stack-resources [OPTIONS]
```

**How It Works:**

This command safely identifies and removes ONLY resources belonging to IDP stacks that have been deleted:

1. **Multi-region Stack Discovery** - Scans CloudFormation in every Region enabled for the account (read with `ec2:DescribeRegions`), or only in the Regions `--check-stack-regions` names. If the enabled Regions cannot be read, it scans the SDK's `IDP_REGIONS` list, removes no global resource, and reports that under **Stack Discovery** as an error (exit 1). Scanning every Region takes longer than scanning a few, and one enabled Region whose stacks cannot be listed (for example one a service control policy denies) refuses every global resource and makes the command exit 1. Limiting the scan with `--check-stack-regions` avoids both, but it is a trade, not a fix: a live stack in a Region left out whose name differs from a deleted one only in letter case then does not protect its global resources
2. **IDP Stack Identification** - A stack is an IDP stack only when its template Description begins with "AWS GenAI IDP Accelerator", which the root stack and its processing, API, knowledge base, discovery and workflows nested stacks carry (the Feature Platform's nested stack and extension stacks do not, and are not treated as IDP stacks), and which CloudFormation keeps for a deleted stack. The stack's name plays no part, so a stack of another solution is never treated as an IDP stack whatever it is called, and a deleted IDP stack is found whatever it was called
3. **Active Stack Protection** - Tracks both ACTIVE and DELETED stacks; resources from active stacks are NEVER touched. A live stack of any solution, not only an IDP one, protects the resources named after it, so a deleted IDP stack whose name another solution's live stack now holds has nothing removed by name
4. **Safe Cleanup** - Only targets resources belonging to stacks in DELETE_COMPLETE state
5. **Global Resource Check** - CloudFront distributions, response headers policies and IAM policies are global, and the S3 bucket listing is account-wide; all of them carry only the stack's name, and they are matched to stacks without regard to case (bucket names are lower case). So one is deleted only when every enabled Region's stacks were listed in full, which finds a live stack whose name differs from the deleted one only in letter case. With `--check-stack-regions` the Regions it leaves out are not listed; the command then says under **Stack Discovery**, as a warning, which enabled Regions were not checked, and a live stack there whose name differs only in case does not protect its global resources. In either case, before deleting one the command also asks every Region enabled for the account whether a stack of exactly that name still exists there. This protects a stack deleted in a scanned Region and recreated under the same name in one `--check-stack-regions` does not name. If any Region cannot be read, the resource is left in place and reported under **Errors** with the reason, and the command exits 1. A resource left because its stack still exists in another Region is a deliberate skip: it is recorded in the SDK result's `skipped` list and listed under **Skipped** in the CLI summary
6. **Incomplete or Missing Stack Listing** - If a Region's stack listing fails part-way (for example because CloudFormation throttled it), the stacks on the pages that were never read are unknown, and one of them may be a live stack holding the name of a deleted one. So nothing whose ownership depends on that Region is deleted, disabled or edited. A regional resource (a log group, DynamoDB table, logs resource policy entry, or an AppSync API left from before AppSync was removed) is refused when its own Region or a Region the deleted stack was recorded in could not be listed in full, or when its Region is not one of the `--check-stack-regions` at all. A network interface, which is attributed by the deleted stack's id rather than its name, is refused when its own Region could not be listed in full. A global resource (a CloudFront distribution or response headers policy, an IAM policy or an S3 bucket) is refused when any checked Region could not be listed in full, because the per-Region check in item 5 asks for the stack by its exact name, while resources are matched to stacks without regard to case. Each refused resource is listed under **Errors**, and so is the Region itself, under **Stack Discovery**, and the command exits 1. It exits 1 even when it found no deleted IDP stack, because a deleted stack may be on a page that was never read, so a partial scan cannot show there is nothing to clean. Re-run once the listing succeeds

**Safety Features:**
- Resources from ACTIVE stacks are protected and skipped
- Resources from UNKNOWN stacks (not verified as IDP) are skipped
- Interactive confirmation for each resource (unless --yes)
- Options: y=yes, n=no, a=yes to all of type, s=skip all of type
- --dry-run mode shows exactly what would be deleted

**Resources Cleaned:**
- CloudFront distributions and response header policies
- CloudWatch log groups in `--region`, in the shapes a deployment's log groups are named: `/<StackName>/lambda/<LogicalId>`, `/<StackName>/apigateway/...`, `/<StackName>/ecs/...` and `/<StackName>/codebuild/...` (left by releases 0.6.15 to 0.6.18), Lambda's `/aws/lambda/<function name>` for a function the templates name `<StackName>-<name>` or CloudFormation generated, CloudFormation's generated `<StackName>-<LogicalId>-<suffix>`, the Step Functions, WAF and Glue crawler groups, the `/aws/codebuild/<StackName>-webui-build` and pattern stack `-docker-build` groups CodeBuild created for releases before 0.6.15, and each of those for a nested stack. A log group is attributed to the longest name of a stack CloudFormation lists in that Region, live or deleted and of any solution, and only when the rest of its name is one that stack's own log groups have, so a live stack's group is never attributed to a deleted stack whose name is a prefix of the live one's. The Feature Platform's nested stack is not an IDP stack, so its groups are its root stack's and are deleted only when the root is deleted. A group an extension stack names after the main stack (`<MainStackName>-<FeatureId>-runtime-manager`, `<MainStackName>-feature-<FeatureId>-ingest`) belongs to the extension and is left alone, as are a standalone extension stack's own groups. A group whose stack CloudFormation no longer lists (about 90 days after its deletion) cannot be attributed and is left (a nested pattern stack's Lambda group or a Glue crawler group of that kind is listed under **Skipped**), as is API Gateway's `API-Gateway-Execution-Logs_<api id>/<stage>`, which names no stack, and a CodeBuild group of a project with a generated name. If `--region` is not one of the `--check-stack-regions`, or its stacks could not be listed, no log group is examined. A Region left out of `--check-stack-regions` is reported under **Errors** with exit 1 when the run found deleted IDP stacks to clean up, and otherwise the run stops at "No deleted IDP stacks found in the Regions checked" with exit 0; a Region whose listing failed makes the command exit 1 either way (item 6). Add the Region to `--check-stack-regions`, or re-run once its stacks can be listed
- AppSync APIs (leftovers from stacks created before AppSync was removed; current stacks create none)
- IAM policies
- CloudWatch Logs resource policy entries: the entries of the `AWSLogDeliveryWrite20150319` policy in `--region` whose log group is attributed to a deleted IDP stack by the same rule as the log groups above. An entry with a wildcard, or for another Region or account, is kept; a statement left with no entry is removed, and a policy left with none is deleted
- S3 buckets (automatically emptied before deletion)
- DynamoDB tables (PITR disabled before deletion), including the tables the nested
  stacks retain: the Feature Platform stack's `InstalledFeaturesTable` and the
  workflows stack's `WorkflowsTable`, `CasesTable` and `PoliciesTable`, each attributed
  to its root stack. A table named for a Terraform deployment or a nested template
  deployed as a stack of its own is left, because its name names no host stack
- Lambda network interfaces a stack deployed with `DeployInVPC=true` left in its VPC. Only an `available` interface is deleted, only when its description names exactly a function the deleted stack or one of its nested stacks held (read from CloudFormation by the stack's id, including functions an earlier update replaced), and only when that function no longer exists. An interface is never detached or selected by a name prefix. One still attached is listed under **Skipped** when the deleted stack that held its function was among those read, which needs the Region to have an `available` interface whose function no longer exists; a Region with none is not read further. Unlike the other resource types, this one is also read for a deleted deployment of a name a live stack holds again, because it matches by the deleted stack's id rather than by name; the live stack's interfaces are attached, or named for a function that exists, and are left. A stack read or a function check that AWS throttled is reported under **Errors**, so that the command exits 1 and can be re-run. The deleted stacks of a Region are read newest first and only until every orphaned interface there is attributed, so one interface no deleted IDP stack names, such as another solution's, makes it read every deleted IDP stack of the Region, resources and events, with adaptive retries; in December 2026 a dry run over an account holding about 1,300 deleted IDP stacks took about five minutes. What cannot be resolved, such as a stack whose functions could not be read or an orphaned interface no deleted IDP stack names, is listed under **Warnings**, which do not make the command exit 1. See [Network interfaces after a delete](deployment-private-network.md#network-interfaces-after-a-delete)

> **Note:** This command targets resources that remain in AWS after IDP stacks have already been deleted. These are typically resources with RetainOnDelete policies or non-empty S3 buckets that CloudFormation couldn't delete. All resources are identified by their naming pattern and verified against the deleted stack registry before deletion.

**Options:**
- `--region`: Primary AWS region for regional resources (default: us-west-2)
- `--profile`: AWS profile to use
- `--dry-run`: Preview changes without making them **(RECOMMENDED first step)**
- `--yes`, `-y`: Auto-approve all deletions (skip confirmations)
- `--check-stack-regions`: Comma-separated regions to check for stacks (default: every Region enabled for the account). Limiting it leaves the other Regions unchecked, which the summary reports under **Stack Discovery**

**Permissions:** discovery needs `ec2:DescribeRegions` and `cloudformation:ListStacks` in every Region it checks; a Region it cannot list is handled as described in item 6. Besides delete permissions for the resources it cleans, the global resource check needs `ec2:DescribeRegions` and `cloudformation:DescribeStacks` in every enabled Region. A `DescribeStacks` grant scoped to one Region counts as missing for the others. Without them, every CloudFront distribution, response headers policy, IAM policy and S3 bucket is left in place and reported as an error, and the command exits 1. The network interface cleanup needs `ec2:DescribeNetworkInterfaces`, `ec2:DeleteNetworkInterface`, `lambda:GetFunction`, `cloudformation:ListStackResources` and `cloudformation:DescribeStackEvents` in each scanned Region. Without `ec2:DescribeNetworkInterfaces` or `ec2:DeleteNetworkInterface` the Region's interfaces are reported under **Errors** and the command exits 1; without one of the other three the interfaces it cannot attribute are listed under **Warnings** and left.

**Examples:**

```bash
# RECOMMENDED: Always dry-run first to see what would be deleted
idp-cli remove-deleted-stack-resources --dry-run

# Interactive cleanup with confirmations for each resource
idp-cli remove-deleted-stack-resources

# Use specific AWS profile
idp-cli remove-deleted-stack-resources --profile my-profile

# Auto-approve all deletions (USE WITH CAUTION)
idp-cli remove-deleted-stack-resources --yes

# Check only some regions for stacks (the others are reported as not checked)
idp-cli remove-deleted-stack-resources --check-stack-regions us-east-1,us-west-2
```

**CloudFront Two-Phase Cleanup:**

CloudFront requires distributions to be disabled before deletion:
1. **First run:** Disables orphaned distributions (you confirm each)
2. **Wait 15-20 minutes** for CloudFront global propagation
3. **Second run:** Deletes the previously disabled distributions

**Interactive Confirmation:**

```
Delete orphaned CloudFront distribution?
  Resource: E1H6W47Z36CQE2 (exists in AWS)
  Originally from stack: IDP-P2-DevTest1
  Stack status: DELETE_COMPLETE (stack no longer exists)
  Stack was in region: us-west-2

  Options: y=yes, n=no, a=yes to all CloudFront distribution, s=skip all CloudFront distribution
Delete? [y/n/a/s]: 
```

**Important Limitation - 90-Day Window:**

CloudFormation only retains deleted stack information for approximately 90 days. After this period, stacks in `DELETE_COMPLETE` status are removed from the CloudFormation API.

This means:
- Resources from stacks deleted **within the past 90 days** → Identified and offered for cleanup
- Resources from stacks deleted **more than 90 days ago** → Not identified (silently skipped)

**Best Practice:** Run `remove-deleted-stack-resources` promptly after deleting IDP stacks to ensure complete cleanup. For maximum effectiveness, run this command within 90 days of stack deletion.

---

### `config-create`

Generate an IDP configuration template from system defaults.

**Usage:**
```bash
idp-cli config-create [OPTIONS]
```

**Options:**
- `--features`: Feature set (default: `min`)
  - `min`: classification and extraction only (simplest). It also writes `enabled: false` for summarization and evaluation, so those are switched off. It leaves **confidence scoring on**: confidence is configured under `extraction.confidence`, which comes with `extraction` at its default `mode: separate`. To turn it off, set `extraction.confidence.mode: off` in the generated file
  - `core`: the sections of min plus ocr. Unlike min, it does not turn summarization or evaluation off. Confidence scoring is configured under `extraction.confidence`, so it comes with `extraction`
  - `all`: every section at its default values, except `hitl`, `chat`, `rule_validation` and `routing`. ⚠️ On upload the file is merged over the stack's preset or the profile's current configuration, so **every setting it writes is reset to its default there**: `summarization` and `evaluation` are written `enabled: true`, for example, and switch back on where a preset turned them off. Without `--include-prompts` the long prompt fields are not written, so those keep the deployment's own values. Edit the file before uploading, or ask for only the sections you mean to change. Those sections are left out so that the reset does not also switch human review, the chat companion or rule validation on or off, or replace a profile's review routing rules with the built-in table. Name them explicitly to include them (`--features hitl`, or a comma-separated list of section names); a feature set cannot be combined with section names, so `all` plus one of them means listing every section
  - Or one or more section names, comma-separated: `summarization`, or `"classification,extraction,summarization"`. A single name and a list are read the same way. A name that is not a section of the configuration is **refused** with exit 1 and the list of valid sections, rather than dropped, and a feature set cannot be combined with section names
- No feature set writes a `classes` section. The system defaults define no document classes, and an empty `classes: []` uploaded over a profile would replace the profile's classes with none, so the key is left out and the profile keeps its own. `--features classes` on its own is refused for the same reason. Add your classes under a top-level `classes:` key
- The header comment of the generated file states which sections it copies, which it switches off, which it leaves out, and whether confidence scoring is on
- `--output`, `-o`: Output file path (default: stdout)
- `--include-prompts`: Include full prompt templates. By default the long `system_prompt`, `task_prompt` and `user_prompt` values are left out of the file, so they take whatever value the configuration is merged over: the system defaults when validating or deploying, or the stack's default (or the profile's current) configuration when uploading
- `--no-comments`: Omit explanatory header comments

**Examples:**

```bash
# Generate minimal config to stdout
idp-cli config-create

# Generate a config with every section except hitl, chat, rule_validation and routing
idp-cli config-create --features all --output full-config.yaml

# Custom section selection
idp-cli config-create --features "classification,extraction,summarization" --output config.yaml

# A single section
idp-cli config-create --features summarization
```

---

### `config-validate`

Validate a configuration file against system defaults and Pydantic models. Catches common configuration errors that cause silent pipeline failures. The file is merged over the defaults of the processing mode it states (`use_aws_blueprints: true` is Blueprint mode, anything else Pipeline mode), the same defaults `config-upload` validates against.

**Validation Checks:**
- **YAML/JSON Syntax** - Ensures file is well-formed
- **Schema Validation** - Validates against Pydantic models
- **Model IDs** - Verifies every Bedrock model ID the configuration names is in `config_library/pricing.yaml`: each section's model, the confidence, escalation, review-agent, chat, agent, discovery, rule-validation and evaluation models, the per-class `x-aws-idp-extraction-model`, `x-aws-idp-extraction-escalation-model` and `x-aws-idp-confidence-escalation-model` overrides, and the `model` in the `x-aws-idp-evaluation-method-config` of any field evaluated with `LLM`. `config-upload` runs the same check unless given `--no-validate`. An ID is compared as written, so one with surrounding spaces or in upper case is reported like any other typo. Embedding-model fields are not checked, because they also take Titan Multimodal Embeddings, which `pricing.yaml` does not price. A model named by an ARN whose underlying model cannot be determined offline is a warning rather than an error
- **Model Region** - With `--region`, errors on a model ID whose cross-Region inference-profile prefix that Region cannot call, such as an `eu.` profile for `us-east-1`, because every call made with it fails with `ValidationException`. In a `us-` Region only `us.` and `us-gov.` profiles pass, in an `eu-` Region only `eu.` profiles, and in a `ca-` Region only `us.` and `ca.` profiles; `global.` profiles and unprefixed IDs pass everywhere, and a Region outside those three families is not judged. In a GovCloud Region (`us-gov-*`) a `us.` profile is not refused, although GovCloud cannot call one. Only the model fields the file itself sets are checked, not the system defaults it inherits, and the embedding-model fields are checked here although the catalog check above skips them. Without `--region` the check does not run. `config-upload` runs it against the Region it finds the stack in
- **Placeholder Validation** - Ensures required placeholders are present in custom task_prompts:
  - `ocr.task_prompt` (bedrock only): Requires `{DOCUMENT_IMAGE}`
  - The task prompt of each classification call the strategy makes (for example `classification.combined.page.task_prompt`): Requires `{DOCUMENT_TEXT}` OR `{DOCUMENT_IMAGE}`. `{DOCUMENT_IMAGE}` may appear at most once (comments removed), because classification refuses the prompt otherwise. The prompt is checked as classification builds it: after the placeholder removal `modality.images: false` applies (every `{DOCUMENT_IMAGE}` is removed), and with the class-confidence block (`task_prompt_topk`, `task_prompt_verbalized` and their packet variants) added, so a `{DOCUMENT_IMAGE}` inside that block is counted as classification counts it. An empty prompt is checked as the shipped prompt classification sends in its place. The section-classification prompt is not checked under `method: decision_model` unless `low_confidence.on_low_confidence` is `llm`, because it is not sent otherwise
  - `extraction.task_prompt`: Requires `{DOCUMENT_TEXT}` OR `{DOCUMENT_IMAGE}`. `{DOCUMENT_IMAGE}` may appear at most once, because extraction refuses the prompt otherwise. The same limit is checked on the integrated-confidence extraction prompt when `extraction.confidence.mode` is `integrated`, and on each class's `x-aws-idp-extraction-task-prompt`. Each class's `x-aws-idp-extraction-task-prompt` must also contain `{DOCUMENT_TEXT}` OR `{DOCUMENT_IMAGE}` once comments are removed, because it replaces `extraction.task_prompt` for that class; the error names the class
  - `extraction.confidence.task_prompt` (unless `extraction.confidence.mode` is `off`): Requires `{EXTRACTION_RESULTS}`, and at least one of `{DOCUMENT_TEXT}`, `{OCR_TEXT_CONFIDENCE}` or `{DOCUMENT_IMAGE}`. `{DOCUMENT_IMAGE}` is not required on its own, because leaving it out is how the confidence pass is made text-only. A pre-0.6 `assessment.task_prompt` is checked at this path, where the migration moves it. `{DOCUMENT_IMAGE}` may appear at most once in the prompt the confidence pass sends — this prompt with comments removed, plus `extraction.geometry.task_prompt_bbox` when `extraction.geometry.mode` is `llm` or `llm_grounded` — because the pass refuses the document otherwise. An explicit empty prompt (`task_prompt: ""`, or one holding only a comment) is refused for the same reason. Both checks run in `integrated` mode too, where the separate pass still runs for some sections; leave the key out to use the system default
  - `summarization.task_prompt`: Requires `{DOCUMENT_TEXT}`, `{EXTRACTION_RESULTS}`
- **JSON Schema Fields** - Warns about non-standard fields (e.g., `data_type`)
- **Extraction mode** - Warns when the file sets `extraction.agentic.enabled: true` but `extraction.mode` resolves to `simple`, because the mode decides the extraction path and the document would run simple extraction. A file downloaded in full carries `mode: simple`, which is how this happens; the warning names `mode: advanced` as the setting to change. It is a warning, not an error
- **Pre-0.9 classification layout** - Warns when the file still uses the flat
  classification keys, naming the ones it converted, so you can save the nested
  form and keep it. A second warning appears for the one conversion that
  **changes behaviour**: a `maxPagesForClassification` page limit combined with
  boundary detection is converted to `sectionSplitting: disabled`, after which a
  short packet becomes one section where it used to be split. Both
  are warnings, not errors — the file is valid and will run.
- **OpenAI GPT-5.x compatibility** - Errors if an `openai.gpt-5.*` model is paired with **agentic extraction**, either as `extraction.model` or as a per-class `x-aws-idp-extraction-model` override. The escalation model is checked the same way — `extraction.validation.escalation_model` or a per-class `x-aws-idp-extraction-escalation-model` — when escalation can run, meaning validation is enabled and `extraction.validation.fail_action` is `escalate`. Extraction is agentic when `extraction.mode` is `advanced`, or, in a configuration that sets no `mode`, when `extraction.agentic.enabled` is `true`; `mode` wins when both are set. It also errors if one is used for **Discovery** (`discovery.*.model_id` / `discovery.rules.model`). These models run on the `bedrock-mantle` Responses API and cannot accept the Strands agent loop or whole-PDF document blocks. See [OpenAI GPT-5.x Models](openai-models.md).
- **xAI Grok compatibility** - Errors if `us.xai.grok-4.6` / `global.xai.grok-4.6` is used for **Discovery** (`discovery.*.model_id` / `discovery.rules.model`), because Grok rejects whole-PDF `document` blocks. Unlike GPT-5.x, Grok **is** valid for agentic extraction — it reaches Converse and supports tool use, so that pairing is deliberately allowed. See [xAI Grok Models](grok-models.md).
- **OpenAI GPT-6 Astra compatibility** - Errors if `us.openai.gpt-6-astra` / `global.openai.gpt-6-astra` is used for **Discovery** (`discovery.*.model_id` / `discovery.rules.model`), because Astra rejects whole-PDF `document` blocks. Like Grok — and unlike its GPT-5.x stablemates — Astra **is** valid for agentic extraction, since it reaches Converse and emits `toolUse`. The agentic check keys on the bedrock-mantle route rather than the `openai.` prefix, so one OpenAI model passes it and the others do not. See [OpenAI Models](openai-models.md#gpt-6-astra-converse).

**Usage:**
```bash
idp-cli config-validate [OPTIONS]
```

**Options:**
- `--config-file`, `-f` (required): Path to configuration file to validate
- `--show-merged`: Show the full merged configuration
- `--strict`: Fail validation if config contains unknown or deprecated fields
- `--region <region>`: The Region of the stack the file is for. A model ID that Region cannot call fails validation (see **Model Region** above)
- `--emit-migrated <path>`: Write the file converted to the current configuration format to `<path>`, headed by a comment naming the format version and the source file

**Examples:**

```bash
# Validate a config file
idp-cli config-validate --config-file ./my-config.yaml

# Show full merged config
idp-cli config-validate --config-file ./config.yaml --show-merged

# Strict mode (fails if config has unknown or deprecated fields — useful for CI/CD)
idp-cli config-validate --config-file ./config.yaml --strict

# Also refuse model IDs a us-east-1 stack cannot call
idp-cli config-validate --config-file ./config.yaml --region us-east-1
```

**Notes:**
- The `config-upload` command runs validation by default before uploading to protect production stacks.
- The command calls the SDK's `client.config.validate()` and, for `--emit-migrated`, `client.config.migrate()`, so the CLI and the SDK give the same verdict on a file. See [config.validate()](idp-sdk.md#configvalidate).
- Model ID validation requires `config_library/pricing.yaml`. Ensure `idp-cli` is run from the repository root, or set the `IDP_PROJECT_ROOT` environment variable to the repo root for validation to work correctly.

---

### `config-download`

Download configuration from a deployed IDP stack.

**Usage:**
```bash
idp-cli config-download [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--output`, `-o`: Output file path (default: stdout)
- `--format`: Output format - `full` (default) or `minimal` (only differences from defaults)
- `--config-profile` (alias: `--config-version`): Configuration profile to download (e.g., `default`, `lending`). If not specified, downloads the active profile
- `--config-revision`: Download an exact **revision** of that profile instead of its current configuration (e.g. `7`). Requires `--config-profile`. Fails if the revision is no longer retained, or if its body has expired under `DataRetentionInDays`, unless it is the profile's current published revision and the profile still provably holds that configuration, in which case it is rebuilt from the profile ([Retention](configuration-profiles.md#retention)), rather than silently returning the current configuration. The file is written in the current configuration format whichever release cut the revision, so it has the same shape as a download of the profile's current configuration ([Revision History](configuration-profiles.md#revision-history))
- `--region`: AWS region (optional)

**Examples:**

```bash
# Download full config from the active profile
idp-cli config-download --stack-name my-stack --output config.yaml

# Download a specific profile
idp-cli config-download --stack-name my-stack --config-profile lending --output config.yaml

# Download minimal config (only customizations)
idp-cli config-download --stack-name my-stack --format minimal --output config.yaml

# Print to stdout
idp-cli config-download --stack-name my-stack

# Download an exact revision — what an earlier run actually used
idp-cli config-download --stack-name my-stack --config-profile lending \
    --config-revision 7 --output r7.yaml
```

⚠️ **A profile that does not exist is refused.** A typo in
`--config-profile` used to exit 0 having written the YAML null document — so
`config-download --config-profile lendnig > config.yaml` left a file every downstream
step reads as an *empty* configuration, under an exit code that said it worked. All
three spellings (stdout, `--output`, `--format minimal`) now exit 1, name the profile
they could not find, and write no file. A script that swallowed the exit code and
carried on with the downloaded file will now be handed nothing instead of an empty
configuration.

**A minimal file states its processing mode.** `--format minimal` writes only what
differs from the system defaults of the profile's mode, and `config-upload` merges a
file over the stack's default profile when it creates a profile (or over the profile's
current configuration when the profile exists), so the file always carries
`use_aws_blueprints`, and in Blueprint mode `blueprint_service`, even where they equal
those defaults, and `notes`, which the two modes' defaults hold differently. Without
them a Blueprint-mode file uploaded as a new profile became a Pipeline-mode profile.
Every other value equal to the defaults takes the value of the configuration the file
is merged over; download `--format full` for an exact copy of a
profile. A Pipeline-mode minimal file carries `use_aws_blueprints: false`, so uploading
it over an existing Blueprint-mode profile switches that profile to Pipeline mode;
the upload result warns when it does, and removing the key from the file keeps the
profile's mode. `config-validate` and
`config-upload` both validate a file against the defaults of the mode it states.

---

### `config-upload`

Upload a configuration file to a deployed IDP stack.

> **Note:** Configurations with `managed: true` cannot be uploaded via CLI. Managed configurations are stack-controlled and automatically overwritten during stack updates. Remove `managed: true` from your configuration file before uploading.

**Usage:**
```bash
idp-cli config-upload [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--config-file`, `-f` (required): Path to configuration file (YAML or JSON)
- `--validate/--no-validate`: Validate config before uploading (default: validate)
- `--config-profile` (alias: `--config-version`) **(required)**: Configuration profile to update (e.g., `default`, `Production`). If the profile doesn't exist, it will be created automatically, from the `default` profile with the file applied over it. If the profile cannot be read (throttling, a network error, a stored profile that does not load), the upload is refused with exit 1 and nothing is written, rather than treating the profile as new and replacing its settings with the default profile's. Retry the upload; if the stored profile itself does not load, upload the file under a different profile name, which creates it from the `default` profile with the file applied over it, not from the profile that would not load. That does not help when the unreadable profile is `default` itself, which has to be repaired, because every new profile is built from it. An **empty** value is refused with exit 1 and nothing is written; it used to land the configuration on a key no profile listing can see, reported as "Configuration is now active!" with exit 0
- `--version-description`: Description for the configuration **profile** (persisted on the profile and overwritten by every save)
- `--revision-notes`: What this upload changed, recorded on the **revision** it cuts and shown as *Notes* in the revision history (e.g. `'raised topK to 20'`). Per-revision and immutable, unlike `--version-description`
- `--region`: AWS region (optional)

**Examples:**

```bash
# Upload config to the active profile
idp-cli config-upload --stack-name my-stack --config-file ./config.yaml --config-profile default

# Update an existing profile
idp-cli config-upload --stack-name my-stack --config-file ./config.yaml --config-profile Production

# Create a new profile with a description
idp-cli config-upload --stack-name my-stack --config-file ./config.yaml --config-profile NewProfile --version-description "Test configuration for new feature"

# Skip validation (use with caution)
idp-cli config-upload --stack-name my-stack --config-file ./config.yaml --no-validate
```

**Output:** on success the command prints the **revision** the upload produced,
with the flags to process under it:

```
✓ Configuration uploaded successfully

Configuration profile 'lending' updated!
Revision: r7
Process under it with: --config-profile lending --config-revision 7
```

Nothing is printed when the stack has no revision history. A save that changes
nothing records no new revision, so the number printed is then the revision
already current — which is still the correct one to pin.

**Warnings:** the command prints every warning once, under a `Warnings:` heading
on standard output. There are two kinds:

- When validation runs (the default), the same warnings
  [`config-validate`](#config-validate) reports for the file: for example an unread
  key, with the field it was probably meant to be, or a class whose prompt is too
  short for prompt caching to engage.
- What the saved configuration will not do although the upload is accepted: for
  example a routing rule that tests a policy rule result in a profile where policy
  rule validation is off or has no policies. Every upload is checked for these, not
  only one that changes the routing table. See
  [Warnings](./review-routing.md#warnings).

```
Warnings:
  ⚠ Routing table 'review-routing', rule 'compliance-check': this routing rule tests a policy rule result (failed_policy_rule_count), and policy rule validation is off for this profile or it has no policies, so the routing rule never matches.
```

They are non-fatal. The configuration is stored and the exit code stays 0. When
validation refuses the upload, the validation warnings are printed beside the
error, because an unread key is often the reason a value did not take. With
`--no-validate` the file is not validated, so only the second kind is printed.
Both commands print each warning exactly as written, so a key or value containing
square brackets is shown verbatim.

---

### `config-list`

List all configuration profiles in a deployed IDP stack.

**Usage:**
```bash
idp-cli config-list [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--region`: AWS region (optional)

**Examples:**
```bash
# List all configuration profiles
idp-cli config-list --stack-name my-stack
```

**Output:**
Shows a table with profile names, active status, the current **revision** (`Rev`),
creation/update timestamps, and descriptions. `Rev` is the revision each profile's
configuration currently reflects — the value to pass to `--config-revision`. It is
blank for a profile with no history.

---

### `config-revisions`

List the revision history of a Configuration Profile.

Every save of a profile cuts an immutable revision. This shows the ones still
retained: the last 20, plus anything labeled, pinned by a test run, or currently
in use. See [configuration-profiles.md](configuration-profiles.md#revision-history).

A listed revision is not necessarily one you can still download. A label or a
test-run pin keeps a revision listed, but every revision's body expires
`DataRetentionInDays` after it was cut, and after that only the profile's current
published revision can still be downloaded, and only while the profile provably
still holds that configuration ([Retention](configuration-profiles.md#retention)).

**Usage:**
```bash
idp-cli config-revisions [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--config-profile` (alias: `--config-version`) **(required)**: Profile whose history to list
- `--json`: Emit JSON instead of a table, for scripting
- `--region`: AWS region (optional)

**Examples:**
```bash
# Revision history of a profile
idp-cli config-revisions --stack-name my-stack --config-profile lending

# Machine-readable — e.g. pick the current revision
idp-cli config-revisions --stack-name my-stack --config-profile lending --json \
    | jq -r '.revisions[] | select(.published) | .revision'
```

**Output:** one row per retained revision, newest first, with `Rev`, which one the
profile currently reflects, when and by whom it was cut, its label and notes, and
**why it is exempt from pruning** (`labeled` / `test run`). A profile with no
history reports that and exits 0 — a profile untouched since the stack was
upgraded genuinely has none.

#### Iterating on one profile instead of many

`config-upload` (which prints the revision it produced), `config-revisions`, and
`--config-revision` on `config-download` / `process` / `run-inference` together
let an automated tuning loop keep **one** profile and track its attempts as
revisions:

```bash
# Upload attempt N and capture the revision it became
rev=$(idp-cli config-upload --stack-name my-stack --config-file attempt.yaml \
        --config-profile tuning-run-42 --revision-notes "raised topK to 20" \
      | sed -n 's/^Revision: r//p')

# Score exactly that revision
idp-cli run-inference --stack-name my-stack --test-set my-tests \
    --config-profile tuning-run-42 --config-revision "$rev" --monitor

# Later: retrieve the configuration that produced the best score
idp-cli config-download --stack-name my-stack --config-profile tuning-run-42 \
    --config-revision 7 --output best.yaml
```

Naming a new profile per attempt also works, but every one of them then appears in
the profile pickers and access-control scope lists of the whole deployment.

---

### `config-activate`

Activate a configuration profile in a deployed IDP stack.

**Automatic BDA Sync:** If the configuration profile has `use_aws_blueprints` enabled, this command will automatically sync the configuration to BDA (Bedrock Data Automation) before activation. This ensures BDA blueprints are up-to-date and matches the UI behavior.

**Usage:**
```bash
idp-cli config-activate [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--config-profile` (alias: `--config-version`) **(required)**: Configuration profile to activate
- `--region`: AWS region (optional)

**Examples:**
```bash
# Activate a specific profile
idp-cli config-activate --stack-name my-stack --config-profile v2

# Activate the default profile
idp-cli config-activate --stack-name my-stack --config-profile default
```

**Behavior:**
1. Validates the configuration profile exists
2. If `use_aws_blueprints` is enabled in the configuration:
   - Syncs IDP document classes to BDA blueprints
   - Creates a new BDA project if none exists
   - Updates BDA sync status
3. Activates the configuration profile
4. All new document processing will use this configuration

**Note:** If BDA sync fails (when `use_aws_blueprints` is enabled), the activation will be aborted to prevent processing errors.

**An aborted activation can still have left a blueprint behind.** The BDA sync this
command runs is the same replace-mode sync as
[`config-sync-blueprints`](#config-sync-blueprints), so the same thing can happen: a blueprint removed
from the BDA project that could not then be deleted. The deletes happen whatever became
of the document classes, which makes an aborted activation the outcome most likely to
have left one. Those ARNs are printed whether the activation succeeded or failed, and
they are not counted as failed classes — the remedy is the orphaned-blueprint cleanup,
[`config-sync-blueprints --direction cleanup-orphaned`](#--direction-cleanup-orphaned), not a
re-run of this command. See the `config-sync-blueprints` section for the full explanation.

**Notes:**
- Sets the specified profile as active for all new document processing
- Profile must exist (use `config-list` to see available profiles)

---

### `config-delete`

Delete a configuration profile from a deployed IDP stack.

**Usage:**
```bash
idp-cli config-delete [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--config-profile` (alias: `--config-version`) **(required)**: Configuration profile to delete
- `--force`: Skip confirmation prompt
- `--region`: AWS region (optional)

**Examples:**
```bash
# Delete a profile with confirmation
idp-cli config-delete --stack-name my-stack --config-profile old-profile

# Delete without confirmation prompt
idp-cli config-delete --stack-name my-stack --config-profile old-profile --force
```

**Restrictions:**
- Cannot delete the 'default' configuration profile
- Cannot delete the currently active profile (activate another profile first)
- Cannot delete a profile that a configuration prefix mapping or attribute mapping
  names, enabled or disabled: delete or repoint the mapping first. The refusal and its
  message are the Web UI's, and a profile whose mappings cannot be read is refused too
- Includes confirmation prompt unless `--force` is used
- Unlike the Web UI, it can delete a stack-managed profile, after a warning

**What Happens:**
1. Deletes the profile and its revision history
2. If the profile links a Bedrock Data Automation or Textract Insights project that this
   deployment created for it, and no other profile links that project, deletes the
   project, and then each of its blueprints whose name starts with the stack name and that
   no other project uses. A project that is only linked is left in place
3. Prints what happened to the project and its blueprints, worded as the Web UI reports
   it; anything that could not be read or deleted is left in place and printed as a warning

The project and blueprint handling is the Web UI's (`idp_common.blueprints.profile_delete`),
run with your AWS credentials, which therefore need what the Web UI's resolver role has
for it: `bedrock:GetDataAutomationProject`, `bedrock:DeleteDataAutomationProject`,
`bedrock:ListBlueprints` and `bedrock:DeleteBlueprint` for a Bedrock Data Automation
project, or `textract:GetProject`, `textract:DeleteProject`, `textract:ListBlueprints`
and `textract:DeleteBlueprint` for a Textract Insights project. Without them the profile
is still deleted, and the project or its blueprints are left in place with a warning.
The Web UI's refusal of a stack-managed profile is the one refusal not applied here: such
a profile is deleted after a warning. For full details on configuration profiles, see
[configuration-profiles.md](configuration-profiles.md).

---

### `config-routing-export` and `config-routing-import`

Convert one of a configuration's [routing](./review-routing.md) tables to DMN XML
and back. Both work on local files: no stack is read and no AWS call is made.

```bash
# Write the Review Routing table of a configuration file as DMN (1.5 by default)
idp-cli config-routing-export --config-file ./config.yaml --output routing.dmn
idp-cli config-routing-export -f ./config.yaml -o routing.dmn --dmn-version 1.3

# Write a table at a hook point, by its id
idp-cli config-routing-export -f ./config.yaml -o after-ocr.dmn --table-id ocr-quality

# Read a DMN file as a routing section, and upload it to a profile
idp-cli config-routing-import --dmn-file routing.dmn --output routing.yaml
idp-cli config-upload --stack-name my-stack \
    --config-file routing.yaml --config-profile claims

# Replace one table and keep the profile's other tables
idp-cli config-routing-import --dmn-file after-ocr.dmn \
    --config-file ./config.yaml --output routing.yaml
```

`config-routing-export` writes the Review Routing step's table, or the table
`--table-id` names. `config-routing-import` writes a configuration file that holds
only the `routing` section (YAML, or JSON when the name ends in `.json`; `-` writes
YAML to stdout). The table keeps the id in the file, or takes the one `--table-id`
gives. Uploading the file replaces the profile's routing section. With
`--config-file`, the section is that file's, with the imported table in place of the
one with its id, so the profile keeps its other tables. A section with no table at the
Review Routing step runs the
[built-in routing rules](./review-routing.md#the-built-in-routing-rules) there. The queues the rules name
are checked when the file is uploaded. A DMN file the importer cannot represent is
refused with the construct it stopped at; see
[DMN XML export and import](./review-routing.md#dmn-xml-export-and-import).

---

### `review-queues`

Administer the production [review queues](./review-queues.md) (`list`, `create`,
`update` and `delete`) and read their [questionnaire](./review-queues.md#questionnaires)
results (`result`, `results` and `questionnaire`). The commands invoke the stack's review queues resolver function
with the caller's credentials, which need `lambda:InvokeFunction` on it and
`cloudformation:DescribeStackResources` and `cloudformation:DescribeStacks` on the
stack.

```bash
# List the queues (--json for scripting; --limit and --next-token page through them)
idp-cli review-queues list --stack-name my-stack

# Create a queue and list two Annotators on it
idp-cli review-queues create --stack-name my-stack \
    --id approvals --name Approvals \
    --annotator ana@example.com --annotator ben@example.com

# Replace a queue's definition from a file; options given with it override it
idp-cli review-queues update --stack-name my-stack --file approvals.yaml --disabled

# Give a queue a reroute reason, so a reviewer can hand a document to another team
idp-cli review-queues update --stack-name my-stack --id approvals \
    --rerouted-reason fraud_team "Reroute to Fraud team" "Fraud team"

# Delete a queue; the documents in it move to the Default queue
idp-cli review-queues delete --stack-name my-stack --id approvals --yes

# Give a queue a questionnaire, keep the extracted data read-only, hide the pages
idp-cli review-queues update --stack-name my-stack --file approvals.yaml \
    --questionnaire-file approvals-questions.yaml \
    --extracted-data view_only --document-pages not_shown

# A document's review results (a JSON list, oldest first), one review's result,
# and the questionnaire version a result answers
idp-cli review-queues results --stack-name my-stack --object-key claims/acme-0042.pdf
idp-cli review-queues result --stack-name my-stack \
    --object-key claims/acme-0042.pdf --cycle-id 1762944128000a3f9c2e1
idp-cli review-queues questionnaire --stack-name my-stack --queue approvals --version 3
```

`create` and `update` take the definition from `--file` (YAML or JSON), from options
(`--id`, `--name`, `--description`, `--priority`, `--time-limit-minutes`, `--annotator`,
`--checklist-item`, `--reject-reason`, `--release-reason`, `--accepted-reason KEY LABEL`,
`--rerouted-reason KEY LABEL TARGET`, `--no-accepted-reasons`, `--no-rerouted-reasons`,
`--enabled` / `--disabled`), or both; the reason options repeat. Only the id is
required to create a queue. An update replaces the definition: a setting left out is
reset to its default, except Enabled, the reason lists, the questionnaire, and the
extracted-data and document-pages settings, which keep their stored values.
`--no-accepted-reasons` and `--no-rerouted-reasons` clear those lists. See
[Creating a queue](./review-queues.md#creating-a-queue) for what each list does.
`update --expected-version <n>` refuses the update if the queue has been written since
it was at version `n` (the `version` that `review-queues list --json` shows), so two
editors cannot overwrite each other unnoticed; without it the update replaces
whatever is stored.

Three options set a queue's questionnaire. `--questionnaire-file` takes a YAML or
JSON file holding a mapping with a `questions` list, each question in the shape
[Questionnaires](./review-queues.md#questionnaires) describes (a question with no
`key` gets one from its label). A changed set of questions is saved as the next
version, and the server refuses an invalid one with `BAD_QUESTIONNAIRE`, naming what
is wrong. `--extracted-data` is `edit`, `view_only` or `hidden`, and
`--document-pages` is `shown` or `not_shown`. A definition file may carry the same
three settings (`questionnaire`, `extracted_data` or `extractedData`,
`document_pages` or `documentPages`); an option overrides the file.

```yaml
# approvals-questions.yaml
questions:
  - label: Approve this name change?
    type: yes_no
    required: true
  - label: Why not?
    type: choice
    choices:
      - label: Name doesn't match the account
      - label: Document unreadable
    show_when: {question: approve_this_name_change, operator: is, values: [false]}
```

`result`, `results` and `questionnaire` print JSON to stdout and nothing else there:
a result (or `null` when that review saved no result), a list of results, or a
questionnaire version. A result is the JSON object
[The result](./review-queues.md#questionnaires) shows. Its answers are what a person
typed or chose, so treat them as data. The CLI reads results but cannot submit
answers, complete or reject a review: people do that in the web UI or through the
REST API.

A profile's routing rules name a queue by its id, and a save is refused when a
routing rule names a queue the stack does not have, so create the queue first.
See [Review Routing](./review-routing.md).

---

### `test-result`

Get test results for a specific Test Studio test run with automatic evaluation triggering.

**Usage:**
```bash
idp-cli test-result [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--test-run-id` (required): Test run ID to retrieve results for
- `--wait`: Wait for evaluation to complete (polls until metrics are calculated)
- `--timeout`: Timeout in seconds when using `--wait` (default: 600)
- `--output-dir`: Directory to save results as JSON file. The file is the complete
  response and includes the configuration the run captured, under `config`; without
  `--output-dir` the command does not fetch the configuration
- `--region`: AWS region (optional)

The summary names the **Test Set Version** the run was pinned to (or `current labels`,
with the draft version when an annotation transition was open) and, for a run started
under a configuration profile, the **Configuration** profile and revision it ran under, so two runs can be checked for the same
version before they are compared (see `--test-set-version` on
[`process`](#process--run-inference)). A run pinned to a version with no stored labels
was scored against the current labels all the same, and the run record does not show
it; `process` warns about such a version when the run starts.

**Examples:**
```bash
# Get results immediately (may show "EVALUATING" status if metrics not ready)
idp-cli test-result \
  --stack-name my-stack \
  --test-run-id fake-w2-20260409-123456

# Wait for evaluation to complete (recommended for CI/CD)
idp-cli test-result \
  --stack-name my-stack \
  --test-run-id fake-w2-20260409-123456 \
  --wait --timeout 900

# Save results to JSON file
idp-cli test-result \
  --stack-name my-stack \
  --test-run-id fake-w2-20260409-123456 \
  --wait --output-dir ./results
```

**Exit codes:** `1` when the run's `status` is `FAILED`, or when any file failed
whatever the status is (a `PARTIAL_COMPLETE` run with failures exits `1`). `0`
otherwise, which includes the in-flight states — `EVALUATING`, `IN_PROGRESS`, `QUEUED` —
and, for now, `ABORTED` with no failed files. Read the printed `Status:` line rather
than the exit code if you need to distinguish "passed" from "has not finished". The
results are printed before the exit either way, so you still get the accuracy figures
for a failed run.

⚠️ This command used to exit `0` for a run with `status="FAILED"` and every file
failed, exactly like a clean pass, so `idp-cli test-result ... && deploy` proceeded on a
failed evaluation. A CI job that relied on that will now stop, which is the point.

**Output:**
- Overall accuracy, precision, recall, F1 score
- Total cost
- Files completed/failed
- Created/completed timestamps
- JSON file: `<test-run-id>-result.json` (when `--output-dir` specified)

**Behavior:**
- Triggers lazy evaluation if metrics not yet calculated (first call after test run completes)
- Polls Lambda every 10 seconds when `--wait` is used
- Returns complete test run data including field-level metrics and cost breakdown

---

### `abort-test-run`

Abort one or more running Test Studio test runs. Stops all document processing workflows and preserves results from completed documents.

**Usage:**
```bash
idp-cli abort-test-run [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--test-run-ids` (required): Comma-separated list of test run IDs to abort
- `--force` / `-y`: Skip confirmation prompt
- `--region`: AWS region (optional)

**Examples:**
```bash
# Abort a single test run
idp-cli abort-test-run \
  --stack-name my-stack \
  --test-run-ids "fake-w2-20260409-123456"

# Abort multiple test runs
idp-cli abort-test-run \
  --stack-name my-stack \
  --test-run-ids "run1,run2,run3"

# Skip confirmation prompt
idp-cli abort-test-run \
  --stack-name my-stack \
  --test-run-ids "fake-w2-20260409-123456" \
  --force
```

**Output:**
- Success/failure count for each test run
- Error details for failed aborts (e.g., test run not found, already completed)
- Confirmation prompt unless `--force` is used

**Behavior:**
- Only test runs with status **QUEUED** or **RUNNING** can be aborted
- Completed documents are preserved with their evaluation results
- Test run status is updated to **ABORTED**
- Metrics are calculated for any completed documents
- Document workflows are stopped via Step Functions execution abort

**Limitations:**
- Cannot abort test runs with status **EVALUATING**, **COMPLETE**, **PARTIAL_COMPLETE**, or **FAILED**
- The abort operation waits up to 25 seconds for documents to reach terminal state

---

### `clean-test-run-reporting`

Remove the reporting rows of Test Studio runs that were deleted before deleting a run removed them. Deleting a run now deletes its rows from the reporting database; a run deleted by an earlier release left them in place.

The command lists the stack's reporting bucket and selects each object whose documents all belong to a folder named like a test run (`<test set>-YYYYMMDD-HHMMSS`) that has no run record. The document comes from the object's file name, or, for a name an earlier release gave it or the `~h` digest form a very long id takes, from the object's rows. Without `--apply` it only reports what it found.

**Usage:**
```bash
idp-cli clean-test-run-reporting [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--since`: Only look at reporting partitions on or after this date (`YYYY-MM-DD`)
- `--until`: Only look at reporting partitions on or before this date (`YYYY-MM-DD`)
- `--apply`: Delete the objects found; without it nothing is deleted. Without `--force` it first lists the folders it treats as deleted runs and the number of objects, then asks
- `--force` / `-y`: Skip the confirmation prompt with `--apply`
- `--region`: AWS region (optional)

**Examples:**
```bash
# Report what would be removed
idp-cli clean-test-run-reporting --stack-name my-stack

# Remove them
idp-cli clean-test-run-reporting --stack-name my-stack --apply
```

**Behavior:**
- Runs with your own AWS credentials, which need `s3:ListBucket`, `s3:ListBucketVersions`, `s3:GetObject`, `s3:DeleteObject` and `s3:DeleteObjectVersion` on the reporting bucket and `dynamodb:GetItem` on the tracking table
- The reporting bucket is versioned, so each object is deleted with every version and delete marker it has, and its rows cannot be restored from a noncurrent version. Without `s3:ListBucketVersions` or `s3:DeleteObjectVersion` the command fails rather than leaving the rows recoverable
- Rows of a run that still exists, and of any document outside a run's folder, are never selected
- A folder is recognised as a run's by its name shape alone, so an upload folder of your own named like `<name>-YYYYMMDD-HHMMSS` is treated as a deleted run; the report lists every folder it treats as one, so check it before using `--apply`
- Every object is deleted only after its owner metadata, or for an object written by an earlier release its rows, confirm the document it belongs to
- Besides the S3 and DynamoDB permissions, it finds the bucket and table in the stack's Parameter Store contract (`ssm:GetParameters` under `/idp/<stack>/`), or, for a host that publishes none, in the stack itself (`cloudformation:DescribeStacks`)
- An object whose name matches a deleted run but whose rows cannot be read is left in place and counted as unverified
- Listing the whole bucket takes about a minute per hundred thousand objects, an object stored under an earlier release's name is read to confirm whose rows it holds when one of the runs its name could carry is gone, and every object named in the `~h` digest form (a document id too long to spell out) is read whatever its run, so a bucket with many such objects takes several minutes or more; `--since` and `--until` narrow both

---

### `test-compare`

Compare metrics and configurations from multiple Test Studio test runs.

**Usage:**
```bash
idp-cli test-compare [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--test-run-ids` (required): Comma-separated list of test run IDs to compare (minimum 2)
- `--output-dir`: Directory to save comparison as JSON and CSV files
- `--region`: AWS region (optional)

**Examples:**
```bash
# Compare two test runs
idp-cli test-compare \
  --stack-name my-stack \
  --test-run-ids "fake-w2-20260409-123456,fake-w2-20260409-234567"

# Compare multiple runs and export to files
idp-cli test-compare \
  --stack-name my-stack \
  --test-run-ids "run1,run2,run3" \
  --output-dir ./comparisons
```

**Output:**
- **Console**: Side-by-side table with accuracy, precision, recall, F1 score, and cost for each test run
- **JSON file**: `comparison-<timestamp>-<suffix>.json` - Complete comparison data with full test results and config differences
- **CSV file**: `comparison-<timestamp>-<suffix>.csv` - Metrics table suitable for spreadsheets

**Configuration Differences:**
- Automatically detects and displays configuration differences between test runs
- Shows nested config paths (e.g., `classification.combined.llm.model`, `extraction.temperature`)
- Highlights values that differ across test runs

**Requirements:**
- All test runs must be in `COMPLETE` or `PARTIAL_COMPLETE` status
- Minimum 2 test runs required for comparison

---

### `mcp credentials`

Manage MCP service credentials: client-credentials apps that an MCP client signing
in as a service (a shared Amazon Quick workflow, the MCP Connector, a scheduled
job) uses instead of a person's sign-in. Each credential has its own role,
configuration profiles, expiry and secret; the rules are the ones the MCP
Configuration page applies (see [MCP Server](mcp-server.md#service-credentials)).
Every subcommand takes `--stack-name` and an optional `--region`, and needs IAM
access to the stack's credential table, user pool, Secrets Manager and gateway.

| Subcommand | Purpose |
|---|---|
| `list [--json]` | Print the credentials. Secrets are never listed |
| `create --name N --role ROLE [--scope PROFILE …] [--write-tools] [--expires-in-days D]` | Create one and print, as JSON on stdout, its client ID and secret (shown once; also stored in Secrets Manager at `secretArn`), the token URL and the MCP server endpoint. `--scope` repeats; `--expires-in-days 0` means never (default 90) |
| `update --client-id ID [--role ROLE] [--scope PROFILE …] [--clear-scope] [--write-tools/--no-write-tools] [--enable/--disable]` | Change role, profiles, write tools or enabled; never the secret |
| `rotate --client-id ID [--overlap-days 0-7]` | Issue a replacement with the same access, print its secret once, and keep the old one working for the overlap (default 7 days) |
| `revoke --client-id ID [--yes]` | Refuse the credential from its next request and delete its app client and secret |
| `set-tenant --client-id ID [--tenant-id T]` | Grant one tenant, or none; only when `TenantGrantSource` is `Api` |

### `tenancy`

Manage tenant declarations and check tenant isolation on a deployed stack. A tenant
is a set of Input-bucket prefixes plus a Configuration Profile pattern; see
[Multi-Tenant Isolation](multi-tenancy.md) for what declaring one enforces and what
`TenantIsolationMode=Strict` adds. Every subcommand takes `--stack-name` and an
optional `--region`.

| Subcommand | Purpose |
|---|---|
| `list [--json]` | Print the declared tenants |
| `put --tenant-id ID --prefix P [--prefix P2 …] --profile-pattern PAT [--granted-by V …] [--description D]` | Create or replace one tenant. Refused when it overlaps another tenant or an existing prefix mapping would cross it — the same checks the web UI applies. `--granted-by` (repeatable, at most three) names the claim or entitlement values that grant the tenant; a value may grant only one tenant |
| `set-user-tenant --email ADDR [--tenant ID] [--json]` | Grant one existing user one tenant, or none when `--tenant` is omitted. Only when the stack's `TenantGrantSource` is `Api`; an Admin is refused. See [Who grants a tenant](multi-tenancy.md#who-grants-a-tenant) |
| `delete --tenant-id ID [--yes]` | Remove one declaration. Mappings, profiles and documents are untouched |
| `apply --file tenants.yaml [--prune] [--yes] [--json]` | Make the declarations match a file. Prints the plan and writes nothing unless `--yes` is given; `--prune` also deletes tenants the file does not declare. The whole plan is validated before anything is written |
| `generate-policies --principals principals.yaml [--output FILE] [--deploy [--access-point-stack NAME] [--json]]` | Write a CloudFormation template creating one Input-bucket and one Output-bucket S3 Access Point per tenant, confined to that tenant's prefixes. `--deploy` also deploys it as its own stack (default `<stack>-tenant-access-points`, created or updated) and prints each tenant's access point alias and ARN; see [the procedure](multi-tenancy.md#generate-and-deploy-the-access-points-step-by-step) |
| `audit [--principals principals.yaml] [--sample N] [--json]` | Read-only report; exits 1 when there are findings |
| `verify --document FILE [--tenant A --tenant B] [--timeout S] [--email-domain D] [--json]` | Live cross-tenant check; exits 0 pass, 1 fail, 2 error, 3 skipped |

**`tenants.yaml`**:

```yaml
tenants:
  - tenantId: acme
    prefixes: [clients/acme/]
    profilePattern: acme-*
    grantedBy: [tenant.acme]   # optional; read when TenantGrantSource is IdpClaim
    description: ACME Corp
  - tenantId: globex
    prefixes: [clients/globex/, feeds/globex/]
    profilePattern: globex-*
```

**`principals.yaml`** names, per tenant, the IAM roles or users that write its
documents and read its results. An account-root ARN is refused, because an access
point cannot confine a whole account to one tenant:

```yaml
acme:
  uploaders: [arn:aws:iam::123456789012:role/acme-uploader]
  consumers: [arn:aws:iam::123456789012:role/acme-results-reader]
  kmsKeyArn: arn:aws:kms:us-east-1:123456789012:key/EXAMPLE   # optional
```

In AWS GovCloud (US) the ARNs use the `aws-us-gov` partition (`arn:aws-us-gov:iam::…`).

Output-bucket keys begin with the document's input key, so a tenant's output access
point is confined to the same prefixes as its input one. The generated template
creates only the access points. The stack's bucket policies delegate to access points
in its own account when `TenantIsolationMode=Strict`. Each access point policy confines
with explicit denies — no other principal may use it, and nothing outside the tenant's
prefixes may be reached through it by any action — so the confinement holds whatever the
roles' own policies allow. A role in the stack's account needs no S3 permission of its
own; a role in another account needs an identity policy allowing its own access point.
Every role needs use of the stack's KMS key. The command prints what is needed.

**`audit`** reports the isolation mode, prefix mappings that cross a tenant boundary,
tenant prefixes no mapping of the tenant's own covers, non-admin users with no scope
or one spanning tenants, a sample of tracked documents whose key and profile belong
to different tenants, and — with `--principals` — deployed access point policies that
differ from what `generate-policies` would produce.

**`verify`** creates a throwaway Admin and two throwaway Viewer users scoped to two
tenants (through the API's own `createUser`, so the scope check runs), uploads the
given document under each tenant's prefix, and checks that each user can list, read
and download its own tenant's document and is refused the other's. On a Strict
stack it also uploads a document outside every tenant, which must be refused at
ingest, and one under the first tenant's prefix whose metadata names the second
tenant's profile, which must be refused or processed under the first tenant's own
profile, never the second's; a document held for review under the first tenant's
profile counts as processed under it. It temporarily enables
admin password authentication on the app client and restores the original setting,
and it removes every user and object it created; a cleanup failure is reported as an
error. Each tenant needs an enabled prefix mapping to one of its own profiles before
it runs. The throwaway users' addresses use the stack's first `AllowedSignUpEmailDomain`
when that parameter is set, because the API refuses to create a user outside it, and
`example.com` otherwise; `--email-domain` overrides both.

### `discover`

Discover document class schemas from sample documents using Amazon Bedrock.

**Two modes:**
- **Stack-connected** (`--stack-name`): Uses stack's discovery config and saves schema to DynamoDB configuration
- **Local** (no `--stack-name`): Uses system default Bedrock settings, prints schema to stdout without saving

**Ground truth matching:** Ground truth files (`-g`) are auto-matched to documents (`-d`) by filename stem. For example, `invoice.pdf` matches `invoice.json`. Unmatched documents run without ground truth.

- **Single document + single ground truth:** When exactly one `-d` and one `-g` are provided, they are paired by position regardless of filename stem. This supports the common case where ground truth files have generic names (e.g., `baseline/<doc>/sections/1/result.json`).
- **Batch mode (multiple `-d` or multiple `-g`):** Files are matched by stem. If any `-g` file cannot be matched to a document, `discover` exits non-zero with a clear error. This prevents silently running without-GT discovery when the user explicitly requested ground-truth-guided discovery. See [issue #310](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/310).

**Output behavior:**
- Single document: `-o` writes the schema to the specified file
- Batch + `-o` is a directory (or has no extension): writes one `{class_name}.json` per schema
- Batch + `-o` is a file: writes all schemas as a JSON array

```bash
# Single document (local mode — no stack needed)
idp-cli discover -d ./invoice.pdf

# With ground truth (matched by filename stem)
idp-cli discover -d ./invoice.pdf -g ./invoice.json

# Save schema to file
idp-cli discover -d ./form.pdf -o ./form-schema.json

# With class name hint (guides LLM to use specific class name)
idp-cli discover -d ./form.pdf --class-hint "W2 Tax Form"

# Batch with auto-matched ground truth
idp-cli discover -d ./invoice.pdf -d ./w2.pdf -g ./invoice.json -g ./w2.json

# Batch output to directory (one file per schema)
idp-cli discover -d ./invoice.pdf -d ./w2.pdf -o ./schemas/

# Batch output to single file (JSON array)
idp-cli discover -d ./invoice.pdf -d ./w2.pdf -o ./all-schemas.json

# Multi-section: discover specific page ranges from a single PDF
idp-cli discover -d ./lending_package.pdf \
    --page-range "1-2" --page-label "Cover Letter" \
    --page-range "3-5" --page-label "W2 Form" \
    --page-range "6-8" --page-label "Bank Statement" \
    -o ./schemas/

# Auto-detect sections then discover each
idp-cli discover -d ./lending_package.pdf --auto-detect -o ./schemas/

# Only detect section boundaries (no discovery)
idp-cli discover -d ./lending_package.pdf --auto-detect --detect-only

# Auto-detect with output to file
idp-cli discover -d ./lending_package.pdf --auto-detect --detect-only -o sections.json

# Stack mode (saves to config)
idp-cli discover --stack-name my-stack -d ./invoice.pdf --config-profile v2

# Override the Bedrock model (e.g. use Claude Opus instead of the configured default)
idp-cli discover -d ./invoice.pdf -g ./invoice.json \
    --model-id us.anthropic.claude-opus-4-6-v1
```

| Option | Description |
|--------|-------------|
| `--stack-name` | CloudFormation stack name (optional — omit for local mode) |
| `-d, --document` | Path to document file (required, repeatable for batch) |
| `-g, --ground-truth` | Path to JSON ground truth file(s) (repeatable, auto-matched by filename stem) |
| `--config-profile` (alias: `--config-version`) | Configuration profile to save to (stack mode only) |
| `-o, --output` | Output path: file (single/JSON array) or directory (one file per schema) |
| `--class-hint` | Hint for the document class name (e.g., "W2 Form"). The LLM will use this as `$id`. |
| `--page-range` | Page range to discover (e.g., "1-3"). Repeatable for multi-section. Requires PDF. |
| `--page-label` | Label for corresponding `--page-range` (e.g., "W2 Form"). Used as class name hint per range. Optional per range; a label with no range is refused. |
| `--auto-detect` | Auto-detect document section boundaries using AI, then discover each section. Cannot be combined with `--page-range`, `--page-label`, `-g` or `--class-hint`. |
| `--detect-only` | Only detect section boundaries. Requires `--auto-detect`. Prints boundaries without running discovery. |
| `--model-id` | Override the Bedrock model ID used for discovery (e.g., `us.anthropic.claude-opus-4-6-v1`). When omitted, the discovery model from the stack config (stack mode) or system defaults (local mode) is used. Applies to with-ground-truth, without-ground-truth, `--auto-detect`, and `--page-range` modes. |
| `--region` | AWS region |

**Combinations that are refused.** Discovery is paid work and its output is
written to disk and consumed as configuration, so a combination that cannot be
honoured exits non-zero before any Bedrock call rather than proceeding with part
of what was asked for:

| Given | Why it is refused |
|---|---|
| `--auto-detect` with `-g` / `--class-hint` | This mode infers one class per detected section and applies neither, so the run would cost the same and disregard them. Drop `--auto-detect` to discover the whole document, where both apply. |
| `--auto-detect` with `--page-range` | Both decide where the sections are, and there is no basis on which to prefer one. Give one. |
| `--detect-only` without `--auto-detect` | Without it, a full schema inference ran instead of boundary detection — a more expensive operation than the one asked for. |
| More `--page-label` than `--page-range` | Labels pair with ranges in order, so the extras had no range and their class-name hints were lost. Fewer labels than ranges is fine: a label is optional per range. Under `--auto-detect` the remedy is to drop the label, not to add a range — that mode names each section itself. |

**Filenames in directory mode.** When `-o` names a directory, each schema is
written as `<class id>.json`, where the class id is the schema's `$id` (falling
back to `x-aws-idp-document-type`, then to `unknown`) reduced to the character
set every consumer of a class id accepts — `[a-zA-Z0-9_-]`. Anything else becomes
a hyphen, runs of hyphens collapse to one, and leading and trailing hyphens are
trimmed, so a class id of `Bank Statement` is written as `Bank-Statement.json`
and one with no usable character in it at all as `unknown.json`. That is the same
rule the discovered class gets when it is saved to a configuration profile, so
the two agree on the name.

The class id is generated by the model from the content of the document, and a
filename is not the right place to trust it: without that reduction a class id
spelling a path would name a file somewhere else entirely. The directory each
file is written into is therefore checked to be the one you named, and the
command errors rather than writing outside it. A symlink *you* placed at a target
filename inside that directory is followed as usual — what is checked is the
directory, not the file.

The command prints the path it wrote to, and prints a note when a class id had to
be rewritten to produce it.

**Permissions when saving to a profile.** With `--config-profile` the discovered
class is saved under the profile's discovery save lease, an item in the stack's
configuration table that makes concurrent discovery jobs into one profile save one
at a time. Besides reading and writing the profile, your credentials need
`dynamodb:PutItem` and `dynamodb:DeleteItem` on that table. Without `DeleteItem`
the save still succeeds, but the lease is left to expire on its own after five
minutes, and other discovery saves into that profile wait for it in the meantime
and may fail after a minute. The same applies to `discover-multidoc`, which saves
each discovered class the same way. See [discovery.run()](./idp-sdk.md#discoveryrun)
in the SDK reference.

---

### `discover-multidoc`

Discover document classes from a collection of documents using embedding-based clustering and agentic analysis.

Unlike `discover` (which analyzes one document at a time), `discover-multidoc` analyzes a directory of mixed documents to automatically identify document types, cluster similar documents, and generate JSON Schemas for each discovered class.

**Requires:** `pip install -e "lib/idp_common_pkg[multi_document_discovery]"` (scikit-learn, scipy, numpy, strands-agents)

**Note:** Requires at least **2 documents per expected class**. Clusters with fewer than 2 documents are filtered as noise. The summary lists the documents left in no class this way, and separately the documents whose embedding failed. For discovering schemas from individual documents, use [`discover`](#discover) instead.

**Usage:**
```bash
idp-cli discover-multidoc [OPTIONS]
```

**Options:**

| Option | Description |
|--------|-------------|
| `--dir` | Directory containing documents to analyze (recursive scan) |
| `-d, --document` | Individual document files (repeatable: `-d doc1.pdf -d doc2.png`) |
| `--embedding-model` | Bedrock embedding model ID (default: `us.cohere.embed-v4:0`; `eu.cohere.embed-v4:0` in EU Regions, `global.cohere.embed-v4:0` in Canada) |
| `--analysis-model` | Bedrock LLM for cluster analysis (default: `us.anthropic.claude-sonnet-4-6`; `eu.anthropic.claude-sonnet-4-6` in EU Regions) |
| `-o, --output` | Output directory for discovered JSON schemas |
| `--stack-name` | CloudFormation stack name (required for `--save-to-config`) |
| `--config-profile` (alias: `--config-version`) | Configuration profile to save schemas to |
| `--save-to-config` | Save discovered schemas to the stack's configuration |
| `--region` | AWS region |

**Examples:**

```bash
# Discover from a directory of documents
idp-cli discover-multidoc --dir ./samples/

# Discover with explicit files
idp-cli discover-multidoc -d doc1.pdf -d doc2.png -d doc3.jpg

# Save schemas to output directory
idp-cli discover-multidoc --dir ./samples/ -o ./schemas/

# Save to stack configuration
idp-cli discover-multidoc --dir ./samples/ --save-to-config \
    --stack-name IDP --config-profile v2

# Use custom models
idp-cli discover-multidoc --dir ./samples/ \
    --embedding-model us.amazon.titan-embed-image-v1 \
    --analysis-model us.anthropic.claude-sonnet-4-6
```

**Pipeline stages** (shown in Rich progress output):
1. **Document scan** — Finds PDF, PNG, JPG, TIFF files in the directory
2. **Embedding** — Generates image embeddings via Bedrock (Cohere Embed v4)
3. **Clustering** — KMeans + silhouette analysis to find optimal number of clusters
4. **Analysis** — Strands agent analyzes each cluster to identify the document class and generate a JSON Schema
5. **Reflection** — Agent generates a summary report of all discovered classes

**Output:** Results table showing cluster ID, classification, document count, field count, and status. Optionally writes individual JSON schema files and a reflection report.

---

### `config-sync-blueprints`

Synchronize IDP document class schemas with the blueprints of the profile's Blueprint mode service: Bedrock Data Automation (BDA) or Amazon Textract Insights, as the profile's `blueprint_service` chooses (see [Amazon Textract Insights](./textract-insights.md)).

`config-sync-bda`, the command's earlier name, still works as an alias.

**Usage:**
```bash
idp-cli config-sync-blueprints [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--direction`: Sync direction — `bidirectional` (default), `bda-to-idp`, `idp-to-bda`, or `cleanup-orphaned` (not a sync — see [below](#--direction-cleanup-orphaned))
- `--mode`: Sync mode — `replace` (default, full alignment) or `merge` (additive, don't delete). Not read by `cleanup-orphaned`
- `--config-profile` (alias: `--config-version`): Configuration profile to sync (default: active profile)
- `--force`: Skip the confirmation prompt. Only `cleanup-orphaned` prompts
- `--region`: AWS region (optional)

**Examples:**

```bash
# Bidirectional sync (default)
idp-cli config-sync-blueprints --stack-name my-stack

# Import BDA blueprints into IDP config
idp-cli config-sync-blueprints --stack-name my-stack --direction bda-to-idp

# Push IDP classes to BDA blueprints
idp-cli config-sync-blueprints --stack-name my-stack --direction idp-to-bda

# Merge mode (additive — don't remove existing items)
idp-cli config-sync-blueprints --stack-name my-stack --direction bda-to-idp --mode merge

# Sync specific config profile
idp-cli config-sync-blueprints --stack-name my-stack --config-profile v2
```

**A profile that does not exist is refused.** A sync of a name that is not a profile —
a typo in `--config-profile`, or a whitespace-only value — exits 1 naming the profile,
says the sync did not run, and changes nothing, and so does running with no profile at all (you named none and none is
active). Before 0.7.1 such a sync created a blueprint project for the mistyped name, and
`bda-to-idp` in `replace` mode wrote a profile record under it. A profile that exists
and declares no classes is synced as it is.

**What a failing sync reports.** A sync that cannot read the BDA project fails with an
error instead of proceeding. That matters most in `replace` mode, where the side being
read is the source of truth: an unreadable project is not an empty one, and treating it
as empty would remove every document class from the profile (`bda-to-idp`) or create a
second blueprint for every class (`idp-to-bda`). A transient error — a throttle, or a
missing permission — is therefore safe to retry rather than something to recover from.

A class is also reported failed when its blueprint was created but could not be
associated with the project: the blueprint exists, but BDA does not recognise that
document type until it is in the project's blueprint list.

**Properties BDA cannot represent are reported as warnings.** BDA supports neither
objects nested inside objects nor arrays whose items nest further, so those properties
are dropped from the blueprint and each one is named in the sync's warnings, with the
class it belongs to. A property whose value is not a schema object at all — `null`, or a
string where an object was meant — is reported the same way. Read the warnings on every
sync: a class can succeed with a whole line-items section missing from what it extracts.
To keep such a section, flatten the schema so the nested structure sits in a top-level
`$defs` definition referenced by `$ref`.

**A blueprint that could not be deleted is reported separately from the classes.** In
`replace` mode the sync removes blueprints the profile no longer describes. The order is
forced — BDA refuses to delete a blueprint a project still associates, so the project's
blueprint list is rewritten first and the deletes follow — which means a delete that
fails leaves a blueprint that is already out of the project. It is invisible to
everything that reads the project, it still counts against the account's blueprint
limit, and a name-prefix match can still pick it up. Those ARNs are printed beside the
result, and they do **not** count as failed classes: the classes may all have synced,
and the outstanding work is a cleanup rather than a re-sync. Remove them with
`--direction cleanup-orphaned`, described next.

#### `--direction cleanup-orphaned`

Not a sync. It deletes the blueprints this stack owns that the named configuration
profile's classes do not account for. A blueprint is this stack's when the profile's
project is one the stack created (its configuration table records it) and that project
associates the blueprint, or when a replace-mode sync recorded it: such a sync removes a
blueprint from the project before deleting it, so one whose delete failed is invisible
to every read that goes through the project, and the sync records it in the stack's
configuration table for this command to find.

```bash
idp-cli config-sync-blueprints --stack-name my-stack \
    --direction cleanup-orphaned --config-profile v2
```

⚠️ **The profile decides what survives.** Every blueprint deleted is also named
`<stack>-`, is not AWS-managed, and is associated by no other project in the account in
either stage (another profile's, another deployment's, or anyone else's). When the
configuration table, the account's blueprints or the other projects cannot be read,
nothing is deleted and the command fails. Within those limits, naming the wrong profile,
or letting it fall back to the active one when you meant another, can still delete
blueprints you wanted. There is no dry run.

When the profile is linked to a project this stack did not create, the command examines
none of that project's blueprints, deletes nothing and fails saying so; the sync records
nothing for such a project either, so its orphans are yours to delete.

Run with your own credentials, it needs `dynamodb:Scan` and `dynamodb:UpdateItem` on the
stack's configuration table, `bedrock:ListBlueprints`, `bedrock:ListDataAutomationProjects`,
`bedrock:GetDataAutomationProject`, `bedrock:UpdateDataAutomationProject` and
`bedrock:DeleteBlueprint` for Bedrock Data Automation, and `textract:ListBlueprints`,
`textract:ListProjects`, `textract:GetProject`, `textract:UpdateProject` and
`textract:DeleteBlueprint` for Textract Insights. Without the listing permissions it
fails and deletes nothing.

A matching name alone is not enough, because `<stack>-` also starts the name of every
blueprint of a stack whose name extends this one (`IDP1` and `IDP1-TF`). So a blueprint
named for this stack that no project of this stack associates and no sync recorded, such
as one left over from a release before 0.7.1, is left in place; delete it yourself once
you have confirmed it is yours.

Until 0.7.1 this command found no BDA blueprint at all: the listing it reads sent a
parameter the service rejects, and reported none.

It prompts for confirmation and will not proceed on an empty answer; `--force` skips the
prompt, which is what a script wants. `--mode` is not read. The command reports how many
blueprints it deleted and exits non-zero if any deletion failed, naming the ARNs that
are still orphaned afterwards.

⚠️ **It refuses to run unless the profile exists.** A name that is not a profile — a
typo in `--config-profile`, or a whitespace-only value — is refused with exit 1 and
nothing is deleted, and so is having no profile at all (you named none and none is
active). Either way the set of classes to keep would come out empty, which is
indistinguishable from "keep nothing", so every blueprint the stack owns would be
deleted — and the typo is the worse of the two, because those include the live
blueprints of the profile you meant. Name the profile explicitly on a stack with no
active configuration.

A profile that exists and declares **no classes** is not refused: keeping nothing is a
real instruction, and every blueprint the stack owns that no other project uses is
deleted.

The same operation is available as `config.sync_bda(direction="cleanup_orphaned")` in
the SDK and as the `syncBdaIdp` API operation with direction `cleanup_orphaned`. The Web
UI has no control for it.

---

### `chat`

Interactive Agent Companion Chat from the terminal. Provides access to the multi-agent orchestrator with the Analytics and Error Analyzer agents, and, when you enable them, the Code Intelligence Agent and any configured External MCP Agents. The Quick Start agent is not included.

The chat command runs the same orchestrator as the Web UI's Agent Companion Chat, but locally in your terminal — with real-time streaming and multi-turn conversation support.

The agents' tools run with your own AWS credentials, so they apply no per-user limit: the Analytics agent's queries and the Error Analyzer's reads are not limited to a Cognito user's configuration scope, as they are in the web UI.

Agents wrap their private reasoning in `<thinking>...</thinking>` and only the answer is printed. Because the response arrives as a stream of small pieces whose boundaries the service chooses, a reasoning block can be split across two of them; the terminal output is the same either way, and if a response ends mid-thought the incomplete reasoning is discarded rather than shown.

**Usage:**
```bash
idp-cli chat [OPTIONS]
```

**Options:**
- `--stack-name` (required): CloudFormation stack name
- `--region`: AWS region (optional)
- `--prompt`: Single-shot prompt — sends one message, prints the response, and exits. Useful for scripts and CI/CD.
- `--enable-code-intelligence`: Enable the Code Intelligence Agent (disabled by default because it uses external third-party services)
- `--enable-external-mcp-agents`: Enable the External MCP agents configured for the stack (disabled by default because they send queries to servers outside the deployment)

The agents are chosen the way the Web UI's Agent Companion Chat chooses them: once the Analytics or Error Analyzer agent has returned a result in the session, the Code Intelligence Agent and External MCP agents answer that they are not available for the rest of it (see [Opt-in agents and conversations that hold your data](agent-companion-chat.md#opt-in-agents-and-conversations-that-hold-your-data)). The `Agents:` line lists the agents the session was started with.

**Examples:**

```bash
# Interactive mode — multi-turn conversation
idp-cli chat --stack-name my-stack

# Single-shot mode — for scripts and automation
idp-cli chat --stack-name my-stack --prompt "What is the avg accuracy for the last test run?"

# With Code Intelligence enabled
idp-cli chat --stack-name my-stack --enable-code-intelligence

# Pipe output in scripts
idp-cli chat --stack-name my-stack --prompt "How many documents failed today?" 2>/dev/null
```

**Interactive session example:**
```
IDP Agent Chat
Stack: my-stack

✓ Ready  Agents: Analytics Agent · Error Analyzer Agent
Type /quit to exit

You: What is the avg accuracy for test run Fake-W2-Tax-Forms-20260320?
⟶ Analytics Agent
The average accuracy for test run Fake-W2-Tax-Forms-20260320 is 0.867 (86.7%) across 95 documents.

You: Break that down by document type
⟶ Analytics Agent
...

You: /quit
Goodbye.
```

**SDK usage:**
```python
from idp_sdk import IDPClient

client = IDPClient(stack_name="my-stack")

# Single message
resp = client.chat.send_message("How many documents were processed today?")
print(resp.response)

# Multi-turn conversation
resp2 = client.chat.send_message("Break down by type", session_id=resp.session_id)
print(resp2.response)
```

**Prerequisites:**
- Requires `idp_common[agents]` to be installed: `pip install -e 'lib/idp_common_pkg[agents]'`
- Requires Amazon Bedrock model access (Claude or Nova models)
- Stack must be deployed with Agent Companion Chat resources (DynamoDB tables, Athena database)

---

## Troubleshooting

### Stack Not Found

**Error:** `Stack 'my-stack' is not in a valid state`

**Solution:**
```bash
# Verify stack exists
aws cloudformation describe-stacks --stack-name my-stack
```

### Permission Denied

**Error:** `Access Denied` when uploading files

**Solution:** Ensure AWS credentials have permissions for:
- S3: PutObject, GetObject on InputBucket/OutputBucket
- SQS: SendMessage on DocumentQueue
- Lambda: InvokeFunction on LookupFunction
- CloudFormation: DescribeStacks, ListStackResources

### Manifest Validation Failed

**Error:** `Duplicate filenames found`

**Solution:** Ensure unique filenames or use directory structure:
```csv
document_path
./clientA/invoice.pdf
./clientB/invoice.pdf
```

### Evaluation Not Running

**Issue:** Evaluation results missing even with baselines

**Checklist:**
1. Verify `baseline_source` column exists in manifest
2. Confirm baseline paths are correct and accessible
3. Check baseline directory has correct structure (`sections/1/result.json`)
4. Review CloudWatch logs for EvaluationFunction

### Monitoring Shows "UNKNOWN" Status

**Issue:** Cannot retrieve document status

**Solution:**
```bash
# Verify LookupFunction exists
aws lambda get-function --function-name <LookupFunctionName>

# Check CloudWatch logs
aws logs tail /aws/lambda/<LookupFunctionName> --follow
```

---

## Testing

Run the test suite:

```bash
cd lib/idp_cli_pkg
pytest
```

Run specific tests:

```bash
pytest tests/test_manifest_parser.py -v
```

---

## Support

For issues or questions:
- Check CloudWatch logs for Lambda functions
- Review AWS Console for resource status
- Open an issue on GitHub
