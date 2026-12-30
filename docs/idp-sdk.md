---
title: "IDP SDK Documentation"
description: "Python SDK for programmatic access"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# IDP SDK Documentation

The IDP SDK provides programmatic Python access to all IDP Accelerator capabilities with a clean, namespaced API.

## Installation

```bash
# Install from local development
# Recommended: install everything at once
make setup-venv
source .venv/bin/activate

# Or install just the SDK with pip/uv, from the repository root. `idp_common` has
# to be on the same command line: the SDK requires it by name, and that name on
# public PyPI belongs to an unrelated party.
uv pip install -e ./lib/idp_common_pkg -e ./lib/idp_sdk
```

See [Installing First-Party Packages Safely](dependency-confusion.md) for why the
single-command form matters.

## Quick Start

> **Argument naming:** the named configuration entity is a **Configuration
> Profile**, selected with `config_profile=`. The former keyword,
> `config_version=`, is still accepted everywhere it used to be — both set the
> same value, and existing code does not need to change. Passing both with
> *different* values raises `ValueError` rather than silently picking one. Use
> `config_profile=` in new code. `config_revision=` is unrelated: it selects a
> *revision within* a profile. See
> [configuration-profiles.md](configuration-profiles.md#terminology-which-word-means-what).

### Using the Public Interface

The SDK is designed around a single entry point: `IDPClient`. Always import from the top-level `idp_sdk` package — this is the stable public interface. Avoid importing directly from internal submodules (e.g., `idp_sdk._core`, `idp_sdk.operations`, `idp_sdk.models.*`) as these are private implementation details and may change without notice.

```python
# Correct: use the public interface
from idp_sdk import IDPClient, BatchProcessResult, RerunStep, IDPError

# Avoid: importing from private/internal modules
# from idp_sdk.operations.batch import BatchOperation  # private
# from idp_sdk._core.batch_processor import BatchProcessor  # private
```

All response models, enums, and exceptions you need are exported directly from `idp_sdk` — see the [Response Models](#response-models) section for the complete list.

```python
from idp_sdk import IDPClient

# Create client with stack configuration
client = IDPClient(stack_name="my-idp-stack", region="us-west-2")

# Upload and process a single document
result = client.document.process(file_path="./invoice.pdf")
print(f"Document ID: {result.document_id}, Status: {result.status}")

# Process a batch of documents
batch_result = client.batch.process(source="./documents/")
print(f"Batch: {batch_result.batch_id}, Queued: {batch_result.queued}")

# Check status
status = client.batch.get_status(batch_id=batch_result.batch_id)
print(f"Progress: {status.completed}/{status.total}")
```

## Architecture

The SDK follows a namespaced operation pattern for better organization:

```python
client = IDPClient(stack_name="my-stack")

# Stack operations
client.stack.deploy(...)
client.stack.delete(...)
client.stack.get_resources()
client.stack.exists()
client.stack.get_parameters()
client.stack.get_status()
client.stack.check_in_progress()
client.stack.monitor(...)
client.stack.cancel_update()
client.stack.wait_for_stable_state()
client.stack.get_failure_analysis()
client.stack.cleanup_orphaned(...)
client.stack.get_bucket_info()

# Batch operations (multiple documents)
client.batch.process(...)
client.batch.process_test_set(...)
client.batch.detect_test_sets(...)
client.batch.reprocess(...)
client.batch.get_status(...)
client.batch.get_documents_status(...)
client.batch.get_document_ids(...)
client.batch.get_results(...)
client.batch.get_confidence(...)
client.batch.list()
client.batch.download_results(...)
client.batch.list_versions(...)
client.batch.download_version(...)
client.batch.download_sources(...)
client.batch.delete_documents(...)
client.batch.stop_workflows()

# Document operations (single document)
client.document.process(...)
client.document.get_status(...)
client.document.get_metadata(...)
client.document.get_history(...)
client.document.list(...)
client.document.download_results(...)
client.document.download_source(...)
client.document.reprocess(...)
client.document.reprocess_options(...)
client.document.delete(...)

# Review queue operations (queue administration and reading results)
client.review_queues.list(...)
client.review_queues.create(...)
client.review_queues.update(...)
client.review_queues.delete(...)
client.review_queues.get_result(...)
client.review_queues.list_document_results(...)
client.review_queues.get_questionnaire(...)

# Discovery operations (schema generation)
client.discovery.run(...)
client.discovery.run_batch(...)
client.discovery.run_multi_doc(...)
client.discovery.run_multi_section(...)
client.discovery.auto_detect_sections(...)

# Evaluation operations (baseline comparison)
client.evaluation.create_baseline(...)
client.evaluation.use_as_baseline(...)
client.evaluation.get_report(...)
client.evaluation.get_metrics(...)
client.evaluation.list_baselines(...)
client.evaluation.delete_baseline(...)

# Assessment operations (quality metrics)
client.assessment.get_confidence(...)
client.assessment.get_geometry(...)
client.assessment.get_metrics(...)

# Search operations (knowledge base)
client.search.query(...)

# Configuration operations
client.config.create(...)
client.config.validate(...)
client.config.migrate(...)
client.config.upload(...)
client.config.download(...)
client.config.list()
client.config.revisions(...)
client.config.activate(...)
client.config.delete(...)
client.config.sync_bda(...)
client.config.routing_to_dmn(...)
client.config.routing_from_dmn(...)

# Manifest operations
client.manifest.generate(...)
client.manifest.validate(...)

# Terraform-only operations (genai-idp-terraform migration)
client.terraform.migrate_from_genai_idp_terraform.plan(...)

# In-place upgrade pre-flight and recovery
client.upgrade.check(...)
client.upgrade.shimmed_functions(...)
client.upgrade.restore_shims(...)
client.upgrade.host_values(...)
client.upgrade.host_values_from_terraform_plan(...)
client.upgrade.reapply_extensions(...)
client.upgrade.stale_extensions(...)

# Fit check (sample documents against the stack)
client.fit_check.run(...)

# Tenancy operations (multi-tenant isolation)
client.tenancy.list()
client.tenancy.put(...)
client.tenancy.audit(...)
client.tenancy.verify(...)

# MCP service credentials
client.mcp.list_credentials()
client.mcp.create_credential(...)
client.mcp.rotate_credential(...)
client.mcp.revoke_credential(...)

# Publish operations (build artifacts and template variants)
client.publish.build(...)
client.publish.transform_template_headless(...)
client.publish.transform_template_govcloud(...)
client.publish.upload_variant_template(...)
client.publish.print_deployment_urls(...)
client.publish.push_images(...)

# Agent Companion Chat
client.chat.send_message(...)
client.chat.start_session(...)
client.chat.stream_message(...)

# Testing operations
client.testing.load_test(...)
client.testing.get_test_result(...)
client.testing.compare_test_runs(...)
client.testing.abort_test_run(...)
client.testing.delete_deleted_runs_reporting_rows(...)
```

## Client Initialization

```python
from idp_sdk import IDPClient

# With stack name (for stack-dependent operations)
client = IDPClient(stack_name="my-stack", region="us-west-2")

# Without stack (for stack-independent operations)
client = IDPClient()

# Stack can be set later
client.stack_name = "new-stack"
```

### Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `stack_name` | str | No | CloudFormation stack name |
| `region` | str | No | AWS region (defaults to boto3 default) |

With no `region`, the client uses the Region boto3's default session resolves:
`AWS_DEFAULT_REGION`, then the `region` of the selected profile, or a Region given
to `boto3.setup_default_session`. Operations that work out the Region before
calling AWS (configuration operations that read a stack, discovery,
`stack.deploy()` including its `from_code` build and the upload of a local
`custom_config`, `publish.build()`, and `batch.reprocess()` and
`document.reprocess()`) then fall back to `AWS_REGION`, which boto3 itself
does not read, and pass the Region to every client they build. No operation falls
back to a hard-coded Region; one that needs a Region and finds none says so.
`idp_sdk.resolve_region(region)` returns that answer (explicit Region, then
boto3's, then `AWS_REGION`, else `None`).

`idp_sdk.api_resolver_function(cfn, stack_name, logical_id)` returns the physical
name of a function in the stack's API-resolver nested stack (`APIRESOLVERSTACK`),
such as `TestRunnerFunction`, or `None` when the stack has no such resource. It reads
the stack's own resources with two `DescribeStackResource` calls, so it costs the same
in an account of any size, and `batch.process(test_set=...)` and `idp-cli process
--test-set` find the test runner this way rather than by listing every function in
the account. `idp_sdk.ADAPTIVE_RETRIES` is the botocore `Config` (adaptive mode, ten
attempts) those commands give their CloudFormation and Lambda clients.

### Terraform deployments

`stack_name` also accepts the name of a [Terraform deployment](./terraform.md)
(experimental). Such a deployment has a read-only CloudFormation label stack of the
same name, and importing `idp_sdk` installs a hook on botocore's CloudFormation clients
that answers resource lookups for a label stack from the deployment's resource
directory. Every client operation therefore works against either kind of deployment
with no change to your code. The hook applies only inside a process that imported
`idp_sdk`; the AWS CLI and other tools see only the label stack's single resource.
Deploying and deleting a Terraform deployment through the SDK's CloudFormation path
is refused; use `idp-cli deploy --terraform` and `idp-cli delete --terraform`, or
Terraform itself.

### Adopting awscc resources in your own root configuration

`client.terraform.adopt_awscc(terraform_dir, module, module_address="module.idp", terraform_bin="terraform", *, apply=False)` prepares a root configuration you wrote yourself for its first plan against a module that no longer creates resources through `hashicorp/awscc`; `deploy_terraform` does the same on its own before its plan, and its plan guard then refuses a plan that skips one of the imports or deletes or replaces an adopted resource. It reads the state with `terraform state pull`, writes `idp-adopt-awscc.tf` (one `import` block per adopted resource, the import ids filled from the old resources' state) into `terraform_dir`, and with `apply=True` removes the old addresses from state. `module` is the new module's directory, zip or `idp-terraform.json`, whose `adoptions` list says what each old address becomes. It returns a `TerraformMigrationStepResult` whose `details` hold `imports`, `removed` and `leftoversDestroyed` (the `awscc` resources the new module no longer has, which the plan destroys through `awscc`). It is what `idp-cli terraform adopt-awscc` calls; see [Upgrading from a module that used awscc](./terraform.md#upgrading-from-a-module-that-used-awscc).

### Rewriting recorded dependencies in your own root configuration

`client.terraform.rewrite_dependencies(terraform_dir, terraform_bin="terraform", *, apply=False, awscc_adopted=False)` clears the `Error: Cycle` an upgrade's plan can report for a root configuration you wrote yourself, as `deploy_terraform` does on its own when its plan reports it: it reads the configuration (following each module where `terraform init` installed it) and the state, and removes the dependencies the state recorded between resources the configuration still declares and resources it no longer declares. With `apply` it writes the state it pulled to a backup file under `~/.idp-cli/terraform-backups/`, outside `terraform_dir` and readable by its owner only (delete it once the upgrade has applied), and pushes the rewritten state; without, it counts them. It returns a `TerraformMigrationStepResult` with phase `rewrite-dependencies`, `details["removedDependencies"]` and the backup's absolute path in `backup_path`. It is `ok=False`, and changes nothing, when `terraform_dir` declares no resources, when the configuration calls a module `terraform init` has not installed, and when the state still holds `awscc` resources the module adopts, because `adopt_awscc` with `apply=True` has to run first; when the installed module carries no `idp-terraform.json` saying what it adopts, any `awscc` resource the configuration does not declare is refused unless `awscc_adopted=True`. Call it after the plan reports the cycle, then plan again. See [Upgrading to the release whose functions are container images](./terraform.md#upgrading-to-the-release-whose-functions-are-container-images).

### Terraform migration

`client.terraform.migrate_from_genai_idp_terraform` moves a deployment of the separate
`awslabs/genai-idp-terraform` implementation onto this repository's Terraform module
in place, keeping its buckets, tables, KMS key and Cognito user pool. It is what
`idp-cli terraform migrate-from-genai-idp-terraform` calls; the procedure is in
[Migrating from genai-idp-terraform](./terraform-migration.md). The client's
`stack_name` is the **new** deployment's name, and each method takes `terraform_dir`
(default `./idp-terraform/<stack_name>`). The methods' own AWS calls assume the role
the new deployment's providers assume (`assume_role_arn` of `plan`, read back from
`main.tf` by the later methods), or use the ambient credentials when there is none.

```python
client = IDPClient(stack_name="my-idp", region="us-west-2")
migration = client.terraform.migrate_from_genai_idp_terraform

plan = migration.plan(
    "old-idp.tfstate",
    "admin@example.com",
    pointer_url="https://s3.us-west-2.amazonaws.com/aws-ml-blog-us-west-2/"
    "artifacts/genai-idp/terraform/idp-terraform-latest.json",
)
migration.check_retention()
migration.freeze(apply=True, wait=True)
migration.fix_config(apply=True)
migration.adopt_user_pool(apply=True)
result = migration.apply(apply=True)
migration.restore_config(apply=True)
migration.detach("./old-idp", apply=True)
migration.check_destroy("destroy-plan.json")
```

| Method | Returns | Notes |
|---|---|---|
| `remove_mcp(old_terraform_dir, terraform_bin="terraform", *, apply=False)` | `TerraformMigrationStepResult` | Before `plan`, for an old deployment with upstream's MCP integration: plans, checks and (with `apply`) applies a targeted destroy of it in the old directory, then checks the gateway and resource server are gone. `details["outsideMcp"]` lists what the destroy deletes outside the MCP module. See [MCP](./terraform-migration.md#mcp). |
| `plan(old_state_path, admin_email, parameters=None, *, module_url=None, pointer_url=None, terraform_dir=None, terraform_bin="terraform", assume_role_arn=None)` | `TerraformMigrationPlanResult` | Writes the root configuration, runs `terraform init`, writes `adopt.tf` and the migration plan. Raises `IDPConfigurationError` on an old stateful resource with no verdict. |
| `check_retention(terraform_dir=None, accept_expiry=())` | `TerraformMigrationStepResult` | Reads only. A rule scoped to a key prefix is checked against the objects under it; each bucket row's `prefixRules` lists those. `notes` says what was not checked. |
| `freeze(terraform_dir=None, *, apply=False, wait=False, timeout_seconds=1800, poll_seconds=30, ignore_documents=())` | `TerraformMigrationStepResult` | `details` separates documents in flight from documents awaiting review. |
| `fix_config(terraform_dir=None, *, apply=False, restore=None, restore_after_apply=False)` | `TerraformMigrationStepResult` | `backup_path` names the backup. A `restore` is refused once the first apply has recorded a revision history for a backed-up profile, unless `restore_after_apply=True`, which discards that history; `restore_config` is the usual remedy. |
| `adopt_user_pool(terraform_dir=None, terraform_bin="terraform", *, apply=False)` | `TerraformMigrationStepResult` | |
| `apply(terraform_dir=None, terraform_bin="terraform", *, apply=False, accept_expiry=(), accept_changes=(), ignore_documents=())` | `TerraformMigrationStepResult` | `details["counts"]` has the plan's import, add, change and destroy counts; `details["review"]` lists the allowed in-place changes to adopted resources. `accept_changes` takes `"<address>:<rule>"` as a finding names it. |
| `restore_config(terraform_dir=None, *, apply=False)` | `TerraformMigrationStepResult` | Restores, as a new revision, each kept profile whose published revision the first deploy cut over it. See [step 6a](./terraform-migration.md#6a-restore-the-configuration-profiles-the-first-deploy-replaced). |
| `detach(old_terraform_dir, terraform_dir=None, terraform_bin="terraform", *, apply=False)` | `TerraformMigrationStepResult` | |
| `check_destroy(destroy_plan_path, terraform_dir=None)` | `TerraformMigrationStepResult` | Reads only. |

Every method that can change something is a dry run unless `apply=True`. A
`TerraformMigrationStepResult` lists in `changes` exactly what the phase changes (or,
in a dry run, would change), in `findings` what blocks the next step (`ok` is false
when there is any), and in `back_out` how to undo it. `TerraformMigrationPlanResult`
lists one `TerraformMigrationResource` per old resource, with its verdict, the
address it is adopted into and the import id, plus the stack parameters written, the
addresses to detach and the commands that detach them.

---

## Document Operations

Operations for processing individual documents.

### document.process()

Process a single document (upload and queue for processing).

**Parameters:**
- `file_path` (str, required): Path to local file to upload
- `document_id` (str, optional): Custom document ID (defaults to filename without extension)
- `stack_name` (str, optional): Stack name override
- `attributes` (dict, optional, keyword-only): [Document attributes](./document-attributes.md) stored with the document and returned with its results. Invalid attributes raise `IDPConfigurationError` before anything is uploaded

**Returns:** `DocumentUploadResult` with `document_id`, `status`, and `timestamp`

The file is uploaded under its own generated prefix, so `document_id` is `single-doc-<YYYYMMDD-HHMMSS>-<8 hex characters>/<filename>`.

```python
result = client.document.process(
    file_path="/path/to/invoice.pdf",
    document_id="custom-id"  # Optional
)

print(f"Document ID: {result.document_id}")
print(f"Status: {result.status}")  # "queued"
print(f"Timestamp: {result.timestamp}")
```

### document.get_status()

Get processing status for a single document.

**Parameters:**
- `document_id` (str, required): Document identifier (S3 key format: batch-id/filename)
- `stack_name` (str, optional): Stack name override

**Returns:** `DocumentStatus` with processing information including status, duration, pages, sections, errors, and `bucket` — the progress bucket the document is reported under: `completed`, `failed`, `awaiting_review` (held for human review), `running` or `queued`. For a document in a review queue, or one whose review has ended, `review` holds the review status (`in_review`, `complete`, `rejected` or `not_reviewed`), the queue (`queue`, `queue_name`), the reviewer, the latest [review result](review-queues.md#review-results) (`review_result`, a `ReviewResult`; `review_reason`, `review_reason_label`, `review_target` and `reviewed_at`), and `routed_by`: the routing rule that placed the document (`ruleId`, `ruleLabel`, `tableId`). For a document a routing rule placed, `review` also holds what its reviewer is told:

- `reason` (str or `None`): the routing rule's [reason](review-routing.md#the-reason) with the document's values filled in, or the generated reason when the routing rule has none. It can hold extracted values, so treat it as document content.
- `policy_failures` (list of `ReviewPolicyFailure`): the first policy rules the document failed, whichever routing rule placed it. Each has `rule_id` (`<policy type>.<rule key>`), `policy`, `name`, `reason` (the explanation policy rule validation gave) and `pages`.
- `policy_failure_count` (int): how many policy rules the document failed in all; `policy_failures` may list fewer. See [Failed policy rules](review-routing.md#failed-policy-rules).

`document.get_status` also reads the document's review status object (`review/status.json`) with your credentials, and fills `review_note`, `review_queue` and `review_results` (a list of `ReviewResultEntry`, the earlier results, oldest first) from it. Those appear on single-document status only: `batch.get_status` and other listings carry the result, the reason and the target without the note. A review note is free text and may hold personal data. When the object can't be read, the fields from the tracking record are kept.

```python
status = client.document.get_status(document_id="batch-123/invoice.pdf")

print(f"Status: {status.status.value}")
print(f"Pages: {status.num_pages}")
print(f"Duration: {status.duration_seconds}s")

# A document held for review: why, and which policy rules it failed
if status.review and status.review.reason:
    print(f"Reason: {status.review.reason}")
    for failure in status.review.policy_failures:
        print(f"  {failure.rule_id}: {failure.reason} (pages {failure.pages})")

# How its reviews ended
if status.review and status.review.review_result:
    print(status.review.review_result.value, status.review.review_target, status.review.review_note)
    for earlier in status.review.review_results:
        print(f"  {earlier.reviewed_at} {earlier.review_result} {earlier.review_note}")
```

### document.download_results()

Download processing results (processed outputs) from OutputBucket for a single document.

**Parameters:**
- `document_id` (str, required): Document identifier (S3 key)
- `output_dir` (str, required): Local directory to save results
- `file_types` (list[str], optional): File types to download - "pages", "sections", "summary", "evaluation" (defaults to all)
- `stack_name` (str, optional): Stack name override

**Returns:** `DocumentDownloadResult` with `document_id`, `files_downloaded`, and `output_dir`

```python
result = client.document.download_results(
    document_id="batch-123/invoice.pdf",
    output_dir="./results",
    file_types=["pages", "sections", "summary"]  # Optional
)

print(f"Downloaded {result.files_downloaded} files")
```

### document.download_source()

Download original document source file from InputBucket.

**Parameters:**
- `document_id` (str, required): Document identifier (S3 key)
- `output_path` (str, required): Local file path to save document
- `stack_name` (str, optional): Stack name override

**Returns:** `str` - Local file path where document was saved

```python
file_path = client.document.download_source(
    document_id="batch-123/invoice.pdf",
    output_path="./downloads/invoice.pdf"
)

print(f"Downloaded to: {file_path}")
```

### document.reprocess()

Process a document again, starting at a step. The stack does the work: the SDK
invokes the stack's reprocess function, which checks that the document can start at
the step, clears the outputs the run will produce again, and queues the run. The
web UI, the CLI and the MCP tool reprocess the same way, so they offer the same
steps and refuse the same requests. See
[Reprocessing](./document-versions.md#reprocessing).

**Parameters:**
- `document_id` (str, required): Document identifier (S3 key)
- `step` (str or RerunStep, optional): The step the run starts at. Default `"beginning"`.
  One of `beginning` (alias `ocr`), `classification`, `extraction`, `assessment`,
  `policy_rule_validation`, `summarization`, `evaluation`, or `resume` for a failed
  document (start at the first step whose output is missing). Classification,
  extraction and assessment are steps of Pipeline mode
- `skip` (sequence of str or RerunStep, optional): Optional steps the run leaves out:
  `assessment`, `policy_rule_validation`, `summarization`, `evaluation`
- `version` (str, optional): Configuration profile to run under. A profile other than
  the document's own starts at the beginning only
- `revision` (int, optional): Configuration revision to run under
- `stack_name` (str, optional): Stack name override

**Returns:** `DocumentReprocessResult` with `document_id`, `step`, `queued`, and the
server's answer for the document: `status` (`QUEUED`, `REFUSED` or `FAILED`),
`start_step`, `reason` (a code such as `RUN_IN_PROGRESS`, `OUTPUT_MISSING`,
`STEP_NOT_IN_MODE`, `NOT_FAILED`) and `message`. A document the server refuses is a
result, not an exception.

```python
from idp_sdk import RerunStep

result = client.document.reprocess(
    document_id="batch-123/invoice.pdf",
    step=RerunStep.EXTRACTION,
)

if result.queued:
    print(f"Queued from {result.start_step}")
else:
    print(f"Not queued: {result.reason}: {result.message}")
```

`rerun()` is a deprecated alias of `reprocess()`.

**Permissions.** The caller's AWS credentials need `lambda:InvokeFunction` on the
stack's reprocess resolver function, and what the SDK finds the function with: on a
host that publishes `ContractRevision` `3` or later, `ssm:GetParameters` on
`/idp/<stack>/*` alone; otherwise `cloudformation:DescribeStackResources` and
`cloudformation:DescribeStacks` on the stack (the function is an output of the nested
API resolver stack). A stack deployed from a release that
has no such function is reported as such, naming the release.

**Who asked.** The SDK reads the ARN of the AWS principal it runs as
(`sts:GetCallerIdentity`, which needs no permission) and sends it with the request.
When a reprocess replaces a document's finished review, the document's review
history records it as the requester (see
[Review History](./human-review.md#review-history)). When STS cannot be reached the
request is sent without it, and the history says only that the reprocess came
through the SDK or the CLI.

### document.reprocess_options()

List the steps documents can be reprocessed from. Reads only.

**Parameters:**
- `document_ids` (str or sequence of str, required): One or more document identifiers
- `version`, `revision` (optional): The configuration the reprocess would run under
- `stack_name` (str, optional): Stack name override

**Returns:** a list of `ReprocessOption`, one per document: `document_id`, `mode`
(`pipeline` or `bda`), `default_step`, and `steps`, each with `id`, `available`,
`skippable` and, when it is not available, the `reason` code.

```python
for option in client.document.reprocess_options(["batch-123/invoice.pdf"]):
    for step in option.steps:
        print(step.id, "available" if step.available else f"no: {step.reason}")
```

### document.delete()

Permanently delete a single document and all associated data from InputBucket, OutputBucket, and DynamoDB.

**Parameters:**
- `document_id` (str, required): Document identifier (S3 key)
- `stack_name` (str, optional): Stack name override
- `dry_run` (bool, optional): If True, simulate deletion without actually deleting (default: False)

**Returns:** `DocumentDeletionResult` with `success`, `object_key`, `deleted` (dict of deleted items), and `errors`

```python
result = client.document.delete(
    document_id="batch-123/invoice.pdf",
    dry_run=False
)

print(f"Success: {result.success}")
print(f"Deleted: {result.deleted}")
```

### document.list()

List processed documents with pagination support.

**Parameters:**
- `limit` (int, optional): Maximum number of documents to return (default: 100)
- `next_token` (str, optional): Pagination token from previous request
- `stack_name` (str, optional): Stack name override

**Returns:** `DocumentListResult` with `documents` (list of `DocumentInfo`), `count`, and optional `next_token`

`count` is the number of documents **in this page**. The tracking table is paged
with a DynamoDB scan, which reports no table-wide total, so there is no grand
total to read here — walk `next_token` if you need one.

Each `DocumentInfo` carries `document_id`, `status`, `timestamp` and `batch_id`
(`None` for a document submitted outside a batch). Page counts and the classified
document type are not part of a listing; use `document.get_status()` or
`document.get_metadata()`, which read the full record.

```python
# List documents
result = client.document.list(limit=50)
print(f"{result.count} documents in this page")

for doc in result.documents:
    print(f"{doc.document_id}: {doc.status} (batch: {doc.batch_id})")

# Pagination
if result.next_token:
    next_page = client.document.list(limit=50, next_token=result.next_token)
```

### document.get_metadata()

Get extracted metadata and fields for a processed document.

**Parameters:**
- `document_id` (str, required): Document identifier (S3 key)
- `section_id` (int, optional): Section number (default: 1)
- `stack_name` (str, optional): Stack name override

**Returns:** `DocumentMetadata` with `document_id`, `section_id`, `document_class`, `fields`, `confidence`, `page_count`, and `metadata`

```python
metadata = client.document.get_metadata(document_id="batch-123/invoice.pdf")

print(f"Document Type: {metadata.document_class}")
print(f"Confidence: {metadata.confidence:.2%}")
print(f"Fields:")
for field_name, field_value in metadata.fields.items():
    print(f"  {field_name}: {field_value}")

# Access specific fields
invoice_number = metadata.fields.get("invoice_number")
total_amount = metadata.fields.get("total_amount")
```

### document.get_history()

Read one page of a document's [History](human-review.md#review-history), newest
first: the same entries, event codes and English labels as **Reports › History** in
the web UI. That is every upload, processing run, review event and review result
(with its review note) and saved field edit the server recorded, then the history the
document recorded before durable history existed, marked `legacy`.

It reads the stack's tables and buckets with **your AWS credentials**, so it is not
limited by a Cognito user's configuration-profile scope, as the web UI's read is.
Entries can hold review notes and field values; treat the output as you treat the
document's results.

**Parameters:**
- `document_id` (str, required): Document identifier (its S3 input key)
- `kind` (str, optional): `all` (default), `field_edits`, `review` (every review
  event, queue and outside the queues) or `review_results` (the events that ended a
  review)
- `limit` (int, optional): Entries read per page, 1 to 200 (default 50)
- `next_token` (str, optional): The previous page's `next_token`
- `stack_name` (str, optional): Stack name override

**Returns:** `DocumentHistoryResult` with `document_id`, `entries` (a list of
`DocumentHistoryItem`) and `next_token` (`None` when there is nothing more). A page
can hold fewer entries than `limit`, and even none, while `next_token` says there
are more, because `limit` bounds the entries read before `kind` is applied; keep
reading until `next_token` is `None`.

Each `DocumentHistoryItem` carries `id` (stable), `at` (ISO-8601 UTC), `event` (the
code, for example `completed` or `field_edited`), `label` (its English label, as the
UI shows it), `actor`, `source` (`queue`, `doc`, `edit`, `run` or `legacy`),
`cycle_id`, `run_id`, `legacy` and `details`. For an event that ended a review,
`details["review"]` holds the review result (`review_result`, `review_reason`,
`review_reason_label`, `review_target`, `review_note`, `reviewed_by`,
`reviewed_at`, `review_queue`). For `field_edited`, `details` holds `section_id`,
`changes` (each `{"field", "from", "to"}`), `change_count` and `baseline` (whether
the evaluation baseline was edited too).

On a stack with no review queues table (`StackResources.hitl_table` is empty, as on
a headless stack) the queues' pre-upgrade history is not read; everything else is.

**Raises:** `IDPValidationError` for an unknown `kind`, a `limit` that is not a
number or a `next_token` that is not one this method returned;
`IDPResourceNotFoundError` when the stack has no tracking table;
`IDPProcessingError` when the read fails.

```python
page = client.document.get_history(document_id="batch-123/invoice.pdf", kind="review_results")
while True:
    for entry in page.entries:
        review = entry.details.get("review", {})
        print(entry.at, entry.label, entry.actor, review.get("review_reason_label"), review.get("review_note"))
    if not page.next_token:
        break
    page = client.document.get_history(
        document_id="batch-123/invoice.pdf", kind="review_results", next_token=page.next_token
    )
```

---

## Batch Operations

Operations for processing multiple documents.

### batch.process()

Process multiple documents through the IDP pipeline.

**Parameters:**
- `source` (str, optional): Auto-detected source - directory path, manifest file, or S3 URI
- `manifest` (str, optional): Path to manifest CSV file
- `directory` (str, optional): Local directory path
- `s3_uri` (str, optional): S3 URI (s3://bucket/prefix/)
- `test_set` (str, optional): Test set identifier
- `batch_id` (str, optional): Custom batch ID
- `batch_prefix` (str, optional): Batch ID prefix (default: "sdk-batch"). When `batch_id` is omitted the ID is generated as `<prefix>-<YYYYMMDD-HHMMSS>-<8 hex characters>` (UTC time, then a random suffix), so two batches with the same prefix started in the same second do not share an ID or an S3 prefix. `idp_sdk.generate_timestamped_id(prefix)` produces the same shape.
- `file_pattern` (str, optional): File pattern for filtering (default: "*.pdf")
- `recursive` (bool, optional): Recursively process subdirectories (default: True)
- `number_of_files` (int, optional): Limit number of files to process. With `test_set` it must be at least 1: a limit of `0` is sent to the test runner, which refuses it, so the call raises `IDPProcessingError` (it used to be left out of the request, so the whole test set ran)
- `config_path` (str, optional): Path to custom configuration file
- `config_profile` (alias: `config_version`) (str, optional): Configuration profile to use for processing
- `config_revision` (int, optional): Revision of that profile to pin. Omit it to process under the profile's current configuration
- `context` (str, optional): Context for test set processing
- `test_set_version` (int, optional, keyword-only): Published version of `test_set` to score the run against, the same pin as **Test set version** on the Test Studio run form ([Run pinning](./test-studio.md#run-pinning)). Omit it to score the set's current labels, including corrections still in progress. Only with `test_set`; a value that is not a positive integer raises `IDPConfigurationError` before anything starts, and the stack refuses a version the set has not published. A published version with no stored labels is scored against the current labels while the run records the version; the SDK logs a warning before the run starts
- `attributes` (dict, optional, keyword-only): [Document attributes](./document-attributes.md) for every document in the batch; a manifest row's own `attributes` override them per key. Refused with `test_set`
- `stack_name` (str, optional): Stack name override

**Returns:** `BatchProcessResult` with `batch_id`, `document_ids`, `queued`, `uploaded`, `failed`, `baselines_uploaded`, `source`, `output_prefix`, and `timestamp`

```python
# From directory
result = client.batch.process(source="./documents/")

# From manifest
result = client.batch.process(source="./manifest.csv")

# From S3
result = client.batch.process(source="s3://bucket/path/")

# With options
result = client.batch.process(
    source="./documents/",
    batch_prefix="my-batch",
    file_pattern="*.pdf",
    recursive=True,
    number_of_files=10,
    config_path="./config.yaml",
    config_profile="v2"
)

print(f"Batch ID: {result.batch_id}")
print(f"Documents queued: {result.queued}")

# A test set run scored against published version 3 of its labels,
# under revision 7 of a profile
run = client.batch.process(
    test_set="invoices",
    config_profile="tuning",
    config_revision=7,
    test_set_version=3,
    context="baseline",
)
```

### batch.process_test_set()

Start a test run of a stored test set. This is the run `process(test_set=...)`
starts, and the one `idp-cli process --test-set` starts; it raises the SDK's own
errors rather than wrapping them in `Batch processing failed: ...`, and reports what
it is doing through `progress`.

**Parameters:**
- `test_set` (str, required): The test set's id, its folder in the test set bucket
- `context` (str, optional, keyword-only): A description stored with the run
- `number_of_files` (int, optional, keyword-only): Process only this many of the
  test set's files. `0` is sent to the test runner as given, which refuses it, so the
  call raises `IDPProcessingError`
- `config_profile` (alias: `config_version`) (str, optional, keyword-only):
  Configuration profile to run under
- `config_revision` (int, optional, keyword-only): Revision of that profile to pin
- `test_set_version` (int, optional, keyword-only): Published version of the test set
  to score the run against, as on `process` above. A value that is not a positive
  integer raises `IDPConfigurationError` before anything is invoked. A version with no
  stored labels is scored against the current labels while the run records the
  version; it is reported as the `no_stored_labels` event, and logged as a warning,
  before the run starts
- `stack_name` (str, optional, keyword-only): Stack name override
- `progress` (callable, optional, keyword-only): `progress(event, details)`, called
  as the run starts. `idp_sdk.TEST_SET_PROGRESS_EVENTS` lists every event with the
  keys of its `details`

**Returns:** `BatchProcessResult` whose `batch_id` is the test run id. Its
`document_ids` are `<test run id>/<file>` for every file under the test set's
`input/` folder, however many there are, cut to the runner's `filesCount` when
`number_of_files` was given.

The stack's test-set resolver is invoked first, so a test set folder uploaded since
the last listing is registered. It is optional: a resolver that is missing, cannot be
looked up, or fails is reported through `progress` (and logged as a warning) and the
run still starts. The test runner is required. A stack without one, or without a test set bucket,
raises `IDPResourceNotFoundError` before any run starts; a runner that answers an error, or a status other than
200, raises `IDPProcessingError`. Once the run has started, a test set listing that
fails is reported as `document_ids_failed` and the run is still returned, with no
document ids; `get_status` reads its documents from the run's record.

```python
from idp_sdk import TEST_SET_PROGRESS_EVENTS

def show(event, details):
    print(event, details)

run = client.batch.process_test_set(
    "fcc-example-test", number_of_files=10, config_profile="v2", progress=show
)
status = client.batch.get_status(run.batch_id)
```

### batch.detect_test_sets()

Have the stack register test set folders uploaded since its last listing, the step
`process_test_set` runs first. It invokes the stack's test-set resolver and raises
nothing: a resolver that is missing or fails is reported through `progress` and
logged as a warning. `idp-cli generate-manifest --test-set` calls it after
uploading a test set.

**Parameters:**
- `test_set` (str, optional): The test set this is for, named in the
  `resolver_started` event; the resolver registers every new folder
- `stack_name` (str, optional, keyword-only): Stack name override
- `progress` (callable, optional, keyword-only): `progress(event, details)`; the
  `resolver_*` events of `idp_sdk.TEST_SET_PROGRESS_EVENTS`

### batch.get_status()

Get processing status for all documents in a batch.

**Parameters:**
- `batch_id` (str, required): Batch identifier, or the id of a test run (the
  `testRunId` that `process --test-set` and Test Studio start)
- `stack_name` (str, optional): Stack name override

**Returns:** `BatchStatus` with `batch_id`, `documents` (list of DocumentStatus), `total`, `completed`, `failed`, `in_progress`, `queued`, `awaiting_review`, `success_rate`, and `all_complete`

**A test run is read from its record in the tracking table.** It has no batch
metadata, so its documents are the files the run's file copier lists,
`<test run id>/<file>`. Until the copier has listed them the status has no
documents and `all_complete` is false. Until the run's own status is a terminal
one (`COMPLETE`, `PARTIAL_COMPLETE`, `ABORTED` or `FAILED`, the set
`idp_common.testrun_status.RUN_STATUS_TERMINAL` holds), a document with no tracking
row is reported under `queued` however long the copying takes; once the run has
ended it settles as described below. A run that ended before any file was listed
raises `IDPProcessingError` with the run's status and error. Reading the run's
record needs `dynamodb:GetItem` on the stack's tracking table; when that read
fails for any reason other than a missing table, `IDPProcessingError` is raised
rather than "Batch not found". The record is read whenever the batch's metadata
object in the output bucket is absent, which S3 reports as `NoSuchKey`, or as
`AccessDenied` to a caller that may read the bucket's objects but not list them. `batch.get_document_ids`, `get_results`,
`get_confidence` and `download_sources` read a test run the same way.
`download_results` does not need the record: it lists the output bucket under the
run id directly.

⚠️ **`all_complete` is the only correct thing to poll on.** It is
`completed + failed + awaiting_review == total` — true once no document is
queued or running — and it is what accounts for a document that has
been accepted but has no tracking row yet — the row is written asynchronously by
the queue sender, so for the first 60 seconds of a batch such a document is
reported under `queued` rather than `failed`. Re-deriving completeness from the
counters (for example, stopping as soon as `completed > 0 or failed > 0`) stops
early on a batch that has not started, which is the defect
[#1338](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1338)
fixed. Past that window a document with no row is reported as failed with
`Document not found in tracking table`; `IDP_NOT_FOUND_GRACE_SECONDS` sets the
window.

**A document waiting for human review settles the batch without completing it.**
With Review Routing on, a document that a routing rule holds for review (with the
built-in routing rules, one that raises a confidence alert, for example) ends its
first processing run as `HITL_IN_PROGRESS` and stays there until its review ends
in the web UI's review queues (completed, rejected or sent back). `get_status` counts it in
`awaiting_review` (bucket `awaiting_review`), not in `in_progress`, and
`all_complete` treats it as settled, so a polling loop ends rather than waiting
on a person. `all_complete` is therefore not "every document has an outcome":
check `awaiting_review` before treating the batch's results as final, and poll
again after the reviews to see each document's outcome. `success_rate` is over
completed and failed documents only.

⚠️ **Read a document's progress bucket from `doc.bucket`, not from
`doc.status`.** `NOT_FOUND` is the one status whose bucket is not a function of
the status: inside the window it means "queued", past it "failed", and the
status string is the same either way, so code that derives a bucket from the
status counts an in-flight document as a failure. `bucket` is one of `queued`,
`running`, `completed`, `failed` or `awaiting_review`, and `get_status` sets it on every document
it returns. It is `Optional`, because `DocumentStatus` has other producers that
record no bucket; fall back to `idp_sdk.classify_document_state(doc.status)`
when it is `None`.

```python
status = client.batch.get_status(batch_id="batch-20250123-123456")

print(f"Total: {status.total}")
print(f"Completed: {status.completed}")
print(f"Failed: {status.failed}")
print(f"Success Rate: {status.success_rate:.1%}")

for doc in status.documents:
    print(f"  {doc.document_id}: {doc.status.value}")
```

### batch.get_documents_status()

Get processing status for named documents, in the shape `batch.get_status()`
returns. Use it when you hold document ids rather than a batch id:
`batch.get_status()` reads its argument as a batch id and raises
`IDPResourceNotFoundError` ("Batch not found") for a document id. This is what
`idp-cli status --document-id` calls.

**Parameters:**
- `document_ids` (list of str, required): Document ids, each the document's key in
  the input bucket (`<batch id>/<file>` for a document `batch.process()` submitted)
- `stack_name` (str, optional): Stack name override

**Returns:** `BatchStatus` whose `batch_id` is the document id (the ids joined with
commas when there are several) and whose `documents` are the named ones. Every
rule under `batch.get_status()` about `all_complete`, `awaiting_review` and
`doc.bucket` applies. When a document's id names a batch that lists it, that
batch's submission time is read, so a document with no tracking record yet is
reported under `queued` during the first 60 seconds, as in its batch; otherwise
it settles at once. Raises `IDPConfigurationError` when no id is given.

```python
status = client.batch.get_documents_status(["batch-123/invoice.pdf"])
print(status.documents[0].status.value)
```

### batch.get_document_ids()

Get all document IDs belonging to a batch. Useful for pre-fetching a document count before a confirmation prompt without triggering the full reprocess pipeline.

**Parameters:**
- `batch_id` (str, required): Batch identifier
- `stack_name` (str, optional): Stack name override

**Returns:** `list[str]` - List of document object keys (S3 keys) in the batch

```python
doc_ids = client.batch.get_document_ids(batch_id="batch-20250123-123456")
print(f"Batch contains {len(doc_ids)} documents")
```

### batch.get_results()

Get extracted metadata and fields for all documents in a batch, with pagination support.

**Parameters:**
- `batch_id` (str, required): Batch identifier
- `section_id` (int, optional): Section number within documents (default: 1)
- `limit` (int, optional): Maximum documents to return per page (default: 10)
- `next_token` (str, optional): Pagination token from previous request
- `stack_name` (str, optional): Stack name override

**Returns:** `dict` with `batch_id`, `section_id`, `count`, `total_in_batch`, `documents` (list of per-document result dicts), and optional `next_token`. A document that carries [document attributes](./document-attributes.md) has an `attributes` key in its result dict; the key is absent otherwise. `get_document_results()` returns the same per-document dict

```python
result = client.batch.get_results(batch_id="batch-20250123-123456", limit=20)

print(f"Showing {result['count']} of {result['total_in_batch']} documents")
for doc in result["documents"]:
    print(f"  {doc['document_id']}: {doc['document_class']} ({doc['status']})")

# Pagination
if result.get("next_token"):
    next_page = client.batch.get_results(
        batch_id="batch-20250123-123456",
        limit=20,
        next_token=result["next_token"]
    )
```

### batch.get_confidence()

Get confidence scores and quality metrics for all documents in a batch, with pagination support.

**Parameters:**
- `batch_id` (str, required): Batch identifier
- `section_id` (int, optional): Section number (default: 1)
- `limit` (int, optional): Maximum documents to return (default: 10)
- `next_token` (str, optional): Pagination token from previous request
- `stack_name` (str, optional): Stack name override

**Returns:** `dict` with `batch_id`, `section_id`, `count`, `total_in_batch`, `documents` (list with per-document confidence attributes), and optional `next_token`

Each entry in `documents` carries `document_id`, `attributes` and `status`. `status` is the document's progress bucket read from the tracking table, the same one `batch.get_status()` reports it under: `COMPLETED`, `HITL_IN_PROGRESS`, `RUNNING`, `QUEUED` or `FAILED`. That holds also when no assessment file exists for the document yet, in which case `attributes` is empty; a document whose tracking record has not been written yet reads `QUEUED` until `NOT_FOUND_GRACE_SECONDS` (60 seconds by default, set by `IDP_NOT_FOUND_GRACE_SECONDS`) have passed since the batch was submitted, and `FAILED` after that. The status lookup does not raise when the tracking query fails: it reports the document as `QUEUED`. A row reads `ERROR` when reading the document's assessment data fails for any reason other than the file being absent.

```python
result = client.batch.get_confidence(batch_id="batch-20250123-123456", limit=20)

for doc in result["documents"]:
    low_conf = [f for f, a in doc["attributes"].items()
                if not a.get("meets_threshold")]
    if low_conf:
        print(f"{doc['document_id']} needs review: {', '.join(low_conf)}")
```

### batch.list()

List recent batch processing jobs with pagination support.

**Parameters:**
- `limit` (int, optional): Maximum number of batches to return (default: 10)
- `next_token` (str, optional): Pagination token from previous request
- `stack_name` (str, optional): Stack name override

**Returns:** `BatchListResult` with `batches` (list of BatchInfo), `count`, and optional `next_token`

```python
# List recent batches
result = client.batch.list(limit=20)

for batch in result.batches:
    print(f"{batch.batch_id}: {batch.queued} docs, {batch.timestamp}")

# Pagination
if result.next_token:
    next_page = client.batch.list(limit=20, next_token=result.next_token)
```

### batch.download_results()

Download processing results (processed outputs) from OutputBucket for all documents in a batch.

**Parameters:**
- `batch_id` (str, required): Batch identifier
- `output_dir` (str, required): Local directory to save results
- `file_types` (list[str], optional): File types to download - "pages", "sections", "summary", "evaluation", or "all" (default: ["all"])
- `stack_name` (str, optional): Stack name override

**Returns:** `BatchDownloadResult` with `files_downloaded`, `documents_downloaded`, and `output_dir`

```python
result = client.batch.download_results(
    batch_id="batch-20250123-123456",
    output_dir="./results",
    file_types=["summary", "sections"]
)

print(f"Downloaded {result.files_downloaded} files")
```

### batch.list_versions()

List the processing-run versions recorded for a document, newest first.

**Parameters:**
- `document_id` (str, required): The document's S3 object key (its tracking id)
- `stack_name` (str, optional): Stack name override

**Returns:** `list[dict]` — one run record per version, with `RunId`, `CompletionTime`, `ConfigVersion`, `FileCount`, `ManifestUri` and more. Raises `IDPResourceNotFoundError` if the stack's tracking table cannot be resolved.

### batch.download_version()

Download the exact output bytes of one document version. Each output object is fetched by the S3 `VersionId` pinned in that run's manifest, so the download reflects that run even if later runs have overwritten the objects.

**Parameters:**
- `document_id` (str, required): The document's S3 object key
- `run_id` (str, required): Run identifier, from `list_versions()`
- `output_dir` (str, required): Local directory to save results
- `stack_name` (str, optional): Stack name override

**Returns:** `BatchDownloadResult` with `files_downloaded`, `documents_downloaded` and `output_dir`. Raises `ValueError` ("No manifest found for version ...") when the run has no manifest, which S3 reports as `NoSuchKey`, or as `AccessDenied` to a caller that may read the bucket's objects but not list them; any other S3 error is raised as it is.

```python
versions = client.batch.list_versions(document_id="invoices/inv-001.pdf")
client.batch.download_version(
    document_id="invoices/inv-001.pdf",
    run_id=versions[0]["RunId"],
    output_dir="./inv-001-latest",
)
```

### batch.download_sources()

Download original source files from InputBucket for all documents in a batch.

**Parameters:**
- `batch_id` (str, required): Batch identifier
- `output_dir` (str, required): Local directory to save source files
- `stack_name` (str, optional): Stack name override

**Returns:** `BatchDownloadResult` with `files_downloaded`, `documents_downloaded`, and `output_dir`

```python
result = client.batch.download_sources(
    batch_id="batch-20250123-123456",
    output_dir="./source_files"
)

print(f"Downloaded {result.files_downloaded} source files")
```

### batch.delete_documents()

Permanently delete documents and their associated data from InputBucket, OutputBucket, and DynamoDB. Select documents by batch ID or wildcard pattern.

**Parameters:**
- `batch_id` (str, optional): Batch identifier. Selects documents **under** that
  batch — the id is matched as a leading path segment, so `batch-1` selects
  `batch-1/a.pdf` and **not** `batch-10/b.pdf`. Use `pattern` for substring or
  wildcard selection.
- `pattern` (str, optional): Wildcard pattern to match document keys (e.g., `"batch-123/*.pdf"`, `"*invoice*"`)
- `status_filter` (str, optional): Only select documents whose current status is exactly this value (e.g., "FAILED", "COMPLETED"). It must be one of `idp_common.models.DOCUMENT_STATUS_VALUES`, the same set `idp-cli delete-documents --status-filter` offers. A document still being processed carries the name of its current step, such as `OCR` or `EXTRACTING`; there is no `PROCESSING` status, and any value outside the set, including `PROCESSING`, raises `IDPConfigurationError` before anything is read
- `stack_name` (str, optional): Stack name override
- `dry_run` (bool, optional): If True, simulate deletion without actually deleting (default: False)
- `continue_on_error` (bool, optional): Continue deleting if one document fails (default: True)

**Note:** Must specify either `batch_id` or `pattern` (not both). A missing or empty
selector raises `IDPConfigurationError` before anything is read.

**Returns:** `BatchDeletionResult` with `success`, `deleted_count`, `failed_count`, `total_count`, `dry_run`, and `results` (list of DocumentDeletionResult)

⚠️ **A failure while selecting the documents raises `IDPProcessingError`; it is not
reported as a success with nothing deleted.** `success=True, deleted_count=0` means the
selector matched no documents — an empty batch, or a status filter nothing satisfied —
and nothing else. A throttled or rejected table scan, or a table that does not exist,
reaches you as an exception naming the cause, so a retry is your decision to make rather
than something the result hides.

Documents are selected by their tracking record's key, so a record whose `ObjectKey`
attribute is a number, null or missing is selected with the rest of its batch, and a
warning is logged naming it, instead of the call raising. A document with several
processing runs appears once in `results` and is counted once in `total_count`.

```python
# Delete entire batch
result = client.batch.delete_documents(batch_id="batch-123")

# Delete with status filter
result = client.batch.delete_documents(
    batch_id="batch-123",
    status_filter="FAILED"
)

# Delete by wildcard pattern
result = client.batch.delete_documents(
    pattern="batch-123/*.pdf"
)

# Delete all failed invoices across batches
result = client.batch.delete_documents(
    pattern="*invoice*",
    status_filter="FAILED"
)

# Dry run
result = client.batch.delete_documents(
    batch_id="batch-123",
    dry_run=True
)

print(f"Deleted: {result.deleted_count}/{result.total_count}")
```

### batch.reprocess()

Process existing documents again, starting at a step. As for
[`document.reprocess()`](#documentreprocess), the stack does the work for each
document, and the same permissions are needed.

**Parameters:**
- `step` (str or RerunStep, optional): The step the runs start at (default `"beginning"`); the values are those of `document.reprocess()`
- `document_ids` (list[str], optional): Specific document IDs to reprocess
- `batch_id` (str, optional): Batch ID to reprocess all documents in batch
- `skip` (sequence of str or RerunStep, optional): Optional steps the runs leave out
- `version`, `revision` (optional): Configuration profile and revision to run under
- `stack_name` (str, optional): Stack name override

**Note:** Must specify either `document_ids` or `batch_id`

**Returns:** `BatchReprocessResult` with `documents_queued`, `documents_failed`, `failed_documents`, `step`, and `results`: one `DocumentReprocessResult` per document, with its `status`, `start_step`, `reason` and `message`. A document that cannot be reprocessed does not stop the others.

Each entry of `failed_documents` has an `object_key`, an `error`, a `status`
(`REFUSED` or `FAILED`) and a `reason`. `error` is the stack's message for that
document and `reason` its reason code (`RUN_IN_PROGRESS`, `OUTPUT_MISSING`,
`MALWARE_GATE`, …), so each document that was not queued carries its own failure.

```python
from idp_sdk import RerunStep

# Reprocess batch
result = client.batch.reprocess(
    step=RerunStep.EXTRACTION,
    batch_id="batch-20250123-123456"
)

# Reprocess specific documents
result = client.batch.reprocess(
    step="classification",
    document_ids=["batch/doc1.pdf", "batch/doc2.pdf"]
)

print(f"Queued: {result.documents_queued}")
```

### batch.stop_workflows()

Stop all running Step Functions workflows and purge the SQS queue. Unless `skip_purge` is set, it also aborts the documents that have not started: `QUEUED` ones, and `MALWARE_SCANNING` ones held at the malware-scanning gate.

**Parameters:**
- `stack_name` (str, optional): Stack name override
- `skip_purge` (bool, optional): Skip purging the SQS queue (default: False)
- `skip_stop` (bool, optional): Skip stopping executions (default: False)

**Returns:** `StopWorkflowsResult` with `executions_stopped` (`ExecutionsStoppedResult`), `documents_aborted` (`DocumentsAbortedResult`), and `queue_purged`

```python
result = client.batch.stop_workflows()

print(f"Queue purged: {result.queue_purged}")
if result.executions_stopped:
    print(f"Executions stopped: {result.executions_stopped.total_stopped}")
if result.documents_aborted:
    aborted = result.documents_aborted
    print(f"Documents aborted: {aborted.documents_aborted}")
    # Admitted, started or re-uploaded before the abort's write; left as they were
    print(f"Already moved on: {aborted.documents_moved_on}")
    print(f"Could not be updated: {aborted.documents_failed}")
```

---

## Evaluation Operations

Operations for baseline comparison and accuracy measurement.

### evaluation.create_baseline()

Create evaluation baseline for a document to enable automated accuracy testing.

**Parameters:**
- `document_id` (str, required): Document identifier (S3 key)
- `baseline_data` (dict, required): Expected extraction results with sections and fields
- `metadata` (dict, optional): Optional metadata (created_by, purpose, etc.)
- `stack_name` (str, optional): Stack name override

**Returns:** `dict` with baseline creation result

```python
baseline = {
    "sections": [
        {
            "section_id": 1,
            "document_class": "invoice",
            "fields": {
                "invoice_number": "INV-12345",
                "total_amount": "1250.00",
                "invoice_date": "2024-01-15"
            }
        }
    ]
}

result = client.evaluation.create_baseline(
    document_id="test-invoice-001.pdf",
    baseline_data=baseline,
    metadata={"created_by": "qa_team"}
)
```

### evaluation.use_as_baseline()

Promote a processed document's output to the evaluation baseline — the
programmatic equivalent of the web UI's **More Actions › Use As Evaluation Baseline** (Admin, Author).
Copies the document's own output (not that of a document stored beneath its key)
into the evaluation baseline bucket and sets the existing tracking record's
`EvaluationStatus` to `BASELINE_AVAILABLE`; it never creates a record. Runs
synchronously. Unlike the web UI action, it does not refuse a document that is
still processing or one belonging to a Test Studio run.

Unlike `create_baseline()` (which writes a baseline you construct yourself from
a `baseline_data` dict), this captures an already-processed document's own
output as the baseline.

**Parameters:**
- `document_id` (str, required): Document identifier (S3 key) of a processed document
- `stack_name` (str, optional): Stack name override

**Returns:** `UseAsBaselineResult` with `document_id`, `files_copied`, `evaluation_status`, and `timestamp`

**Raises:** `IDPResourceNotFoundError` if the document has no output (e.g. not finished processing); `IDPProcessingError` if the copy fails.

```python
result = client.evaluation.use_as_baseline(
    document_id="loan-12345/package.pdf"
)
print(f"Copied {result.files_copied} files; status={result.evaluation_status}")
```

### evaluation.get_report()

Get evaluation report comparing extraction results to baseline.

**Parameters:**
- `document_id` (str, required): Document identifier (S3 key)
- `section_id` (int, optional): Section number (default: 1)
- `stack_name` (str, optional): Stack name override

**Returns:** `EvaluationReport` with `document_id`, `section_id`, `document_class`,
the section's `accuracy` / `precision` / `recall` / `f1_score`, a list of
`field_comparisons`, and the document-level `overall_metrics`

The report is read from the evaluation artifact the pipeline writes at
`<document key>/evaluation/results.json` in the output bucket, so the document
must have been evaluated against a baseline first — see
[evaluation.use_as_baseline()](#evaluationuse_as_baseline). If it has not, or if
the results contain no such section, the call raises
`IDPResourceNotFoundError`.

Every score is `Optional[float]`: a section whose evaluation failed records no
metrics rather than a zero.

Each entry in `field_comparisons` is a `FieldComparison` with `attribute`,
`expected`, `actual`, `matched`, `score`, `method` (the comparator that produced
the score — `EXACT`, `FUZZY`, `LLM`, …) and `reason`. `expected` and `actual` hold
whatever the schema declared for the attribute, so they may be scalars, lists or
nested objects.

Because the scores are optional and `overall_metrics` may be `{}`, format them
only once you have checked — a bare `f"{report.accuracy:.1%}"` raises `TypeError`
on a section that recorded no metrics, and `overall_metrics['accuracy']` raises
`KeyError` on a document that recorded none.

```python
def pct(value):
    return f"{value:.1%}" if value is not None else "n/a"


report = client.evaluation.get_report(document_id="test-invoice-001.pdf")

print(f"Section {report.section_id} ({report.document_class})")
print(f"Accuracy: {pct(report.accuracy)}  F1: {pct(report.f1_score)}")
print(f"Document overall accuracy: {pct(report.overall_metrics.get('accuracy'))}")

for field in report.field_comparisons:
    if field.matched:
        print(f"✓ {field.attribute}: {field.actual}")
    else:
        print(
            f"✗ {field.attribute}: expected {field.expected!r}, "
            f"got {field.actual!r} ({field.reason})"
        )
```

### evaluation.get_metrics()

Get aggregated evaluation metrics across multiple documents.

**Parameters:**
- `start_date` (str, optional): Filter by start date (ISO format: "2024-01-15")
- `end_date` (str, optional): Filter by end date (ISO format: "2024-01-31")
- `document_class` (str, optional): Filter by document type (e.g., "invoice")
- `batch_id` (str, optional): Filter by batch identifier
- `stack_name` (str, optional): Stack name override

**Returns:** `EvaluationMetrics` with `total_documents`, `avg_accuracy`,
`avg_precision`, `avg_recall`, `avg_f1_score`, `by_document_class`, and the
`start_date` / `end_date` / `document_class` filters echoed back

The four `avg_*` scores aggregate **documents** — one `overall_metrics` block
each. `by_document_class` aggregates **sections**, because a document class is a
property of a section rather than of the whole document, and maps each class to
`{"count", "avg_accuracy", "avg_precision", "avg_recall", "avg_f1_score"}`. A
document with an invoice section and a receipt section contributes one to
`total_documents` and one section to each class, so the class counts can sum to
more than `total_documents`.

⚠️ **Passing `document_class` sets the four top-level averages to `None`.** They
come from whole-document metrics, which cannot answer a question about one class
of section — a class-filtered `avg_accuracy` would be a real number measuring
something other than what was asked for. The class-scoped answer is
`by_document_class[document_class]`. The filter still narrows which documents are
counted and which sections appear in the breakdown.

Every average is `Optional[float]` for a second reason too: a section the pipeline
excluded or failed to evaluate carries no scores, and a class where none of them
did reports `None` rather than `0.0`.

```python
def pct(value):
    return f"{value:.1%}" if value is not None else "n/a"


metrics = client.evaluation.get_metrics(
    start_date="2024-01-01",
    end_date="2024-01-31"
)

print(f"Documents evaluated: {metrics.total_documents}")
print(f"Average accuracy: {pct(metrics.avg_accuracy)}")
print(f"Average F1: {pct(metrics.avg_f1_score)}")

for doc_class, stats in metrics.by_document_class.items():
    print(f"{doc_class}: {stats['count']} sections, {pct(stats['avg_accuracy'])}")

# Scoped to one class: read the breakdown, not the top-level averages. A class
# that matched no section is simply absent from the breakdown, so use .get().
invoices = client.evaluation.get_metrics(document_class="invoice")
assert invoices.avg_accuracy is None

stats = invoices.by_document_class.get("invoice")
if stats is None:
    print("No invoice sections have been evaluated")
else:
    print(f"Invoice sections: {stats['count']}, {pct(stats['avg_accuracy'])}")
```

### evaluation.list_baselines()

List evaluation baselines with pagination support.

**Parameters:**
- `limit` (int, optional): Maximum number of baselines to return (default: 100)
- `next_token` (str, optional): Pagination token from previous request
- `stack_name` (str, optional): Stack name override

**Returns:** `EvaluationBaselineListResult` with `baselines` (list of
`BaselineInfo`), `count`, and optional `next_token`

`count` is the number of baselines in this page; an S3 prefix listing reports no
bucket-wide total. Each `BaselineInfo` carries `document_id` and `s3_location`;
`created_date` and `size_bytes` stay `None` here, because a prefix listing returns
neither — stat the objects yourself if you need them.

```python
result = client.evaluation.list_baselines(limit=50)

for baseline in result.baselines:
    print(f"{baseline.document_id} -> {baseline.s3_location}")

if result.next_token:
    next_page = client.evaluation.list_baselines(limit=50, next_token=result.next_token)
```

### evaluation.delete_baseline()

Delete evaluation baseline for a document.

**Parameters:**
- `document_id` (str, required): Document identifier (S3 key)
- `stack_name` (str, optional): Stack name override

**Returns:** `dict` with deletion result

```python
result = client.evaluation.delete_baseline(document_id="test-invoice-001.pdf")
print(f"Deleted: {result['success']}")
```

---

## Fit Check Operations

### fit_check.run()

Run a folder of sample documents through the stack and write `fit-report.json` and
`fit-report.md`. The operation behind `idp-cli fit-check`; see
[Fit Check](./fit-check.md) for what it uploads, the report fields and cleanup.

**Parameters:**
- `samples_dir` (str): Folder of sample documents
- `stack_name` (str, optional): Stack name override
- `description` (str, optional): Description of the documents, for Quick Start
- `config_profile` (str, optional): Existing profile to use instead of generating a new one
- `ground_truth_dir` (str, optional): Baseline folders, one per sample file name
- `output_dir` (str, optional): Report folder (default `./fit-check-<timestamp>/`)
- `cleanup` (bool): Delete the run's documents, baselines and generated profile when done
- `max_documents` (int): Refuse to run when more files than this can be processed (default 50)
- `timeout_seconds` (int): How long to wait for processing (default 3600)
- `from_record` (str, optional): Rebuild the report from a `fit-run-record.json`, offline
- `progress` (callable, optional): Receives one progress line at a time

**Returns:** `FitCheckResult` with `report` (the `fit-report.json` content), the file
paths, `config_profile`, `batch_id`, `guard` (the active profile's name and the
before and after SHA-256 hashes) and `cleanup`.

**Raises:** `IDPValidationError` when no sample can be processed or more than
`max_documents` can; `IDPProcessingError` when no configuration could be generated;
`IDPError` when the active profile or `Config#default` changed during the run.

```python
result = client.fit_check.run("./samples-to-check/", cleanup=True)
print(result.report["summary"])
```

---

## Assessment Operations

Operations for quality metrics and confidence scoring.

### assessment.get_confidence()

Get confidence scores for all extracted fields in a document section.

**Parameters:**
- `document_id` (str, required): Document identifier (S3 key)
- `section_id` (int, optional): Section number (default: 1)
- `stack_name` (str, optional): Stack name override

**Returns:** `AssessmentConfidenceResult` with `document_id`, `section_id`, and `attributes` (dict of AssessmentFieldConfidence)

**AssessmentFieldConfidence fields:**
- `confidence`: Float 0.0-1.0 (e.g., 0.95 = 95% confident)
- `confidence_threshold`: Minimum acceptable confidence from config
- `meets_threshold`: Boolean indicating if confidence is acceptable
- `reason`: Explanation for the confidence level

```python
confidence = client.assessment.get_confidence(document_id="batch-001/invoice.pdf")

# Check if any fields need review
low_conf_fields = [
    field for field, attr in confidence.attributes.items()
    if not attr.meets_threshold
]

if low_conf_fields:
    print(f"Review needed for: {', '.join(low_conf_fields)}")

# Get confidence for specific field
total_amount = confidence.attributes.get("total_amount")
if total_amount:
    print(f"Total amount confidence: {total_amount.confidence:.2%}")
    print(f"Meets threshold: {total_amount.meets_threshold}")
```

### assessment.get_geometry()

Get bounding box coordinates for all extracted fields in a document section.

**Parameters:**
- `document_id` (str, required): Document identifier (S3 key)
- `section_id` (int, optional): Section number (default: 1)
- `stack_name` (str, optional): Stack name override

**Returns:** `AssessmentGeometryResult` with `document_id`, `section_id`, and `attributes` (dict of AssessmentFieldGeometry)

**AssessmentFieldGeometry fields:**
- `page`: Page number where field was found (1-indexed)
- `bbox`: Normalized bounding box [left, top, width, height] (0.0-1.0)
- `bounding_box`: Absolute pixel coordinates {Left, Top, Width, Height}

```python
geometry = client.assessment.get_geometry(document_id="batch-001/invoice.pdf")

# Highlight fields in document viewer
for field_name, geo in geometry.attributes.items():
    print(f"{field_name} found on page {geo.page}")
    # Draw rectangle at normalized coordinates
    draw_highlight(
        page=geo.page,
        left=geo.bbox[0],
        top=geo.bbox[1],
        width=geo.bbox[2],
        height=geo.bbox[3]
    )
```

### assessment.get_metrics()

Get aggregated quality metrics across multiple documents.

**Parameters:**
- `start_date` (str, optional): Filter by start date (ISO format: "2024-01-15")
- `end_date` (str, optional): Filter by end date (ISO format: "2024-01-31")
- `document_class` (str, optional): Filter by document type (e.g., "invoice")
- `batch_id` (str, optional): Filter by batch identifier
- `stack_name` (str, optional): Stack name override

**Returns:** `dict` with aggregated metrics

```python
metrics = client.assessment.get_metrics(
    start_date="2024-01-15",
    end_date="2024-01-15"
)

print(f"Processed: {metrics['total_documents']} documents")
print(f"Avg confidence: {metrics['average_confidence']:.2%}")
print(f"SLA compliance: {metrics['threshold_compliance']:.2%}")
```

---

## Attribute Operations

Look documents up by a [document attribute](./document-attributes.md#looking-documents-up-by-attribute),
and manage which attribute keys the stack indexes. These calls use your AWS
credentials directly, so they are not filtered by a web UI user's configuration
scope.

### attributes.indexed_keys() and attributes.set_indexed_keys()

`indexed_keys()` returns the indexed keys (empty by default).
`set_indexed_keys(keys)` replaces them and returns what was stored; invalid keys,
or more than 20, raise `IDPValidationError`.

### attributes.lookup()

**Parameters:**
- `key` (str, required): an indexed attribute key
- `value` (str, int, float or bool, required): the value, with the type it was
  stored with (`1` and `"1"` are different values); a list-valued attribute matches
  any one of its elements
- `limit` (int, optional): documents per page (default 50, at most 100)
- `next_token` (str, optional): the token a previous page returned

**Returns:** `AttributeLookupResult` with `documents` (each an
`AttributeLookupDocument`: `document_id`, `status`, `config_version`,
`initial_event_time`, `completion_time`, `attributes`) and `next_token`. A page can
hold fewer documents than `limit`, even none, while `next_token` is set. A key that
is not indexed raises `IDPValidationError`.

```python
client.attributes.set_indexed_keys(["account_id"])
client.attributes.backfill_index()
page = client.attributes.lookup("account_id", "ACME-0042")
for doc in page.documents:
    print(doc.document_id, doc.status)
```

### attributes.backfill_index()

Re-syncs every document's index entries with the current indexed keys: for
documents ingested before a key was added, and to remove entries for keys no longer
indexed. Scans the whole tracking table. `dry_run=True` counts what would change.
Returns `AttributeIndexBackfillResult` (`indexed_keys`, `documents`, `written`,
`deleted`, `skipped_values`, `dry_run`).

## Search Operations

Operations for knowledge base queries and semantic search.

### search.query()

Query knowledge base with natural language questions.

**Parameters:**
- `question` (str, required): Natural language question
- `document_ids` (list[str], optional): Limit search to specific documents
- `limit` (int, optional): Maximum number of results to return (default: 10)
- `next_token` (str, optional): Pagination token from previous request
- `stack_name` (str, optional): Stack name override

**Returns:** `SearchResult` with `answer`, `citations`, `confidence`, and optional `next_token`

When the knowledge base matches nothing, `answer` is `""`, `citations` is empty and
`confidence` is `None` — so "no answer" stays distinguishable from "an answer the
model scored at zero". Guard on `result.answer` before formatting `confidence`.

Each entry in `citations` is a `SearchCitation` with `text`, its own retrieval
`confidence`, and a `document` (`SearchDocumentReference`) carrying `document_id`
plus `section_id` and `page` where the knowledge base could localise the passage.
Those two are `Optional[int]`: a citation the knowledge base did not localise
leaves them unset.

```python
# Ask a question
result = client.search.query(
    question="What is the total amount on invoice INV-12345?"
)

if not result.answer:
    print("No answer found")
else:
    print(f"Answer: {result.answer}")
    print(f"Confidence: {result.confidence:.1%}")

for citation in result.citations:
    print(f"Source: {citation.document.document_id}")
    print(f"Page: {citation.document.page}")
    print(f"Text: {citation.text}")

# Search within specific documents
result = client.search.query(
    question="What is the vendor name?",
    document_ids=["batch-001/invoice1.pdf", "batch-001/invoice2.pdf"]
)
```

---

## Stack Operations

Operations for deploying and managing IDP stacks.

### stack.deploy()

Deploy or update an IDP CloudFormation stack.

**Parameters:**
- `stack_name` (str, optional): CloudFormation stack name (uses client default if not provided)
- `admin_email` (str, optional): Admin user email — required for new stacks
- `template_url` (str, optional): URL to CloudFormation template in S3
- `template_path` (str, optional): Local path to CloudFormation template file
- `from_code` (str, optional): Path to project root for building from source
- `custom_config` (str, optional): Path to local config file or S3 URI
- `max_concurrent` (int, optional): Maximum concurrent workflows
- `log_level` (str, optional): Logging level (DEBUG, INFO, WARN, ERROR)
- `enable_hitl` (bool, optional): Enable Human-in-the-Loop
- `parameters` (dict, optional): Additional CloudFormation parameters
- `wait` (bool, optional): Wait for operation to complete (default: True)
- `no_rollback` (bool, optional): Disable rollback on failure (default: False)
- `role_arn` (str, optional): CloudFormation service role ARN
- `ecr_repository` (str, optional): An ECR repository you own, in the stack's Region, holding the release's images; sets `ExternalImageRepositoryUri` (see `idp-cli deploy --ecr-repository`). `stack.validate_ecr_repository(uri)` applies the same check on its own and raises `ValueError` naming the problem; an empty string switches back to the stack's own repository

**Returns:** `StackDeploymentResult` with `success`, `operation`, `status`, `stack_name`, `stack_id`, `outputs`, and `error`

```python
from idp_sdk import Pattern

result = client.stack.deploy(
    stack_name="my-new-stack",
    admin_email="admin@example.com",
    max_concurrent=100,
    wait=True
)

if result.success:
    print(f"Stack deployed: {result.stack_name}")
    print(f"Outputs: {result.outputs}")
```

### upgrade.check()

The pre-flight for an in-place upgrade: what the update will do to the previous release's functions, and every reason it would be refused. `client.stack.deploy` does not call it; `idp-cli deploy` does before it updates an existing stack.

**Parameters:**
- `stack_name` (str, optional): the deployed stack (uses the client default if not provided)
- `template_path` (str, optional) or `template_url` (str, optional): the template the update will deploy, a local file or an S3 or HTTPS URL. Without one only the stack-side checks run

**Returns:** an `UpgradePlan` (`idp_sdk._core.upgrade`) with `ok` (False when the update would be refused), `is_upgrade` (the update replaces previous-release zip functions), `refusals`, `notes`, `to_shim` (the previous-release functions `UpgradeNeutraliser` will shim), `shimmed` (functions that carry the shim now), `importers`, `deployed_version`, `target_version`, and `lines()`, the printable report.

```python
plan = client.upgrade.check(stack_name="my-idp", template_url=new_template_url)
print("\n".join(plan.lines()))
if plan.ok:
    client.stack.deploy(stack_name="my-idp", template_url=new_template_url)
```

`upgrade.shimmed_functions(stack_name)` lists the functions of the stack's tree that carry the upgrade shim now, and `upgrade.restore_shims(stack_name)` removes it from each (the handler encoded in the shimmed one, and the layer list without the shim layer; the code is never touched), refusing while the stack is being updated. See [Upgrading from a release whose functions were zip files](./deployment.md#upgrading-from-a-release-whose-functions-were-zip-files).

### upgrade.host_values() and upgrade.reapply_extensions()

The host-value pre-flight and re-apply that `idp-cli deploy` runs around an update of a host with extensions (see [When a host update changes a host value](./feature-platform-developer-guide.md#when-a-host-update-changes-a-host-value)).

- `upgrade.host_values(stack_name, template_path=None, template_url=None, parameters=None, rehearse=True)` creates a change set of the update (`IncludeNestedStacks`, the given `parameters` and every other one at its previous value), reads which host values it changes, deletes it, and names each installed extension that reads one. With `rehearse` each affected extension's re-apply is rehearsed with a change set of its own. Returns a `HostValuePlan` (`idp_sdk._core.host_value_drift`): `prediction.changes` (name to `ValueChange`: `certainty` `will change`, `may change` or `removed`, `new_value` where known), `prediction.complete`, `affected` (each with the names it reads and the `problem` that stops its re-apply, if any), `refusals`, `ok(allow_stale=False)`, `stale_lines()` (what an override leaves stale), `before` (the values published now) and `lines()`.
- `upgrade.host_values_from_terraform_plan(plan_json, stack_name)` does the same from `terraform show -json` of a saved plan.
- `upgrade.reapply_extensions(stack_name, plan=None, extension_ids=None, host_value_source=None, stale=False)` updates extension stacks with the template each runs now and every parameter's previous value, and waits: with `plan`, each one reading a value that differs between `plan.before` and now; with `extension_ids`, those (`host_value_source="ssm"` also switches them to Parameter Store); with `stale`, each one `stale_extensions` reports. Returns one `ReapplyResult` per extension (`outcome` `updated`, `unchanged`, `failed`, `refused`, or `skipped` for an extension the pre-flight found it cannot apply again and the update left stale; `ok` is True for `skipped`, so read `outcome` to know which stay stale).
- `upgrade.stale_extensions(stack_name)` returns `(extension, stale names, unknown names)` for each extension whose stack was last updated while a value it reads held something other than what the host publishes now, from each parameter's history.

```python
plan = client.upgrade.host_values(stack_name="my-idp", template_url=new_template_url)
print("\n".join(plan.lines()))
if plan.ok():
    client.stack.deploy(stack_name="my-idp", template_url=new_template_url, wait=True)
    for result in client.upgrade.reapply_extensions(stack_name="my-idp", plan=plan):
        print(result.text())
```

`client.stack.deploy_terraform(..., allow_stale_extensions=False)` runs the Terraform form itself and reports in the result's `host_value_lines` and `extension_reapply`.

### stack.delete()

Delete an IDP CloudFormation stack.

**Parameters:**
- `stack_name` (str, optional): CloudFormation stack name (uses client default if not provided)
- `empty_buckets` (bool, optional): Empty S3 buckets before deletion (default: False)
- `force_delete_all` (bool, optional): Force delete all retained resources after deletion (default: False)
- `wait` (bool, optional): Wait for deletion to complete (default: True)

**Returns:** `StackDeletionResult` with `success`, `status`, `stack_name`, `stack_id`, `error`, `cleanup_result`, `retained_kms_keys` and `warnings`. `warnings` holds what every cleanup run of the delete has to tell the user, each once: with `force_delete_all` the cleanup runs a second time, and what only that run reports is there too

Before the delete, any running Glue crawler in the stack or its nested stacks is
stopped and waited for (up to ten minutes), because CloudFormation cannot delete a
running crawler; this needs `glue:GetCrawler` and `glue:StopCrawler`, and a crawler
that cannot be stopped is logged and the delete is attempted anyway. A crawler whose
first state read is throttled or hits a service error is read again within the
same ten minutes. Then each
EventBridge Scheduler schedule of the deployment that starts a knowledge base ingestion
job is disabled and every running ingestion job on its data sources is stopped and
waited for (up to 15 minutes, listed again on every poll), because Bedrock cannot
delete a data source while a job runs; this needs `scheduler:GetSchedule`,
`iam:PassRole` on each schedule's role,
`scheduler:UpdateSchedule`, `bedrock:ListIngestionJobs` and `bedrock:StopIngestionJob`,
and what cannot be done is logged and the delete is attempted anyway
(`idp_sdk._core.kb_ingestion`). `delete_terraform` does both from the state (the
crawlers it names, and its schedules and data sources), before it empties any bucket.

With `wait`, once the stack is `DELETE_COMPLETE` the Amazon Textract Insights and
Bedrock Data Automation projects its configuration table records as created by the
stack's blueprint syncs are deleted, and then the blueprints they pinned that are
named for the stack and that no other project still pins, versions first. Nothing
is matched by the `<stack>-` name prefix alone, which another stack's name can
share. Nothing is deleted when the stack
delete fails or is not waited for. The permissions are listed under
[`delete`](./idp-cli.md#delete) in the CLI reference.

With `wait`, and `DeployInVPC=true` on the stack, the network interfaces Lambda left
behind for the stack's functions are deleted too, last, after the `force_delete_all`
cleanup: the functions the stack and its nested stacks hold, and from their events
those an earlier update replaced or removed, are read before the delete, and once the
stack is `DELETE_COMPLETE` the interfaces whose description names one of them exactly
are deleted as each becomes `available`, waiting up to 25 minutes while one is still
attached; after a failed delete, one pass is made without waiting
(`idp_sdk._core.lambda_enis`). An interface still attached at the end, or one that
would not delete, is listed in `warnings`. See
[Network interfaces after a delete](./deployment-private-network.md#network-interfaces-after-a-delete).

With `force_delete_all`, `cleanup_result` lists what the cleanup deleted (`dynamodb_deleted`, `logs_deleted`, `buckets_deleted`), its `errors`, and `kms_keys_retained`: the ids of the retained KMS keys, which it does not delete (see [The retained KMS key](./idp-cli.md#the-retained-kms-key)). `kms_key_users` maps each of those keys to `users`, the DynamoDB tables and S3 buckets still encrypted with it after the cleanup (`"DynamoDB table <name>"`, `"S3 bucket <name>"`), and `unchecked`, what could not be read; schedule a key's deletion only when both are empty. A completed delete without `force_delete_all` reports the same two keys in `retained_kms_keys`, and so does `delete_terraform`; it is `None` when the stack kept no key or its resource list could not be read.

```python
result = client.stack.delete(
    empty_buckets=True,
    force_delete_all=False,
    wait=True
)

print(f"Status: {result.status}")
```

### stack.deploy_terraform() / stack.delete_terraform()

Deploy or destroy the accelerator with Terraform or OpenTofu, from a module published by `publish.build(terraform=True)`. These are what `idp-cli deploy --terraform` and `idp-cli delete --terraform` call; see [Terraform deployments](./idp-cli.md#terraform-deployments-1) for the behaviour.

- `deploy_terraform(stack_name=None, admin_email=None, parameters=None, *, module_url=None, pointer_url=None, terraform_dir=None, terraform_bin="terraform", assume_role_arn=None, allow_replace_stateful=False, allow_replace_retained=False, tags=None, terraform_state=None, cfn_stack_label=None, module_version=None, allow_stale_extensions=False, plan_only=False)` returns a `StackDeploymentResult` (`status="APPLY_COMPLETE"`, the label stack's outputs, and `notes` naming anything the deploy did besides plan and apply: a state moved into S3, a dependency rewrite a cycle needed, inline policies created again, an `idp-awscc-leftovers.tf` kept after the apply and why it was kept). With `plan_only=True` it plans, runs every check, writes the plan as text to `idp-cli-plan.txt` in `terraform_dir` and returns without applying: `operation="PLAN"`, `planned_operation` (`CREATE` or `UPDATE`), `plan_summary` (counts by `create`, `update`, `delete`, `replace`, `import`, `forget`) and `plan_file` (left in place until you delete it); the state is put back as it was, no state bucket or lock table is created (an S3 backend that does not exist yet raises `IDPConfigurationError` before anything is written), and a refused plan raises as it would on a deploy. With no `module_url`, `pointer_url` names an `idp-terraform-latest.json`, and `module_version` (for example `"0.6.15"`) deploys that version from the `idp-terraform-versions.json` index beside the pointer instead of the latest, checking the zip's sha256 against the index entry before anything is written (see [Pinning a version](./terraform.md#pinning-a-version)); `default_terraform_pointer_url(template_url, variant=None)` derives it from a default template URL, for the standard module or the `headless`/`govcloud` one. It applies a saved plan after checking it, and raises `IDPStackError` without applying anything when the plan deletes or replaces a resource that holds data or that CloudFormation would retain (the module's `statefulAddresses` and `retainedAddresses`), unless `allow_replace_stateful=True` (`allow_replace_retained` is the earlier name). A parameter not in `parameters` keeps the value the deployment has, read from its label stack (`NoEcho` ones from the directory's `idp-cli-parameters.json`), and one new in the module takes its default; the kept values and the new parameters' defaults are logged at `INFO`, and a warning naming each changed default at `WARNING` when no label stack can be read, on the `idp_sdk.operations.stack` logger. A plan refused with `Error: Cycle` on an update gets the dependency rewrites `idp_sdk._core.terraform_deploy.plan_through_cycles` makes (the second one clears every recorded dependency of the resources the module declares) and is planned again. After an upgrade from a module before 0.6.16 onto 0.6.16 or later it plans once more and, if that plan only creates `aws_iam_role_policy` resources, applies it and plans again; otherwise it logs a `WARNING` on the `idp_sdk._core.terraform_deploy` logger naming each policy and saying to deploy again, and a follow-up plan that fails is logged as a warning rather than raised. An update whose previous module version cannot be read from the directory's `.terraform/` or `.idp-module/` logs a warning that the check did not run. `init` runs with `-upgrade` only when the sha256 of the module zip differs from the one the directory was last initialised with.
- `tags` (`deploy_terraform`) is a dict of tags for every taggable resource, as CloudFormation stack tags are: `main.tf` passes it to the module's `tags` variable, and to the `aws` provider's `default_tags`, which tags every resource the module creates (a module from before it stopped using `awscc` also merges the variable into its `awscc` resources). It replaces the deployment's tags; `None` keeps the tags the directory's `terraform.tfvars` holds from the previous deploy. `{}` stops passing tags, which removes them from the `aws` resources; on an `awscc` resource of such an older module whose template sets no tags it gives `null`, which the provider may treat as keeping the tags it has. More than 10 tags, or tags for a module whose `idp-terraform.json` has no `tagsVariable`, raise `IDPConfigurationError`.
- `terraform_state` (`deploy_terraform`) is `"s3"`, `"local"` or `None`. `"s3"`: before `init` the SDK creates, or reuses, the S3 bucket `idp-tf-<stack_name>-<account>-<region>` (public access block, versioning, SSE-S3 default encryption, a policy denying non-TLS requests) and the DynamoDB lock table `idp-tf-lock-<stack_name>`, and writes `backend.tf` naming both with `encrypt = true`; on a directory holding a local `terraform.tfstate` it first moves that state into the bucket (`terraform init -migrate-state -force-copy`, checked against `terraform state list`), moving the local files to `~/.idp-cli/terraform-backups/`. `"local"`: the state is `terraform.tfstate` in `terraform_dir`. `None` (the default) is `"s3"` for a new directory and for one whose `backend.tf` the SDK wrote, and keeps the backend of any other directory (`idp_sdk._core.terraform_deploy.default_terraform_state`). Neither the bucket nor the table is deleted by `delete_terraform`. `IDPConfigurationError` is raised for a bucket of that name owned by another account, for `"s3"` on a directory with a local state when the bucket already holds a state for the name, when it has no `main.tf`, or when `terraform init` recorded a backend configured outside `backend.tf`, for `"local"` on a directory whose `backend.tf` the SDK wrote, for `"s3"` on a directory with a `backend.tf` the SDK did not write, and for a first deploy (no state found) of a name whose label stack exists. See [Keeping the state in S3](./terraform.md#keeping-the-state-in-s3).
- `cfn_stack_label` (`deploy_terraform`) set to `False` creates no CloudFormation label stack (the module's `enable_cfn_stack_label = false`), so the deployment makes no CloudFormation call; `True` creates it, and `None` (the default) keeps the choice the directory's `main.tf` records, creating the label for a new directory. Without the label, the SDK addresses the deployment by stack name through its Parameter Store contract only: `stack.get_resources()` and the calls built on it work, and so, on a host of contract revision 3, do the configuration, Test Studio, chat, attributes and tenancy calls (see [How idp-cli finds a deployment](./idp-cli.md#how-idp-cli-finds-a-deployment)). When the label is already off (the directory's `main.tf` records it off and `cfn_stack_label` is not `True`) or a new directory is deployed with `False`, `deploy_terraform` itself makes no CloudFormation call: it does not check for a CloudFormation stack of the same name, keeps parameters from the directory's `idp-cli-parameters.json` rather than from a label, and returns no outputs. Turning off an existing label reads it once more before the apply, for the parameters it records.
- `assume_role_arn` (both) is an IAM role the providers in `main.tf` assume (`aws`, and `awscc` for a module that still uses it): `deploy_terraform` writes it into `main.tf`, and `delete_terraform` rewrites the provider blocks of an idp-cli `main.tf` with it before `init`, keeping the region the deploy recorded there and refusing a client in another region.
- `delete_terraform(stack_name=None, *, terraform_dir=None, terraform_bin="terraform", assume_role_arn=None)` returns a `StackDeletionResult` whose `retained_resources` lists the resources left in place, categorized as `dynamodb_tables`, `log_groups`, `s3_buckets` and `other`; an entry whose identifier is not a readable name (the API Gateway account setting, the KMS key) carries a `display_name`. A retained role keeps its policies. The deployment's API Gateway logging role is kept while the Region's account setting names it (its entry's `display_name` says so, and `warnings` explains), and deleted, so it leaves the list, once the setting names another role or none. The API Gateway account setting's entry then names the role the setting names after the delete, not the one the state recorded; see [The API Gateway logging role](./idp-cli.md#the-api-gateway-logging-role). Its `service_log_groups` lists the log groups Lambda, CodeBuild and Glue created for the destroyed resources, which the destroy leaves: each with `physical_id` (the group name), `created_for` (the state addresses) and `shared`, and, for Glue's shared group, the `log_streams` that are the deployment's.

Both raise `IDPConfigurationError` when the binary is missing or the inputs are invalid, and `IDPStackError` when a Terraform command fails.

### stack.get_resources()

Get stack resource information.

**Returns:** `StackResources` with bucket names, ARNs, and other resource identifiers

```python
resources = client.stack.get_resources()

print(f"Input Bucket: {resources.input_bucket}")
print(f"Output Bucket: {resources.output_bucket}")
print(f"Queue URL: {resources.document_queue_url}")
```

The values come from the deployment's Parameter Store contract
(`/idp/<stack name>/*`, read with `ssm:GetParameters`) when the deployment
publishes contract version 1 revision 2 or later, which a deployment of 0.7.1 or
later with the Feature Platform does, and from the stack's CloudFormation outputs
and resources otherwise. One call uses one source, never a mix of the two. So a
Terraform deployment without its label stack can be addressed, and a caller needs
no `cloudformation:` permission for it. See
[How idp-cli finds a deployment](./idp-cli.md#how-idp-cli-finds-a-deployment).


### stack.section_vector_index()

The stack's section vector index ARN, or `None` when the stack was deployed without
`SectionVectorSearch` ([Section Search](./section-search.md)). The deletes call it
to remove a document's vectors with the document. `get_resources()` carries it as
`section_vector_index` for a stack resolved through CloudFormation; the Parameter
Store contract does not publish it, so for a stack resolved that way this reads the
stack's outputs, and a deployment with no CloudFormation stack answers `None`.

```python
arn = client.stack.section_vector_index()
```

### stack.exists()

Check whether a CloudFormation stack exists.

**Parameters:**
- `stack_name` (str, optional): Stack name override

**Returns:** `bool` — True if the stack exists, False otherwise

```python
if client.stack.exists():
    print("Stack is deployed")
else:
    print("Stack not found")
```

### stack.get_parameters()

Get the parameter values a CloudFormation stack was deployed with.

**Parameters:**
- `stack_name` (str, optional): Stack name override

**Returns:** `dict[str, str]` — `{parameter name: value}`; empty if the stack cannot be read

### stack.get_status()

Get the current CloudFormation status of a stack.

**Parameters:**
- `stack_name` (str, optional): Stack name override

**Returns:** `str` or `None` — CloudFormation status string (e.g., `"UPDATE_IN_PROGRESS"`), or `None` if the stack does not exist

```python
status = client.stack.get_status()
print(f"Stack status: {status}")
```

### stack.check_in_progress()

Check whether a CloudFormation stack has an operation currently in progress.

**Parameters:**
- `stack_name` (str, optional): Stack name override

**Returns:** `StackOperationInProgress` if an operation is in progress, `None` otherwise. The `operation` field is one of `"CREATE"`, `"UPDATE"`, or `"DELETE"`.

```python
in_progress = client.stack.check_in_progress()
if in_progress:
    print(f"Operation in progress: {in_progress.operation} ({in_progress.status})")
```

### stack.monitor()

Monitor a CloudFormation stack operation until it reaches a terminal state. Blocks until the operation completes or fails.

**Parameters:**
- `stack_name` (str, optional): Stack name override
- `operation` (str, optional): Operation type being monitored: `"CREATE"`, `"UPDATE"`, or `"DELETE"` (default: `"UPDATE"`)
- `poll_interval_seconds` (int, optional): Seconds between CloudFormation API polls (default: 10)
- `clean_up_after_delete` (bool, optional): After a `"DELETE"` completes, clean up after the stack as a waited `stack.delete()` does (default: `True`); `False` only observes

**Returns:** `StackMonitorResult` with `success`, `operation`, `status`, `stack_name`, `outputs`, `error` and `warnings`

A `"DELETE"` that completes is followed, unless `clean_up_after_delete=False`, by the cleanup a waited `stack.delete()` runs for the stack the call saw being deleted: the stack's own log groups and resource policies that CloudFormation does not track, its permissions-boundary policy, its CloudFront response headers policy, the two retained Knowledge Base roles (see [The Knowledge Base roles](./idp-cli.md#the-knowledge-base-roles)), and the retained API Gateway logging role (see [The API Gateway logging role](./idp-cli.md#the-api-gateway-logging-role)). It reads the deleted stack's resource list to find what it owned. What that cleanup has to tell the user, such as why it kept the logging role, is in `warnings`, as in a waited `stack.delete()`'s result. `idp-cli delete` on a delete already in progress uses this, and prints those warnings.

```python
result = client.stack.monitor(operation="UPDATE")
if result.success:
    print(f"Operation complete: {result.status}")
else:
    print(f"Operation failed: {result.error}")
```

### stack.cancel_update()

Cancel an in-progress stack update. Only valid when the stack is in `UPDATE_IN_PROGRESS` status.

**Parameters:**
- `stack_name` (str, optional): Stack name override

**Returns:** `CancelUpdateResult` with `success`, `message`, and `error`

```python
result = client.stack.cancel_update()
if result.success:
    print("Update cancelled successfully")
```

### stack.wait_for_stable_state()

Wait for a CloudFormation stack to reach a stable (non-transitional) state. Useful before triggering an operation on a stack that may be in a transitional state.

**Parameters:**
- `stack_name` (str, optional): Stack name override
- `timeout_seconds` (int, optional): Maximum seconds to wait (default: 1200)
- `poll_interval_seconds` (int, optional): Seconds between polls (default: 10)

**Returns:** `StackStableStateResult` with `success`, `status`, and `message`

```python
result = client.stack.wait_for_stable_state()
if result.success:
    print(f"Stack is stable: {result.status}")
```

### stack.get_failure_analysis()

Analyze a CloudFormation deployment failure. Recursively collects failed events from the main stack and all nested stacks, identifies root causes vs. cascade failures.

**Parameters:**
- `stack_name` (str, optional): Stack name override

**Returns:** `FailureAnalysis` with `stack_name`, `root_causes` (list of `FailureCause`), and `all_failures` (list of `FailureCause`)

```python
analysis = client.stack.get_failure_analysis()
print(f"Root causes ({len(analysis.root_causes)}):")
for cause in analysis.root_causes:
    print(f"  {cause.resource}: {cause.reason}")
```

### stack.cleanup_orphaned()

Remove residual AWS resources left behind from deleted IDP stacks. Identifies orphaned CloudFront distributions, CloudWatch log groups, AppSync APIs (leftovers from stacks created before AppSync was removed — current stacks create none), IAM policies, S3 buckets, DynamoDB tables, the Lambda network interfaces a stack with `DeployInVPC=true` left in its VPC (`lambda_network_interfaces`), and more. A resource type's result may carry a `warnings` list, for what could not be resolved, which does not set `has_errors`. A stack counts as an IDP stack only when its template Description begins with "AWS GenAI IDP Accelerator", never because of its name, and a live stack of any solution protects the resources named after it; see [`remove-deleted-stack-resources`](idp-cli.md#remove-deleted-stack-resources). When a Region's stack listing fails part-way, nothing whose ownership depends on that Region is removed: each such resource is reported in its type's `errors`, and the Region itself in the `errors` of a `stack_discovery` key, so `has_errors` is set even when no deleted stack was found. Global resources (CloudFront, IAM policies, S3 buckets) are removed only when every enabled Region was listed in full, or when `regions` limits the scan; then the enabled Regions it left out are named in `stack_discovery`'s `warnings` as not checked. The `AWSLogDeliveryWrite20150319` logs resource policy loses only the entries attributed to deleted IDP stacks.

**Parameters:**
- `dry_run` (bool, optional): Preview changes without making them (default: False)
- `auto_approve` (bool, optional): Auto-approve all deletions (default: False)
- `regions` (list[str], optional): AWS regions to check for stacks (default: every Region enabled for the account, from `ec2:DescribeRegions`; if that call fails, the `IDP_REGIONS` list in `lib/idp_sdk/idp_sdk/_core/cleanup_orphaned.py`, and no global resource is removed)
- `profile` (str, optional): AWS profile name (default: None)

**Returns:** `OrphanedResourceCleanupResult` with `results` (dict), `has_errors`, and `has_disabled`

```python
# Preview what would be cleaned up
result = client.stack.cleanup_orphaned(dry_run=True)
print(f"Has errors: {result.has_errors}")
```

### stack.get_bucket_info()

Get information about S3 buckets associated with a CloudFormation stack.

**Parameters:**
- `stack_name` (str, optional): Stack name override

**Returns:** `list[BucketInfo]` — one `BucketInfo` per S3 bucket, with `logical_id`, `bucket_name`, `object_count`, `total_size`, and `size_display`

```python
buckets = client.stack.get_bucket_info()
for bucket in buckets:
    print(f"{bucket.logical_id}: {bucket.bucket_name} ({bucket.size_display}, {bucket.object_count} objects)")
```

---

## Publish Operations

Operations for building and publishing IDP CloudFormation artifacts to S3. This namespace consolidates what was historically done by the standalone `publish.py` and `scripts/generate_govcloud_template.py` scripts.

A publish uses its Region for every AWS client it builds and passes it to the tools it runs (`sam`, `aws`) as `AWS_DEFAULT_REGION` in a copy of the environment, so it does not set `AWS_DEFAULT_REGION` in your process. The package mirror settings, `BUILDKIT_IMAGE` and the `PYTHON` interpreter the makefile builds use reach the tools the same way, in that copy, so a publish leaves your process environment as it found it and one process can run several publishes, or publish and do other work, without one publish's settings reaching anything else.

Accessed via `client.publish.*`.

### publish.build()

Build and publish IDP CloudFormation artifacts (every Lambda function's container image, SAM templates with the image digests stamped in, the UI) to S3. Optionally also generates a **headless** (no-UI) template variant.

This is the programmatic equivalent of `idp-cli publish` — see [Headless Deployment](./headless-deployment.md) and [IDP CLI — publish](./idp-cli.md#publish) for end-to-end examples.

**Parameters:**
- `source_dir` (str, required): Path to the IDP project root directory
- `bucket` (str, optional): S3 bucket basename for artifacts. If omitted, auto-generated as `idp-accelerator-artifacts-{account_id}`. The region is appended automatically. That default bucket is used only if your account owns it; if a bucket of that name belongs to another account, the result has `success=False` and an `error` naming the bucket, and nothing is uploaded. A bucket whose name is not this account's default artifacts bucket is used as given.
- `prefix` (str, optional): S3 key prefix for artifacts (default: `"idp-cli"`)
- `region` (str, optional): AWS region. Falls back to the client's region, then `AWS_DEFAULT_REGION`.
- `headless` (bool, optional): If `True`, also generate a **headless (no-UI) template variant**. For GovCloud regions (`us-gov-*`), GovCloud configuration defaults are applied automatically (ARN partition, GovCloud-compatible Bedrock models, `lending-package-sample-govcloud` preset). Default: `False`.
- `public` (bool, optional): If `True`, make S3 artifacts publicly readable. Default: `False`.
- `max_workers` (int, optional): Maximum concurrent build workers. Default: auto-detect.
- `clean_build` (bool, optional): If `True`, delete all checksum files to force a full rebuild. Default: `False`.
- `no_validate` (bool, optional): If `True`, skip CloudFormation template validation. Default: `False`.
- `verbose` (bool, optional): If `True`, enable verbose build output. Default: `False`.
- `lint` (bool, optional): If `True`, enable ruff linting and cfn-lint, each at the version the repository `Makefile` pins (run through `uv tool run` when the copy on `PATH` differs or is absent). A linter that cannot be run at its pinned version fails the build. Default: `True`.
- `terraform` (bool, optional): If `True`, also translate the published main template into a Terraform module and upload it (`publish.publish_terraform()`), and do the same for each variant `headless`/`govcloud` produce (`publish_terraform(..., variant="headless")`). Default: `False`.
- `ecr_repository` (str, optional): URI of an ECR repository you own, in `region`. Every image the publish builds is pushed there (the copy [`publish.push_images()`](#publishpush_images) makes) right after the build and before any template is uploaded, and only `images.json` and the image manifests are uploaded to the artifacts bucket instead of the whole image layout, so a stack from this publish must be deployed with `ecr_repository` set to the same repository (see `stack.deploy`). A value is refused with `IDPConfigurationError` before anything is built when the checkout's templates declare no function image in the digest form (`ImageUri: ${ImageRepositoryUri}@<IMAGE_DIGEST:<key>>`), because the publish would then build no image to push; an invalid URI, or one in another Region, is refused the same way. Default: `None`.
- `python_index_url`, `python_extra_index_url` (list), `npm_registry`, `node_mirror`, `maven_mirror_url` (str, optional): Package and download mirrors. Each defaults from its standard environment variable and is passed to every tool the publish runs, the container image build included, in that tool's environment. Default: `None` (the variable, else the tool's own default).
- `lambda_python_base_image`, `lambda_java_base_image`, `maven_image`, `lambda_adapter_image`, `buildkit_image` (str, optional): Replace one of the container images pinned in `images/base-images.lock.json`, as `<ref>@sha256:<digest>` (a base, Maven or adapter image without a digest is pinned by asking the registry; a BuildKit image without one is used as given). Default: `None` (the environment variable, else the pin).
- `registry_mirrors` (list of str, optional): `PREFIX=REPLACEMENT` rewrites applied to every container image reference, keeping its digest. Default: `None` (`IDP_REGISTRY_MIRRORS`, comma-separated). The table of flags and variables is in [Dependency Mirroring](./dependency-mirroring.md#publish-flags-for-mirrors-and-registries).
- `remote_arm64_builder` (str, optional): `"auto"`, `"always"` or `"never"`: where an image whose build steps run arm64 code is built. `auto` builds it locally on an arm64 host, locally under QEMU when its `image.json` declares it `qemuSafe`, and otherwise in an AWS CodeBuild arm64 build in the publishing account; `always` uses CodeBuild on any host; `never` fails the publish where CodeBuild would be needed. Another value raises `IDPValidationError`. Default: `None` (`IDP_REMOTE_ARM64_BUILDER`, else `auto`). See [Deployment](./deployment.md#images-whose-build-runs-arm64-code-the-remote-arm64-builder).
- `third_party_sources` (bool, optional): Whether to check the images against `third-party-sources.json` and publish the source of their third-party components under `<prefix>/<version>/sources/` (see [Deployment](./deployment.md#third-party-sources)). Default: `None`, which does; `False` is for a developer publish. The publish fails, naming the image, when an image holds a component the spec does not list or lacks its licence files

**Returns:** `PublishResult` with:
- `success` (bool)
- `template_path` (str, optional): Local path to the built standard template
- `template_url` (str, optional): S3 URL of the uploaded standard template
- `headless_template_path` (str, optional): Local path to the built headless template (only when `headless=True`)
- `headless_template_url` (str, optional): S3 URL of the uploaded headless template (only when `headless=True`)
- `bucket` (str, optional): S3 bucket used (region-suffixed)
- `prefix` (str, optional): S3 prefix used
- `version` (str, optional): Version string from the project's `VERSION` file
- `terraform_module_url`, `terraform_module_sha256`, `terraform_pointer_url`, `terraform_versions_index_url` (str, optional): The Terraform module zip's HTTPS URL, its SHA-256, the latest-pointer URL and the [versions index](./terraform.md#the-versions-index) URL (only when `terraform=True`)
- `terraform_variant_modules` (dict): Variant name (`headless`, `govcloud`) to `{"moduleUrl", "sha256", "pointerUrl", "versionsIndexUrl", "version"}`, for the variant modules published with `terraform=True`
- `image_push` (`ImagePushResult`, optional): What `ecr_repository` pushed (see [`publish.push_images()`](#publishpush_images))
- `third_party_sources` (`ThirdPartySourcesResult`, optional): What the publish uploaded under `<prefix>/<version>/sources/`: `manifest_key`, `packages`, `files_uploaded`, `bytes_total`, `bytes_uploaded` and `manifest_written`. `None` when the step was off or no image holds a listed component
- `image_layout` (`ImageLayoutResult`, optional): What the publish uploaded under `<prefix>/<version>/images/`: `manifest_key` and `manifest_sha256` (the published `images.json`, which the stack's `ImageBootstrap` names), `images`, `blobs_total`, `blobs_uploaded`, `bytes_total`, `bytes_uploaded`, `manifest_uploaded` (whether `images.json` changed), and `manifests_only` (true with `ecr_repository`). A second publish of the same checkout reports `blobs_uploaded` 0 and `manifest_uploaded` false. `None` when the publish built no image
- `extensions_left_out` (list of str): Bundled extensions not published, because an image of theirs was left out with `IDP_SKIP_DOCKERFILE_IMAGES=1`; they are not in the catalog and their templates were not uploaded
- `error` (str, optional): Error message if the build failed. A failed image push is reported here; the push runs before any template is uploaded, so no template of that publish was published

**Raises:**
- `IDPConfigurationError`: If the source directory is invalid, the region cannot be determined, or `ecr_repository` is invalid, in another Region, or has nothing to push
- `IDPStackError`: If the build pipeline fails

```python
from idp_sdk import IDPClient

client = IDPClient(region="us-east-1")

# Standard build — produces idp-main.yaml
result = client.publish.build(source_dir=".", region="us-east-1")
if result.success:
    print("Template:", result.template_url)

# Build both standard and headless variants
result = client.publish.build(
    source_dir=".",
    region="us-east-1",
    headless=True,
)
if result.success:
    print("Standard  :", result.template_url)
    print("Headless  :", result.headless_template_url)

# Build for GovCloud WITH the Web UI (govcloud=True removes CloudFront, keeps the UI)
result = client.publish.build(
    source_dir=".",
    region="us-gov-west-1",
    govcloud=True,
)
if result.success:
    print("GovCloud  :", result.govcloud_template_url)

# Or build a headless (no-UI) variant for GovCloud (GovCloud config
# defaults — ARN partitions, GovCloud preset — auto-applied for us-gov-*)
result = client.publish.build(
    source_dir=".",
    region="us-gov-west-1",
    headless=True,
)
```

### publish.transform_template_headless()

Transform an existing (already-built) CloudFormation template into a **headless** variant by removing the Web UI, the UI REST API (the `APIRESOLVERSTACK` nested stack holding the API Gateway REST API, its dispatcher, and the UI-only resolver Lambdas), Cognito, WAF, agent, HITL, knowledge-base, and Test Studio resources. Useful when you already have an `idp-main.yaml` and want to produce the headless variant without rebuilding.

**Parameters:**
- `source_template` (str, required): Path to the source CloudFormation YAML template
- `output_path` (str, optional): Path to write the headless template. If omitted, appends `-headless` to the source filename.
- `update_govcloud_config` (bool, optional): If `True`, additionally update the configuration maps for GovCloud (ARN partition rewrite, GovCloud-compatible Bedrock models, `lending-package-sample-govcloud` preset). Default: `False`.
- `verbose` (bool, optional): If `True`, enable verbose logging. Default: `False`.

**Returns:** `TemplateTransformResult` with:
- `success` (bool)
- `input_path` (str): Path to the source template
- `output_path` (str, optional): Path to the transformed headless template
- `error` (str, optional): Error message if transformation failed

```python
# Transform an already-built template for commercial headless deployment
result = client.publish.transform_template_headless(
    source_template="./.aws-sam/idp-main.yaml",
    output_path="./.aws-sam/idp-headless.yaml",
)

# Same, but apply GovCloud defaults (for GovCloud deployment)
result = client.publish.transform_template_headless(
    source_template="./.aws-sam/idp-main.yaml",
    output_path="./.aws-sam/idp-headless-govcloud.yaml",
    update_govcloud_config=True,
)

if result.success:
    print("Headless template written to:", result.output_path)
else:
    print("Error:", result.error)
```

### publish.transform_template_govcloud()

Transform an existing CloudFormation template into the **GovCloud** variant. Unlike the headless transform it keeps the full Web UI; it removes the `AWS::CloudFront::*` resources, which do not exist in GovCloud regions, and forces `WebUIHosting=APIGateway` so the UI is served through the REST API. The output is then linted offline with a region-aware `cfn-lint`, so a remaining resource type GovCloud does not support (`E3006`) fails the transform rather than the deploy; the lint is skipped if `cfn-lint` is not installed. See [GovCloud Deployment](./govcloud-deployment.md).

**Parameters:**
- `source_template` (str, required): Path to the source CloudFormation YAML template
- `output_path` (str, optional): Path to write the transformed template. If omitted, appends `-govcloud` to the source filename.
- `verbose` (bool, optional, keyword-only): If `True`, enable verbose logging. Default: `False`.
- `lint_region` (str, optional, keyword-only): GovCloud region to lint against (default: `us-gov-west-1`); `None` skips the lint.

**Returns:** `TemplateTransformResult` (same fields as `transform_template_headless()`)

```python
result = client.publish.transform_template_govcloud(
    source_template="./.aws-sam/idp-main.yaml",
    output_path="./.aws-sam/idp-govcloud.yaml",
)
```

### publish.upload_variant_template()

Upload a transformed `headless` or `govcloud` template to the per-account artifacts bucket, `idp-accelerator-artifacts-<account>-<region>`, under `idp-cli/idp-<variant>.yaml`, and return its HTTPS S3 URL for use as a CloudFormation `TemplateURL`. This is the upload `idp-cli deploy --headless` or `--govcloud` makes without `--from-code`. If the bucket does not exist it is created the way `publish` creates it: versioning enabled and the `EnforceSSLOnly` bucket policy applied. An existing bucket of that name is used only if your account owns it; otherwise the call raises `IDPStackError` and nothing is uploaded.

**Parameters:**
- `template_path` (str, required): Local path of the transformed template
- `variant` (str, required): `"headless"` or `"govcloud"`
- `region` (str, optional, keyword-only): AWS region. Defaults to the client region.

**Returns:** `str`, the template's HTTPS S3 URL.

```python
result = client.publish.transform_template_headless(
    source_template="./idp-main.yaml",
    output_path="./idp-headless.yaml",
)
if result.success:
    url = client.publish.upload_variant_template(result.output_path, "headless")
```

### publish.print_deployment_urls()

Print deployment URLs (S3 template URL + 1-click CloudFormation launch link) to stdout. If a headless template URL is provided, also prints the headless variant. Uses the correct console domain for the partition (`aws.amazon.com` vs `amazonaws-us-gov.com`).

**Parameters:**
- `template_url` (str, required): S3 URL of the main template
- `region` (str, required): AWS region
- `headless_template_url` (str, optional): S3 URL of the headless template
- `stack_name` (str, optional): Default stack name for the 1-click launch URL (default: `"IDP"`)

**Returns:** `None` (prints to stdout)

```python
client.publish.print_deployment_urls(
    template_url=result.template_url,
    region="us-east-1",
    headless_template_url=result.headless_template_url,
    stack_name="MyStack",
)
```

### publish.push_images()

Push every image of a local OCI image layout to an ECR repository. `build(ecr_repository=...)` makes the same copy from inside the publish; this method repeats it on its own, for instance after a failed push. The copier behind it, `idp_sdk/_core/oci_ecr.py`, imports only the standard library and boto3, so that a stack-side image copier can run the same code as inline Lambda code.

The copy is byte-preserving: blobs go through ECR's layer-upload API (`InitiateLayerUpload`, `UploadLayerPart`, `CompleteLayerUpload`), each manifest is stored verbatim with `PutImage`, and no container engine is involved, so every image keeps its digest. Each blob is hashed while it streams and the upload is abandoned before it completes if the bytes do not match the digest. Blobs the repository already has are skipped, and an image already present with its tag is not put again, so a second push of the same layout uploads nothing. Each image is tagged `sha256-<hex of its digest>`, a tag that never moves, which suits a repository with `IMMUTABLE` tags. Nothing is deleted from the repository.

**Parameters:**
- `ecr_repository` (str, required): `<account>.dkr.ecr.<region>.amazonaws.com/<name>`, in `region`. A URI with a tag or digest is refused.
- `layout_dir` (str, optional): The layout directory, holding `oci-layout`, `blobs/sha256/` and `images.json`. Default: the publisher's store, `<source_dir>/.aws-sam/images/oci`.
- `source_dir` (str, optional): The project root, used only to find the default layout. Default: `"."`.
- `region` (str, optional): AWS region. Falls back to the client's region.
- `workers` (int, optional): Concurrent blob uploads. Default: 16, the point past which a measured copy got no faster.

`images.json` is `{"schemaVersion": 1, "images": [...]}`, one record per image with a unique `key` and the manifest `digest` (`sha256:<64 hex>`). `mediaType` (which must agree with the manifest's own) and `stacks` (a list of strings) are checked when present, any other field is ignored, and the blob list is always read from the manifest itself.

**Returns:** `ImagePushResult` with `repository_uri`, `images` (image key to `<repository>@sha256:...`), `images_put`, `images_tagged` (present but missing their tag), `images_present`, `blobs_total`, `blobs_uploaded`, `bytes_uploaded`, `verified` (images `DescribeImages` found by digest after the push), `untagged` (digests still without their content tag, which an untagged-expiry lifecycle rule could remove; normally empty) and `seconds`.

**Raises:**
- `IDPConfigurationError`: The URI is invalid or in another Region, or the repository does not exist
- `IDPValidationError`: The layout is missing or malformed, or a digest does not match its bytes
- `IDPProcessingError`: An AWS call failed. The message names the call and the repository, and says when the cause is a KMS key (disabled, or a key policy that does not let ECR use it) or a missing permission

The caller needs `ecr:BatchCheckLayerAvailability`, `ecr:InitiateLayerUpload`, `ecr:UploadLayerPart`, `ecr:CompleteLayerUpload`, `ecr:PutImage`, `ecr:ListImages` and `ecr:DescribeImages` on the repository, and no KMS permission.

```python
result = client.publish.push_images(
    "123456789012.dkr.ecr.us-east-1.amazonaws.com/idp-images",
    layout_dir=".aws-sam/images/oci",
)
print(result.verified, result.images["api-handler"])
```

### publish.third_party_sources()

Check an image layout against `third-party-sources.json` and upload the sources its images hold: the step `publish.build()` runs, for a caller that builds its own layout. `idp-feature-cli publish` calls it for every extension with images. See [Third-party sources](./deployment.md#third-party-sources).

```python
result = client.publish.third_party_sources(
    s3_client, "my-bucket", "extensions/my-extension/1.0.0",
    project_dir="/path/to/idp-checkout",
    layout_dir=".aws-sam/images/oci",
    cache_dir=".aws-sam/sources",
    version="1.0.0",
)
print(result.manifest_key, result.files_uploaded)
```

**Parameters:**
- `s3`, `bucket`, `prefix_and_version`: Where to upload; the files go under `<prefix_and_version>/sources/`
- `project_dir` (str): The checkout whose `third-party-sources.json` and `images/base-images.lock.json` the images are checked against
- `layout_dir` (str): The OCI image layout to read
- `cache_dir` (str): Where layer scans and downloads are cached
- `version` (str): The version recorded in `SOURCES-MANIFEST.json`

**Returns:** `ThirdPartySourcesResult` (see `publish.build()`), or `None` when no image holds a listed component.

**Raises:** `IDPStackError` naming each image that fails the check, or a source that cannot be fetched or differs from a file already published; nothing is uploaded when the check fails.


### publish.backfill_compliance()

Add the third-party sources to a release published before the publish step existed, the operation `idp-cli backfill-compliance` runs. It reads the release anonymously (its main template, the image list it names and every blob, each checked by digest), checks the images against this checkout's `third-party-sources.json` with the base images of the release's `v<version>` tag, as a publish does but without the notice files the release predates, and, unless `dry_run`, uploads the sources the images hold under `<prefix>/<version>/sources/` and each open-source extension's `<artifactPrefix>/<latestVersion>/sources/`, writing only keys that do not exist yet, with the `public-read` ACL. See [Third-party sources](./deployment.md#third-party-sources).

```python
result = client.publish.backfill_compliance("0.7.0", "us-west-2")   # a plan
print(result.summary)
for target in result.targets:
    print(target.label, target.prefix, target.packages, target.new_keys)
```

**Parameters:**
- `version` (str), `region` (str): The published release and its Region
- `source_dir` (str, optional): A checkout holding the release tag, `third-party-sources.json` and `CHANGELOG.md` (default `.`)
- `bucket`, `prefix` (str, optional): The release bucket and key prefix; default from the release's template URL in `CHANGELOG.md`
- `dry_run` (bool, optional): Plan only (default `True`); `False` uploads with this process's credentials
- `cache_dir` (str, optional): Blob and download cache (default `<source_dir>/.aws-sam/backfill`)
- `seed_layouts` (list of str, optional): Local OCI layouts whose blobs are used when they hash to the release's digests

**Returns:** `BackfillResult`: `version`, `bucket`, `dry_run`, `summary`, `failures` (images holding a component the spec does not list, keys holding other bytes, notice files that already exist, and each problem a strict publish refuses a notice for, which makes an upload refuse), `notice` (what the third-party notice step wrote, or would write in a dry run), and `targets`, one `BackfillTarget` per release or extension: `label`, `prefix`, `packages` (`<name> <version>`), `new_keys`, `present_keys`, `conflicting_keys`, `bytes_total`, `uploaded`, `notice_keys` (the two notice files beside `sources/`) and `notice_conflicts` (those that already exist).

**Raises:** `IDPConfigurationError` when the bucket cannot be determined or the release tag is missing; `IDPStackError` when a blob does not match its digest, a source cannot be fetched, a key conflicts or an upload fails. Nothing is uploaded when the plan has a failure.

### Deploying a Headless Stack Programmatically

To build a headless template and deploy it in one flow, combine `publish.build(headless=True)` with `stack.deploy(template_path=...)`:

```python
from idp_sdk import IDPClient

client = IDPClient(region="us-east-1", stack_name="my-idp-headless")

# Build both variants
publish_result = client.publish.build(
    source_dir=".",
    region="us-east-1",
    headless=True,
)
if not publish_result.success:
    raise SystemExit(f"Build failed: {publish_result.error}")

# Deploy the headless variant (local path) or the headless URL
deploy_result = client.stack.deploy(
    template_path=publish_result.headless_template_path,   # or template_url=publish_result.headless_template_url
    wait=True,
)
print("Deployed:", deploy_result.stack_name, deploy_result.status)
```

For GovCloud, use the supported region, `region="us-gov-west-1"`, with either `govcloud=True` (full Web UI, CloudFront removed) or `headless=True` (no UI). See the [GovCloud Deployment Guide](./govcloud-deployment.md).

---

## Configuration Operations

Operations for managing IDP configurations.

The operations that read a stack (`download`, `upload`, `list`, `activate`,
`delete` and the others that take a stack name) look up the stack's
configuration table and bucket and the Region the stack was found in, and use
them for that call only. They do not set environment variables in your process,
so one process can run configuration operations for several stacks or Regions,
including from several threads at once, with each call using its own stack's
values. The variables `CONFIGURATION_TABLE_NAME`, `CONFIGURATION_BUCKET`,
`AWS_REGION` and `AWS_DEFAULT_REGION` that your process already has are left as
they were, and an operation does not read them in place of its own stack's
values. A model setting a configuration leaves out resolves to the inference
profile of the stack's Region (see
[EU Region Model Support](eu-region-model-support.md)), not to the Region your
shell names.

The values are bound per call with `idp_common.deployment_env`, a context
variable rather than an environment variable, which is also how to point
`idp_common` code you call directly at one stack for a block:
`with deployment_env.deployment_scope(configuration_table=..., configuration_bucket=..., region=...):`.
A thread you start inside that block does not inherit it, because Python starts a
thread with an empty context.

### config.create()

Generate an IDP configuration template.

**Parameters:**
- `features` (str, optional): Feature set to include — `"min"`, `"core"`, `"all"`, or one or more section names, comma-separated or as a list (default: `"min"`). A single section name is read the same way as a list, and blank segments are dropped. `"min"` switches summarization and evaluation off and leaves confidence scoring (`extraction.confidence`) on. No template carries a `classes` section: the system defaults have no document classes, and an empty list uploaded over a profile would replace its classes with none. `"all"` is every section except `hitl`, `chat`, `rule_validation` and `routing`. Uploaded, the template is merged over the stack's preset or the profile's current configuration, so every setting it writes is reset to its default there (`summarization` and `evaluation` switch back on where a preset turned them off; prompts left out keep their own values); those are left out so the reset does not also switch human review, the chat companion or rule validation on or off, or replace a profile's review routing rules with the built-in table. Name them to include them
- `pattern` (str, optional): Pattern to use — `"pattern-1"` or `"pattern-2"` (default: `"pattern-2"`). A `"pattern-1"` (Blueprint mode) template also writes `use_aws_blueprints: true`, so it uploads and deploys as Blueprint mode; a `"pattern-2"` template leaves the flag out, so uploaded over a Blueprint-mode profile it keeps that profile's mode
- `output` (str, optional): Output file path
- `include_prompts` (bool, optional): Include prompt templates (default: False). When False, the long `system_prompt`, `task_prompt` and `user_prompt` values are left out of the template, so they take whatever value the configuration is merged over
- `include_comments` (bool, optional): Include explanatory comments (default: True)

**Returns:** `ConfigCreateResult` with `yaml_content` and `output_path`

**Raises:** `IDPValidationError` when `features` names no section, an unknown feature set or section, or a feature set combined with section names, or only `classes` (empty in the system defaults, so there is nothing to write), and when `pattern` is not a known pattern. The message lists the valid sections. `config.parse_features(features)` returns how a value is read (a feature-set name, or a list of section names) without generating anything.

```python
result = client.config.create(
    features="min",           # min, core, all, or comma-separated
    pattern="pattern-2",
    output="config.yaml",
    include_prompts=False,
    include_comments=True
)

print(result.yaml_content)
```

### config.validate()

Validate a configuration file against system defaults.

**Parameters:**
- `config_file` (str, required): Path to the configuration file
- `pattern` (str, optional): Pattern to validate against, `"pattern-1"` (Blueprint mode) or `"pattern-2"` (Pipeline mode). Defaults to the one the file's own `use_aws_blueprints` selects, so a Blueprint-mode file is checked against the Blueprint-mode defaults
- `show_merged` (bool, optional): Include merged configuration in result (default: False)
- `strict` (bool, optional): Report deprecated/unknown fields as errors (default: False)
- `region` (str, optional): The Region of the stack the file is for. When given, a model ID the file names whose cross-Region inference-profile prefix that Region cannot call (an `eu.` profile for `us-east-1`) is an error. It is not taken from the client or the environment, because validation names no stack. `config.upload()` passes the Region it finds the stack in

**Returns:** `ConfigValidationResult` with `valid`, `validation_available`, `document_loaded`, `class_count`, `errors`, `warnings`, `deprecated_fields`, `unknown_fields`, and optional `merged_config`

`document_loaded` is False when the file could not be read or is not valid YAML; the
one error then starts `Failed to load file:` or `YAML syntax error:`, which have
different remedies. `class_count` is the number of document classes the file itself
defines, not counting the system defaults, and is None when the file did not load or
its top level is not a mapping. `idp-cli config-validate` reports from these fields
rather than reading the file itself.

`validation_available` is False when this installation could not run the checks at
all — `idp_common`, which does the checking, is not importable — and the missing
component is named in `errors`. The method returns that as a result rather than
raising, so a caller in a minimal environment still gets an answer; `valid` is False
in that case too, so code that gates only on `valid` keeps refusing. Branch on
`validation_available` when you need to tell a configuration that was checked and
found wrong from an installation that cannot check one.

```python
result = client.config.validate(
    config_file="./config.yaml",
    pattern="pattern-2"
)

if result.valid:
    print("Configuration is valid")
else:
    for error in result.errors:
        print(f"Error: {error}")

for warning in result.warnings:
    print(f"Warning: {warning}")
```

### config.migrate()

Convert a configuration file to the current configuration format, the way the loader
converts it on every read (for example, the pre-0.9 flat classification keys). Nothing
is validated; call `config.validate()` for that. `idp-cli config-validate
--emit-migrated <path>` is this method.

**Parameters:**
- `config_file` (str, required): Path to the configuration file
- `output` (str, optional): Path to write the migrated YAML to

**Returns:** `ConfigMigrateResult` with `yaml_content` (headed by a comment naming the
format version and the source file), `config_format_version` and `output_path`

**Raises:** `IDPValidationError` when the file is not valid YAML or cannot be read,
with the same two messages `config.validate()` reports, or when its top level is not a
mapping

```python
result = client.config.migrate(
    config_file="./old-config.yaml",
    output="./config-current.yaml",
)
print(result.config_format_version)
```

### config.upload()

Upload configuration to a deployed stack.

**Parameters:**
- `config_file` (str, required): Path to the YAML or JSON configuration file
- `config_profile` (alias: `config_version`) (str, required): Configuration profile to upload to (e.g., `"default"`, `"lending"`, `"production"`). If the profile doesn't exist, it will be created automatically, from the `default` profile with the file applied over it. Only a read of the profile that succeeds and finds nothing counts as "doesn't exist": if the read fails (throttling, a network error, a stored profile that does not load), the upload is refused with `success=False` and an `error` saying so, and nothing is written, because building the profile anew would replace an existing profile's settings with the default profile's. Retry the upload; if the stored profile itself does not load, upload under a different profile name, which creates it from the `default` profile with the file applied over it, not from the profile that would not load. That does not help when the unreadable profile is `default` itself, which has to be repaired, because every new profile is built from it.
- `stack_name` (str, optional): Stack name override
- `validate` (bool, optional): Validate configuration before uploading (default: `True`)
- `pattern` (str, optional): Pattern to validate against; defaults to the one the file's own `use_aws_blueprints` selects, as for `config.validate()`
- `description` (str, optional): Description for the configuration profile (overwritten by every save)
- `created_by` (str, optional): Recorded as the revision's author and shown as **By** in the revision history. The Web UI derives this from the caller's Cognito identity; an SDK caller has none, so it defaults to `system` — set it to something that identifies your automation if you want its saves attributable.
- `revision_notes` (str, optional): What this upload changed, recorded on the revision and shown as **Notes** in the revision history. Distinct from `description`, which belongs to the profile and is overwritten by every save.

**Returns:** `ConfigUploadResult` with `success`, `version` (the profile name), `version_created` (whether the profile was newly created), `revision`, `error`, and `warnings`

`revision` is the revision number this upload produced — pass it as
`config_revision=` to pin processing to exactly what was just uploaded. It is
`None` when the stack has no revision history. A save that changed nothing cuts
no new revision, so `revision` is then the one already current, which is still
the right value to pin.

`warnings` holds two kinds of non-fatal finding, each once, in this order:

- The findings validation produced for the file, the same list `config.validate()`
  returns in `ConfigValidationResult.warnings`. They are filled when validation
  refuses the upload as well as when the upload succeeds, and are absent with
  `validate=False`.
- What the saved configuration will not do although the upload succeeded: for
  example a routing rule that tests a policy rule result in a profile where policy
  rule validation is off or has no policies. Every upload that is saved is checked,
  not only one that changes the routing table, and with `validate=False` too. See
  [Warnings](review-routing.md#warnings).

The list is empty when there is nothing to say, and for a refusal that comes before
validation runs (a file that does not load, or one marked `managed: true`), because
nothing was checked. A warning never makes `success` false.

```python
# Upload to the default profile
result = client.config.upload(
    config_file="./my-config.yaml",
    config_profile="default",
    validate=True
)

if result.success:
    print("Configuration uploaded")
for warning in result.warnings:
    print(f"Warning: {warning}")

# Upload to a named profile, creating it if it does not exist
result = client.config.upload(
    config_file="./my-config.yaml",
    config_profile="lending",
    description="Lending package configuration",
    revision_notes="Updated extraction rules",
)

if result.success:
    if result.version_created:
        print(f"New profile created: {result.version} (r{result.revision})")
    else:
        print(f"Profile updated: {result.version} (r{result.revision})")

# Score exactly what was uploaded, rather than "whatever that profile holds now"
result = client.config.upload(
    config_file="./attempt.yaml",
    config_profile="tuning-run-42",
    revision_notes="raised topK to 20",
)
client.batch.process(
    directory="./docs/",
    config_profile="tuning-run-42",
    config_revision=result.revision,
)
```

### config.download()

Download configuration from a deployed stack.

**Parameters:**
- `stack_name` (str, optional): Stack name override
- `output` (str, optional): Output file path
- `format` (str, optional): Format type — `"full"` or `"minimal"` (default: `"full"`)
- `pattern` (str, optional): Pattern override (auto-detected if not provided)
- `config_profile` (alias: `config_version`) (str, optional): Configuration profile to download (default: active profile)
- `config_revision` (int, optional): Download an exact **revision** of that profile instead of its current configuration

**Returns:** `ConfigDownloadResult` with `config`, `yaml_content`, `output_path`, and `revision`

**Raises:** `IDPResourceNotFoundError` if the named profile does not exist, if the
requested revision is no longer retained, or if its body has expired under
`DataRetentionInDays`, unless it is the profile's current published revision and the
profile still provably holds that configuration, in which case it is rebuilt from the
profile ([Retention](configuration-profiles.md#retention)). None of these falls back to anything: handing back
a *different* configuration under the name you asked for would look like a success, and
for a missing profile the answer on offer was the **YAML null document** — `config` came
back `{}` and `yaml_content` was `"null\n...\n"`, so `output` was written with `null`
inside it and every downstream reader took that for an empty configuration. That applies
to the default resolution too: a stack where nothing has been activated falls back to
the profile name `default`, and if `Config#default` does not exist this raises rather
than substituting whichever profile happens to be there.

```python
result = client.config.download(
    output="downloaded-config.yaml",
    format="minimal"  # "full" or "minimal"
)

print(result.yaml_content)

# Retrieve exactly what an earlier run used
earlier = client.config.download(config_profile="lending", config_revision=7)
```

`format="minimal"` returns only what differs from the system defaults of the profile's
processing mode, and always includes `use_aws_blueprints` (and, in Blueprint mode,
`blueprint_service`) so the file uploads back to the same mode, and `notes`, which the
two modes' defaults hold differently. Every other value equal to the defaults takes the value of the configuration it is uploaded over; use
`format="full"` for an exact copy.

### config.list()

List all configuration profiles in a deployed stack.

**Parameters:**
- `stack_name` (str, optional): Stack name override

**Returns:** `ConfigListResult` with `versions` (list of `ConfigVersionInfo`, one per profile) and `count`

**ConfigVersionInfo fields:** `version_name`, `is_active`, `created_at`, `updated_at`, `description`, `latest_revision`, `published_revision`

`published_revision` is the revision each profile's configuration currently
reflects — the one to pin. It equals `latest_revision` except while a restore is in
flight. Both are `None` for a profile with no history.

```python
result = client.config.list()

print(f"Found {result.count} profiles:")
for profile in result.versions:
    status = " (ACTIVE)" if profile.is_active else ""
    at = f" @r{profile.published_revision}" if profile.published_revision else ""
    print(f"  - {profile.version_name}{status}{at}")
```

### config.revisions()

Revision history of one Configuration Profile, newest first.

Every save of a profile cuts an immutable revision. This returns the ones still
retained — the last 20, plus anything labeled, pinned by a test run, or currently
in use. See [configuration-profiles.md](configuration-profiles.md#revision-history).

A returned revision is not necessarily one `download(config_revision=...)` can still
fetch. A label or a test-run pin keeps a revision in this list, but every revision's
body expires `DataRetentionInDays` after it was cut, and after that only the
profile's current published revision can still be downloaded, and only while the
profile provably still holds that configuration
([Retention](configuration-profiles.md#retention)).

**Parameters:**
- `config_profile` (alias: `config_version`) (str, required): Profile whose history to list
- `stack_name` (str, optional): Stack name override

**Returns:** `ConfigRevisionListResult` with `profile`, `revisions` (list of `ConfigRevisionInfo`), and `count`

**ConfigRevisionInfo fields:** `revision`, `created_at`, `created_by`, `label`, `notes`, `size_bytes`, `published`, `pinned`, `class_fingerprint`

`published` marks the revision the profile currently reflects. `pinned` means a
test run scored against it, which exempts it from retention pruning. Two revisions
with the same `class_fingerprint` extract the same fields, so their accuracy
numbers are directly comparable.

> **Comparing fingerprints across the v0.6.7 boundary.** The hash was made stable
> against a DynamoDB round-trip in v0.6.7, so a revision cut before that upgrade can
> carry a different `class_fingerprint` than the same classes hash to now. Read a
> mismatch where one side predates the upgrade as *unknown*, not as *changed*; two
> revisions cut on v0.6.7 or later compare exactly.

```python
history = client.config.revisions(config_profile="lending")

for rev in history.revisions:
    marker = " <- current" if rev.published else ""
    print(f"  r{rev.revision} by {rev.created_by}: {rev.notes or ''}{marker}")

# An empty list means no history: an older deployment, or a profile untouched
# since the stack was upgraded.
```

**Iterating on one profile instead of many.** `upload()` returning `revision`,
`revisions()`, and `config_revision=` on `download()` / `batch.process()` together
let an automated tuning loop keep **one** profile and track its attempts as
revisions. Naming a new profile per attempt also works, but every one of them then
appears in the profile pickers and access-control scope lists of the whole
deployment.

### config.activate()

Activate a configuration profile. If the configuration uses Blueprint mode (`use_aws_blueprints: true`), a blueprint sync to the profile's blueprint service is performed before activation.

**Parameters:**
- `config_profile` (alias: `config_version`) (str, required): Configuration profile to activate
- `stack_name` (str, optional): Stack name override

**Returns:** `ConfigActivateResult` with `success`, `activated_version`, `bda_synced`, `bda_classes_synced`, `bda_classes_failed`, `bda_orphaned_blueprint_arns`, and `error`

`bda_orphaned_blueprint_arns` is the same report `sync_bda()` returns as
`orphaned_blueprint_arns` — see [`config.sync_bda()`](#configsync_bda) below for what
leaves a blueprint orphaned. Read it on failure as well as on success: the deletes run
whatever happened to the classes, so an aborted activation is the outcome most likely to
have left one, and `bda_synced` is `False` on every failing path.

```python
result = client.config.activate("lending")

if result.success:
    print(f"Activated profile: {result.activated_version}")
    if result.bda_synced:
        print(f"BDA synced: {result.bda_classes_synced} classes")
else:
    print(f"Failed to activate: {result.error}")

# Independent of success: blueprints left behind in the account.
for arn in result.bda_orphaned_blueprint_arns:
    print(f"  ⚠ orphaned, run the cleanup to remove: {arn}")
```

### config.bootstrap()

Author a document class from a plain-language description and save it to a
configuration profile: the stack-connected path of `idp-cli bootstrap`. It never
activates the profile.

**Parameters:**
- `prompt` (str, required): Description of the document type
- `stack_name` (str, optional): Stack name override
- `class_name`, `field_hints`, `source_profile`, `target_profile`, `doc_count`,
  `quality_threshold`, `augment`, `model_id`: as the `bootstrap` command's options
- `generate_test_set` (bool): `False` skips the synthetic test set (default `True`)
- `status_callback` (callable, optional): Receives `(percent, message)`
- `model_lambda_hook_arn` (str, optional): As the command's `--model-lambda-hook-arn`:
  every model call goes to this `GENAIIDP-` Lambda function, `model_id` is implied as
  `LambdaHook` (another value raises `ValueError`), and the synthetic test set is
  skipped

**Returns:** `ConfigBootstrapResult` with `success`, `config_profile`, `class_schema`,
`resolution_tier`, `catalog_match`, `test_set_id`, `docs_generated` and `error` (a
non-fatal note when `success` is true).

```python
result = client.config.bootstrap(
    "Invoices with vendor, number, date and total", target_profile="invoices-v1"
)
```

### config.delete()

Delete a configuration profile, together with its revision history and the Blueprint
mode project it owns. The project handling is the Web UI's delete's: a Bedrock Data Automation or Textract
Insights project the profile links is deleted when this deployment created it for that
profile and no other profile links it, and then the blueprints this stack created for it
that no other project uses. Like the Web UI, it refuses a profile that a configuration
prefix mapping or attribute mapping names, or whose mappings cannot be read, with the Web
UI's message in `error` and nothing deleted. Unlike the Web UI, it does not refuse a
stack-managed profile.

`config.delete()`, `config.activate()` and `config.sync_bda()` hand the stack name to the
blueprint service, which uses it to name projects and to recognise the blueprints this
stack created, rather than setting `STACK_NAME` in the process environment, so a process
that has its own `STACK_NAME` (a Lambda function in another stack) keeps it. The
stack's configuration table, bucket and Region are not set in the process
environment either (see [Configuration Operations](#configuration-operations)).

**Parameters:**
- `config_profile` (alias: `config_version`) (str, required): Configuration profile to delete
- `stack_name` (str, optional): Stack name override

**Returns:** `ConfigDeleteResult` with `success`, `deleted_version` and `error`, and for
the linked project `message` (what happened to it, as the Web UI words it, or `None` when
the profile links none), `project_arn`, `project_deleted`, `blueprints_deleted` and
`blueprints_kept` (blueprint ARNs)

```python
result = client.config.delete("old-profile")

if result.success:
    print(f"Deleted profile: {result.deleted_version}")
else:
    print(f"Failed to delete: {result.error}")
```

**Note:** Cannot delete the `"default"` profile or the currently active profile.

### config.sync_bda()

Synchronize IDP document class schemas with BDA (Bedrock Data Automation) blueprints.

**Parameters:**
- `direction` (str, optional): Sync direction — `"bidirectional"` (default), `"bda_to_idp"`, or `"idp_to_bda"`
- `mode` (str, optional): Sync mode — `"replace"` (default, full alignment) or `"merge"` (additive)
- `config_profile` (alias: `config_version`) (str, optional): Configuration profile to sync (default: active profile)
- `stack_name` (str, optional): Stack name override

**Returns:** `ConfigSyncBdaResult` with `success`, `direction`, `mode`, `classes_synced`, `classes_failed`, `processed_classes`, `orphaned_blueprint_arns`, `refused`, and `error`

`refused` is `True` when the call was refused before it read or wrote anything: the
named configuration profile does not exist, or none was named and none is active. Nothing
changed then. A failure after the sync started has `refused` `False`, because by then it
may already have deleted blueprints.

`processed_classes` names every document class the sync processed — the ones that
succeeded and the ones that failed alike, so its length is `classes_synced +
classes_failed` — in the order the sync reported them. It is the only part of the result
that says *which* classes reached BDA rather than how many, and it is what
`idp-cli config-sync-blueprints` prints under "Classes synced".

⚠️ **A successful entry names a class; a failed one may name something else.** Three
values can appear that are not a class id you configured, each of them rare and
per-entry:

- `Document`, for a blueprint whose schema carries no class id at all. This one can
  appear on a **successful** entry, so a clean sync listing `Document` really has synced
  a class under that id.
- A BDA **blueprint name**, such as `idp-Invoice-a1b2c3d4`, on an entry that failed while
  syncing BDA → IDP — at that point the blueprint is the only handle the sync has on the
  work. `idp-cli config-sync-blueprints` never shows one, because it prints the names only for a
  sync that succeeded, but an SDK caller reading a partial result will see them.
- `unknown`, where neither a class id nor a blueprint name was available.

A result in which *every* entry is a placeholder is none of those. It means something is
reading the sync's per-class entries under a key it does not write, which is what
[#1208](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1208)
was.

`orphaned_blueprint_arns` names blueprints a `replace`-mode sync removed from the BDA
project but could not then delete. The order is forced — BDA refuses to delete a
blueprint a project still associates, so the project's list is rewritten first and the
deletes follow — so a failed delete leaves a blueprint that is already out of the
project: invisible to everything that reads the project, still counted against the
account's blueprint limit, and still matchable by name prefix. It is reported alongside
`success` rather than instead of it, and it is **not** counted into `classes_failed`,
because the classes may all have synced and the outstanding work is a cleanup rather
than a re-sync. It is populated on the failure and exception paths too, since the
deletes run before the last steps of a sync. `config.activate()` reports the same thing
as `bda_orphaned_blueprint_arns`.

⚠️ The remedy is **`config.sync_bda(direction="cleanup_orphaned")`** — the same call as a
sync, with a direction that is not one. It deletes the blueprints this stack owns that
the named profile's classes do not account for: those the profile's project associates,
when the stack's configuration table records that project, and those a replace-mode sync
recorded there after removing them from the project and failing to delete them, which is
what makes it the only thing that can reach a blueprint no project-scoped read can see.
A blueprint is deleted only when it is also named `<stack>-`, is not AWS-managed and no
other project in the account associates it in either stage; a matching name alone is not
ownership, because `<stack>-` also starts every blueprint of a stack whose name extends
this one. When any of that cannot be read, nothing is deleted and `success` is False, and
so it is when the profile's project is not one the stack created: its blueprints are not
examined.
Because the survivors are otherwise decided by the profile you name, naming the wrong
profile can still delete blueprints you wanted. It reports
`cleanup_deleted_count` and `cleanup_failed_count` rather than the class counts: it
processes no classes. It returns `success=False` without deleting anything unless the
profile **exists** — a name that is not a profile is refused, and so is having none at
all (you passed none and none is active) — because either yields an empty set of classes
to keep, which is indistinguishable from "keep nothing" and would delete every blueprint
the stack owns. A profile that exists with no classes *is* honoured, and does delete them
all. The three sync directions refuse the same inputs, with `success=False` and nothing
created or written: before 0.7.1 they created a blueprint project for the name, and
`bda_to_idp` in `replace` mode wrote a profile record under it. The `syncBdaIdp` API
operation refuses them too, in every direction and for an Admin as well, with the same
message for a named profile, and with `direction: "cleanup_orphaned"` it is the same cleanup through the
resolver, and
`idp-cli config-sync-blueprints --direction cleanup-orphaned` is the same operation on the
command line.

Do **not** reach for [`stack.cleanup_orphaned()`](#stackcleanup_orphaned): despite the
name it is a different operation entirely — it removes CloudFront distributions, log
groups, IAM policies and S3 buckets left behind by deleted stacks, and never touches a
blueprint.

```python
result = client.config.sync_bda(
    direction="cleanup_orphaned", config_profile="v2"
)
print(result.cleanup_deleted_count, result.cleanup_failed_count)
# Anything still in result.orphaned_blueprint_arns is still orphaned.
```

```python
# Bidirectional sync (default)
result = client.config.sync_bda()

# Import BDA blueprints to IDP (merge mode)
result = client.config.sync_bda(
    direction="bda_to_idp",
    mode="merge"
)

# Push IDP classes to BDA
result = client.config.sync_bda(
    direction="idp_to_bda",
    config_profile="v2"
)

if result.success:
    print(f"Synced {result.classes_synced} classes")
    for cls in result.processed_classes:
        print(f"  • {cls}")
else:
    print(f"Sync failed: {result.error}")

# Independent of success/failure: blueprints left behind in the account.
for arn in result.orphaned_blueprint_arns:
    print(f"  ⚠ orphaned, run the cleanup to remove: {arn}")
```

---

### config.routing_to_dmn() and config.routing_from_dmn()

Convert a configuration's [review routing](review-routing.md) table to DMN XML and
back. Both are local: they read no stack and call no AWS service.

- `routing_to_dmn(config, dmn_version="1.5")` returns the DMN XML as text. `config` is
  a configuration dict, the path of a YAML or JSON configuration file, or a `routing`
  section itself. `dmn_version` is `"1.5"` or `"1.3"`.
- `routing_from_dmn(xml)` returns `{"routing": {...}}`, ready to merge into a
  configuration or to write to a file and upload with `config.upload()`. The queues the
  rules name are checked when the configuration is uploaded, not here.

```python
xml = client.config.routing_to_dmn("config.yaml")
section = client.config.routing_from_dmn(xml)
```

## Discovery Operations

Discover document class schemas from sample documents using Amazon Bedrock.

**Two modes:**
- **Stack-connected** (with `stack_name`): Uses the stack's discovery config from DynamoDB, saves discovered schema to config
- **Local** (without `stack_name`): Uses system default Bedrock settings, returns schema without saving

### discovery.run()

Analyze a document to generate a JSON Schema definition for a document class.

**Parameters:**
- `document_path` (str, required): Local path to document file (PDF, PNG, JPG, TIFF)
- `ground_truth_path` (str, optional): Path to JSON ground truth file
- `config_profile` (alias: `config_version`) (str, optional): Configuration profile to save to (stack mode only)
- `stack_name` (str, optional): Stack name override
- `page_range` (str, optional): Page range to extract from a PDF (e.g., "1-3")
- `class_name_hint` (str, optional): Hint for the document class name (LLM uses this as `$id`)
- `auto_detect` (bool, optional): If True, auto-detect section boundaries and discover each section. Returns `DiscoveryBatchResult`.
- `model_id` (str, optional): Override the Bedrock model ID used for discovery (e.g., `us.anthropic.claude-opus-4-6-v1`). When `None` (default), the discovery model from the stack config (stack mode) or system defaults (local mode) is used. Applies to with-ground-truth, without-ground-truth, and `auto_detect` modes.

**Returns:** `DiscoveryResult` with `status`, `document_class`, `json_schema`, `config_version`, `document_path`, `page_range`, and `error`. When `auto_detect=True`, returns `DiscoveryBatchResult`.

**Permissions when saving to a profile.** Saving the discovered class
(`config_profile` in stack mode) holds the profile's discovery save lease while it
writes, so concurrent discovery jobs into one profile save one at a time. The lease
is an item in the stack's configuration table, so besides reading and writing the
profile the caller's credentials need `dynamodb:PutItem` and `dynamodb:DeleteItem`
on that table. Without `DeleteItem` the save still succeeds, but the lease is left
to expire on its own after five minutes, and other discovery saves into that
profile wait for it in the meantime and may fail after a minute. A save with no
profile named is refused. Policy discovery takes the same lease.

```python
# Local mode — no stack needed
client = IDPClient()
result = client.discovery.run("./invoice.pdf")
print(json.dumps(result.json_schema, indent=2))

# Stack mode — uses stack config, saves schema
client = IDPClient(stack_name="my-stack")
result = client.discovery.run("./w2-form.pdf")

# With ground truth for better accuracy
result = client.discovery.run(
    "./invoice.pdf",
    ground_truth_path="./invoice-expected.json"
)

# With class name hint
result = client.discovery.run(
    "./form.pdf",
    class_name_hint="W2 Tax Form"
)

# Discover specific page range from a PDF
result = client.discovery.run(
    "./lending_package.pdf",
    page_range="3-5",
    class_name_hint="W2 Form"
)

# Auto-detect sections and discover each
batch_result = client.discovery.run(
    "./lending_package.pdf",
    auto_detect=True,
    config_profile="v2"
)
for r in batch_result.results:
    print(f"{r.document_class} (pages {r.page_range}): {r.status}")

# Save to a specific configuration profile
result = client.discovery.run(
    "./form.pdf",
    config_profile="v2"
)

# Override the Bedrock model (e.g. use Claude Opus instead of the default)
result = client.discovery.run(
    "./invoice.pdf",
    ground_truth_path="./invoice.json",
    model_id="us.anthropic.claude-opus-4-6-v1",
)
```

### discovery.auto_detect_sections()

Detect document section boundaries in a multi-page PDF using LLM analysis.

**Parameters:**
- `document_path` (str, required): Local path to a PDF document
- `stack_name` (str, optional): Stack name override
- `model_id` (str, optional): Override the Bedrock model ID used for section detection. When `None` (default), the configured `auto_split.model_id` is used.

**Returns:** `AutoDetectResult` with `status`, `sections` (list of `AutoDetectSection`), `document_path`, and `error`

**AutoDetectSection fields:** `start` (int), `end` (int), `type` (str, optional)

```python
# Detect section boundaries
result = client.discovery.auto_detect_sections("./lending_package.pdf")

if result.status == "SUCCESS":
    for section in result.sections:
        print(f"Pages {section.start}-{section.end}: {section.type}")
    # Output:
    # Pages 1-2: Cover Letter
    # Pages 3-5: W2 Form
    # Pages 6-8: Bank Statement
```

### discovery.run_multi_section()

Discover multiple document classes from page ranges in a single PDF.

**Parameters:**
- `document_path` (str, required): Local path to a multi-page PDF
- `page_ranges` (list, required): List of dicts with `start` (int), `end` (int), and optional `label` (str)
- `config_profile` (alias: `config_version`) (str, optional): Configuration profile to save to
- `stack_name` (str, optional): Stack name override
- `model_id` (str, optional): Override the Bedrock model ID used for discovery. Applied to every per-range discovery call.

**Returns:** `DiscoveryBatchResult` with one result per page range

```python
# Discover specific page ranges
result = client.discovery.run_multi_section(
    "./lending_package.pdf",
    page_ranges=[
        {"start": 1, "end": 2, "label": "Cover Letter"},
        {"start": 3, "end": 5, "label": "W2 Form"},
        {"start": 6, "end": 8, "label": "Bank Statement"},
    ],
    config_profile="v2"
)

print(f"Discovered {result.succeeded}/{result.total} sections")
for r in result.results:
    print(f"  Pages {r.page_range}: {r.document_class} ({r.status})")
```

### discovery.run_multi_doc()

Discover document classes from a collection of documents using embedding-based clustering and agentic analysis. Unlike `run()` (which analyzes one document at a time), this method analyzes a directory of mixed documents to automatically identify document types, cluster similar documents, and generate JSON Schemas for each discovered class.

**Requires:** `pip install -e "lib/idp_common_pkg[multi_document_discovery]"`

**Note:** Requires at least **2 documents per expected class**. Clusters with fewer than 2 documents are filtered as noise. For discovering schemas from individual documents, use `discovery.run()` instead.

**Parameters:**
- `document_dir` (str, optional): Directory path containing documents to analyze (recursive scan)
- `document_paths` (list[str], optional): List of individual document file paths
- `embedding_model_id` (str, optional): Bedrock embedding model ID (default: `us.cohere.embed-v4:0`; `eu.cohere.embed-v4:0` in EU Regions, `global.cohere.embed-v4:0` in Canada)
- `analysis_model_id` (str, optional): Bedrock LLM for cluster analysis (default: `us.anthropic.claude-sonnet-4-6`; `eu.anthropic.claude-sonnet-4-6` in EU Regions)
- `output_dir` (str, optional): Directory to write individual JSON schema files per discovered class
- `save_to_config` (bool, optional): Save discovered schemas to the stack's configuration (default: False)
- `config_profile` (alias: `config_version`) (str, optional): Configuration profile to save schemas to (required with `save_to_config`)
- `progress_callback` (callable, optional): Callback function for pipeline progress updates
- `region` (str, optional): AWS region. Overrides the client's for this call, for both the Bedrock calls and the stack the schemas are saved into

**Returns:** `MultiDocDiscoveryResult` with `status` (SUCCESS/PARTIAL/FAILED), `discovered_classes` (list of `DiscoveredClassResult`), `reflection_report`, `total_documents`, `total_clusters`, `noise_documents`, `noise_document_keys`, `failed_embeddings`, `failed_embedding_keys`, `config_version`, and `error`

`noise_documents` counts the documents clustering left in no class: they were embedded, but their cluster was smaller than the minimum of two and was dropped as noise. `noise_document_keys` lists their paths. Documents whose embedding failed were never clustered and are counted in `failed_embeddings` and listed in `failed_embedding_keys` instead. `noise_documents` keeps its name and type, so code that reads it keeps working and now gets the noise count. Up to this release it carried the embedding-failure count, so code that used it to detect embedding failures should read `failed_embeddings`.

**DiscoveredClassResult fields:** `cluster_id`, `classification`, `json_schema`, `document_count`, `sample_doc_ids`, `error`

```python
# Basic usage — discover from a directory
client = IDPClient()
result = client.discovery.run_multi_doc(document_dir="./samples/")

print(f"Status: {result.status}")
print(f"Documents: {result.total_documents} → Clusters: {result.total_clusters}")

for dc in result.discovered_classes:
    if not dc.error:
        print(f"  Cluster {dc.cluster_id}: {dc.classification} ({dc.document_count} docs)")

# Save schemas to output directory
result = client.discovery.run_multi_doc(
    document_dir="./samples/",
    output_dir="./schemas/"
)

# Save to stack configuration
client = IDPClient(stack_name="my-stack")
result = client.discovery.run_multi_doc(
    document_dir="./samples/",
    save_to_config=True,
    config_profile="v2"
)

# With explicit document paths
result = client.discovery.run_multi_doc(
    document_paths=["./doc1.pdf", "./doc2.png", "./doc3.jpg"]
)

# With progress callback
def on_progress(step, data=None):
    print(f"  [{step}] {data}")

result = client.discovery.run_multi_doc(
    document_dir="./samples/",
    progress_callback=on_progress
)

# Print reflection report
if result.reflection_report:
    print(result.reflection_report)
```

**Note:** If the required dependencies are not installed, this method returns a `MultiDocDiscoveryResult` with `status="FAILED"` and an error message instructing the user to install `idp-common[multi_document_discovery]`, rather than raising an exception.

### discovery.run_batch()

Run discovery on multiple documents sequentially. Ground truth paths are auto-matched to documents by position.

**Parameters:**
- `document_paths` (list, required): List of local file paths
- `ground_truth_paths` (list, optional): Parallel list of ground truth paths (use `None` for docs without ground truth)
- `config_profile` (alias: `config_version`) (str, optional): Configuration profile to save to
- `stack_name` (str, optional): Stack name override
- `model_id` (str, optional): Override the Bedrock model ID used for discovery. Applied to every document in the batch.

**Returns:** `DiscoveryBatchResult` with `total`, `succeeded`, `failed`, and `results` (list of `DiscoveryResult`)

```python
# Batch without ground truth
result = client.discovery.run_batch([
    "./invoice.pdf",
    "./w2-form.pdf",
    "./paystub.png",
])
print(f"Succeeded: {result.succeeded}/{result.total}")

# Batch with selective ground truth (matched by position)
result = client.discovery.run_batch(
    ["./invoice.pdf", "./w2.pdf"],
    ground_truth_paths=[None, "./w2.json"],
)
```

---

## MCP Operations

MCP service credentials — the operations behind `idp-cli mcp credentials` and the MCP
Configuration page. See [MCP Server](mcp-server.md#service-credentials).

| Method | Returns | Purpose |
|---|---|---|
| `mcp.list_credentials()` | `list[McpCredential]` | Every credential; never a secret |
| `mcp.create_credential(name, role, *, allowed_config_versions=None, write_tools=False, expires_in_days=None)` | `McpCredentialIssued` | Create one. The result is the only time `client_secret` is returned; it is also stored in Secrets Manager at `secret_arn`. Raises `IDPValidationError` on the same refusals as the page |
| `mcp.update_credential(client_id, *, role=None, allowed_config_versions=None, clear_scope=False, write_tools=None, enabled=None)` | `McpCredential` | Change role, profiles, write tools or enabled |
| `mcp.rotate_credential(client_id, *, overlap_days=7)` | `McpCredentialIssued` | A replacement with the same access; the old one keeps working for `overlap_days` (0 to 7) |
| `mcp.revoke_credential(client_id)` | `McpCredential` | Refused from its next request; app client and secret deleted |
| `mcp.set_credential_tenant(client_id, tenant_id)` | `McpCredential` | Grant one tenant, or none; only under `TenantGrantSource=Api` |

The settings these use (gateway, token URL, stack key, isolation mode) are read from
the stack's credential manager function, so a credential made here is configured
exactly as one made on the page.

## Review Queue Operations

Administration of the production [review queues](review-queues.md) and reading
their [questionnaire](review-queues.md#questionnaires) results: the operations
behind `idp-cli review-queues`. The SDK invokes the stack's review queues resolver
function with the caller's AWS credentials, so they need `lambda:InvokeFunction` on
that function, and, to find it, `ssm:GetParameters` on `/idp/<stack>/*` on a host
that publishes `ContractRevision` `3` or later, or `cloudformation:DescribeStackResources`
and `cloudformation:DescribeStacks` otherwise. Working a queue (claiming, answering a
questionnaire, completing and rejecting reviews) is done in the web UI or through
the REST API; the SDK has no operation for it, and the resolver refuses those
operations from a direct invoke.

| Method | Returns | Purpose |
|---|---|---|
| `review_queues.list(limit=25, next_token=None)` | `ReviewQueuePage` | One page of queue definitions: `queues`, `count`, and `next_token` (`None` on the last page). |
| `review_queues.create(definition)` | `ReviewQueueDefinition` | Create a queue. `definition` is a `ReviewQueueDefinition` or a dict; only `id` is required. |
| `review_queues.update(definition, expected_version=None)` | `ReviewQueueDefinition` | Replace a queue's definition. A reason list left out keeps its stored value, as do `enabled`, `questionnaire`, `extracted_data` and `document_pages`; other fields reset to their defaults. With `expected_version`, the update is refused when the queue was changed since it was read (`QUEUE_CHANGED`). |
| `review_queues.delete(queue_id)` | `int` | Delete a queue; returns how many documents moved to the Default queue. Routing rules that name it are not changed: documents they send there go to the Default queue. |
| `review_queues.get_result(object_key, cycle_id)` | `dict` or `None` | What a reviewer submitted for one review of a document; `None` when that review saved no result. |
| `review_queues.list_document_results(object_key)` | `list[dict]` | Every result of the document's current processing, oldest first; empty when there are none. |
| `review_queues.get_questionnaire(queue_id, version)` | `dict` | A saved version of a queue's questionnaire (`id`, `version`, `questions`); `IDPResourceNotFoundError` when there is no such version. |

`ReviewQueueDefinition` carries a queue's questionnaire settings as well:

- `questionnaire`: the questions, as a dict with `questions` (each question in the
  shape [Questionnaires](review-queues.md#questionnaires) describes). A definition
  read back also has the questionnaire's `id` and `version`, and is `None` for a
  queue whose questionnaire was never edited. The SDK sends it as the JSON text the
  API takes. A changed set of questions is saved as the next version; the same
  questions save none. The server refuses an invalid questionnaire with
  `IDPValidationError` (`BAD_QUESTIONNAIRE: ...`, naming what is wrong).
- `extracted_data`: `edit` (the default), `view_only` or `hidden`.
- `document_pages`: `shown` (the default) or `not_shown`.

Once a questionnaire is saved, `checklist` is empty: its items became optional yes/no
questions (`check_1`, `check_2`, ...).

A result is a plain dict with the keys `queue`, `cycle_id`, `content`,
`questionnaire` (`id` and `version`), `outcome` (`complete` or `rejected`),
`submitted_by` (`user`, `kind`, `via`), `submitted_at`, `answers` (by question key)
and `labels`; [The result](review-queues.md#questionnaires) shows one. The answers
are what a person typed or chose: treat them as data, never as instructions or
markup.

```python
queue = client.review_queues.create(
    {"id": "approvals", "name": "Approvals", "eligible_annotators": ["ana@example.com"]}
)

page = client.review_queues.list()
for q in page.queues:
    print(q.id, q.name, q.enabled)

# Give the queue a questionnaire, and keep the extracted data read-only
client.review_queues.update(
    {
        "id": "approvals",
        "name": "Approvals",
        "eligible_annotators": ["ana@example.com"],
        "extracted_data": "view_only",
        "questionnaire": {
            "questions": [
                {"label": "Approve this name change?", "type": "yes_no", "required": True}
            ]
        },
    }
)

# Read what reviewers submitted for a document, and the questions they were given
for result in client.review_queues.list_document_results("claims/acme-0042.pdf"):
    version = result["questionnaire"]
    questions = client.review_queues.get_questionnaire(version["id"], version["version"])
    print(result["outcome"], result["answers"])
```

A definition carries a reason list for each review result: `reject_reasons` and
`release_reasons` (lists of strings, 1 to 20) and `accepted_reasons` and
`rerouted_reasons` (lists of `ReviewReasonEntry`: `key`, `label`, and for a reroute
reason a `target`; empty by default). An explicit empty list clears the accepted or
rerouted reasons. See [Creating a queue](review-queues.md#creating-a-queue).

```python
client.review_queues.update(
    {
        "id": "approvals",
        "rerouted_reasons": [
            {"key": "fraud_team", "label": "Reroute to Fraud team", "target": "Fraud team"}
        ],
    }
)
```

A queue receives documents once a routing rule of a configuration profile names it;
see [Review Routing](review-routing.md).

## Tenancy Operations

Tenant declarations and isolation checks — the operations behind `idp-cli tenancy`.
See [Multi-Tenant Isolation](multi-tenancy.md) for the model.

| Method | Returns | Purpose |
|---|---|---|
| `tenancy.isolation_mode()` | `str` | The stack's `TenantIsolationMode` (`Off`, `Strict`, or `Unknown` when the stack predates the parameter) |
| `tenancy.grant_source()` | `str` | The stack's `TenantGrantSource` (`Manual`, `IdpClaim` or `Api`; `Manual` when the stack predates the parameter) |
| `tenancy.list()` | `TenantListResult` | Declared tenants, the isolation mode and the grant source |
| `tenancy.put(tenant_id, prefixes, profile_pattern, *, description=None, granted_by=None)` | `TenantInfo` | Create or replace one tenant; raises `IDPValidationError` on the same refusals as the API. `granted_by` lists the claim or entitlement values that grant it |
| `tenancy.set_user_tenant(email, tenant_id)` | `TenantUserGrant` | Grant one existing user one tenant, or none with `tenant_id=None`. Only under `TenantGrantSource=Api`; raises `IDPValidationError` (wrong source, undeclared tenant, an Admin) or `IDPResourceNotFoundError` (no such user) |
| `tenancy.delete(tenant_id)` | `bool` | Remove one tenant; whether it existed |
| `tenancy.apply(declarations, *, prune=False, dry_run=True)` | `TenantApplyResult` | Plan, and with `dry_run=False` write, the changes that make the stack match `declarations` |
| `tenancy.generate_policies(principals)` | `TenantPolicyResult` | A CloudFormation template of per-tenant S3 access points, plus warnings |
| `tenancy.deploy_policies(principals, *, access_point_stack=None)` | `TenantPolicyDeployResult` | Generates that template and deploys it as its own stack (default `<stack>-tenant-access-points`), creating or updating it and waiting; returns each tenant's access point ARN and alias as `TenantAccessPoint` items, and `operation` `created`, `updated` or `unchanged` |
| `tenancy.audit(*, principals=None, document_sample=500)` | `TenantAuditResult` | Read-only findings that weaken isolation |
| `tenancy.verify(document, document_name="tenancy-verify.pdf", *, tenant_ids=None, timeout_seconds=240, email_domain=None)` | `TenantVerifyResult` | Live cross-tenant check with throwaway users; every row is `PASS`, `FAIL`, `SKIP` or `ERROR` |

```python
from idp_sdk import IDPClient

client = IDPClient(stack_name="my-idp-stack")
client.tenancy.put("acme", ["clients/acme/"], "acme-*", description="ACME Corp")
report = client.tenancy.audit()
for finding in report.findings:
    print(finding.kind, finding.subject, finding.detail)
```

## Chat Operations

The [Agent Companion Chat](./agent-companion-chat.md) from Python, with the operator's own AWS credentials. `idp-cli chat` is built on `start_session` and `stream_message`.

A session always includes the Analytics and Error Analyzer agents and never the Quick Start agent. The Code Intelligence Agent and the External MCP agents are included only in a session started with `enable_code_intelligence=True` or `enable_external_mcp_agents=True`. Both send their question to a service outside the deployment, so they are off unless you ask for them.

The agents' tools run with your own AWS credentials, so they apply no per-user limit: the Analytics agent's queries and the Error Analyzer's reads are not limited to a Cognito user's configuration scope, as they are in the web UI.

The agents' tools reach the stack you chat with, in its Region, without the chat setting anything in your process environment. Each chat client looks up its stack's tables, lookup function, settings parameter, reporting database and Region once, and binds them with `idp_common.deployment_env` around each piece of agent work (building a session and each step of a turn's stream), so one process can chat with several stacks or Regions, in turn or from several threads at once, and each turn reads its own stack's values. A stack that has no reporting database or other value is given none, rather than whatever your environment or another stack names. The conversation memory a chat writes expires on the stack's own retention period, the `DataRetentionInDays` parameter the web UI's chat uses. It is read from the deployment's Parameter Store contract when the deployment publishes `ContractRevision` `7` or later, otherwise from the stack's parameters (`cloudformation:DescribeStacks`). When neither answers, the chat logs a warning saying why and uses the template's default of 365 days, so the memory still expires. The External MCP agents are read the same way, per stack: a session includes the agents named in the External MCP Agents secret of the stack it chats with, and only those, each with that stack's server configuration. A stack's secret is read once per process, the first time a chat with that stack lists its agents, so a secret created or changed later is seen by a new process.

### Sessions with the Code Intelligence Agent or External MCP agents

An opt-in agent must never see the results of Analytics or Error Analyzer turns that ran before it was added to a conversation (see [Opt-in agents and conversations that hold your data](./agent-companion-chat.md#opt-in-agents-and-conversations-that-hold-your-data)). The web UI keeps a record of that per session for each signed-in user. The SDK runs with no signed-in user and keeps no such record, so it enforces the rule by refusing any request it cannot prove safe.

What the opt-ins allow:

- **A new session with the opt-in agents.** Call `start_session`, or call `send_message` or `stream_message` without a `session_id`. The session ID is generated, so the session starts with no memory.
- **Continuing that session in the same process, through the same client, with the same opt-ins.** Every turn reaches the same orchestrator, and the session is never rebuilt from memory. Switching to another session and back is allowed.
- **Within that session, the same rule as the web UI.** Once the Analytics or Error Analyzer agent has returned a result, the opt-in agents answer that they are not available for the rest of the session. Start a new session to use them again.

What they do not allow, each raising `ChatSessionRefusedError` before anything is sent to any agent:

- **Continuing a session this client did not start, with either opt-in.** That covers a session started by another process, by an earlier run of your program, by `idp-cli chat`, by the web UI, or by another `IDPClient` in the same process. The SDK cannot tell whether such a session's earlier turns hold Analytics or Error Analyzer results.
- **Continuing a session with opt-ins other than the ones it was started with.** That covers adding an opt-in, removing one and switching between them. A session keeps the agents it was started with.

A request with neither opt-in still continues any session by its ID, including one started elsewhere, as before. An opt-in session can never be resumed after the process that started it exits.

### chat.send_message()

Send one message and return the whole reply.

**Parameters:**
- `prompt` (str, required): Natural-language message
- `session_id` (str, optional): Session ID for a multi-turn conversation; reuse the `session_id` of a previous response. When omitted, the message continues this client's current session if that session was started with the same opt-ins, and starts a new session otherwise
- `stack_name` (str, optional): Stack name override
- `enable_code_intelligence` (bool, keyword-only, default `False`): Include the Code Intelligence Agent
- `enable_external_mcp_agents` (bool, keyword-only, default `False`): Include the External MCP agents configured for the stack

**Returns:** `ChatResponse` with `response` (the reply text), `session_id` and `agent_names` (the names of the agents the session's orchestrator was built with).

**Raises:** `ChatSessionRefusedError` when the request may not continue `session_id` (see above); `IDPProcessingError` if the request fails.

```python
reply = client.chat.send_message("How many documents failed today?")
follow_up = client.chat.send_message("Which classes?", session_id=reply.session_id)
print(follow_up.response)

# A session with the External MCP agents, continued with the same opt-in
first = client.chat.send_message(
    "What does the ticketing tool know about this error?",
    enable_external_mcp_agents=True,
)
more = client.chat.send_message(
    "And the one before it?",
    session_id=first.session_id,
    enable_external_mcp_agents=True,
)
```

### chat.start_session()

Start a new session and make it the client's current one, building its agents before any message is sent.

**Parameters (all keyword-only):**
- `enable_code_intelligence` (bool, default `False`): Include the Code Intelligence Agent
- `enable_external_mcp_agents` (bool, default `False`): Include the External MCP agents
- `session_prefix` (str, default `"sdk"`): The session ID is generated as `<session_prefix>-<12 hex characters>`; `idp-cli chat` uses `cli`
- `stack_name` (str, optional): Stack name override

**Returns:** `ChatSession` with `session_id` and `agent_names`. Raises `IDPProcessingError` if the agents cannot be built.

### chat.stream_message()

Send one message and stream the orchestrator's events as they arrive. It chooses the session and refuses exactly as `send_message` does, and takes the same parameters. It returns an async iterator: an event with `"data"` carries reply text (which can include the agents' `<thinking>` blocks), one with `"current_tool_use"` names the agent being called, and `"result"` ends the turn. A refusal is raised when you call it, before iteration begins. An error raised while iterating comes from the orchestrator and is not wrapped. Start the session with `start_session` first if you need its ID.

```python
import asyncio

session = client.chat.start_session(enable_code_intelligence=True)

async def ask(prompt):
    async for event in client.chat.stream_message(
        prompt, session_id=session.session_id, enable_code_intelligence=True
    ):
        if "data" in event:
            print(event["data"], end="")

asyncio.run(ask("How is the extraction prompt assembled?"))
```

## Manifest Operations

Operations for manifest generation and validation.

### manifest.generate()

Generate a manifest file from a directory or S3 URI.

```python
result = client.manifest.generate(
    directory="./documents/",
    baseline_dir="./baselines/",
    output="manifest.csv",
    file_pattern="*.pdf",
    recursive=True
)

print(f"Documents: {result.document_count}")
print(f"Baselines matched: {result.baselines_matched}")
```

### manifest.validate()

Validate a manifest file.

```python
result = client.manifest.validate(manifest_path="./manifest.csv")

if result.valid:
    print(f"Valid manifest with {result.document_count} documents")
else:
    print(f"Invalid: {result.error}")
```

---

## Testing Operations

Operations for load testing, Test Studio evaluation results, and performance validation.

### testing.load_test()

Run load testing by copying files to the input bucket.

**Parameters:**
- `source_file` (str, required): Source file to copy
- `stack_name` (str, optional): Stack name override
- `rate` (int, optional): Files per minute for constant load (default: 100)
- `duration` (int, optional): Duration in minutes (default: 1)
- `schedule_file` (str, optional): Optional schedule file for variable load
- `dest_prefix` (str, optional): Destination prefix in S3 (default: `"load-test"`)
- `config_profile` (alias: `config_version`) (str, optional): Configuration profile to tag files with

**Returns:** `LoadTestResult` with `success`, `total_files`, `duration_minutes`, and `error`

```python
result = client.testing.load_test(
    source_file="./sample.pdf",
    rate=100,              # Files per minute
    duration=5,            # Duration in minutes
    dest_prefix="load-test"
)

print(f"Total files: {result.total_files}")
print(f"Success: {result.success}")
```

### testing.get_test_result()

Get Test Studio evaluation results for a specific test run.

**Parameters:**
- `test_run_id` (str, required): Test run identifier
- `stack_name` (str, optional): Stack name override
- `wait` (bool, optional): Wait for test run to complete if still in progress (default: False)
- `timeout` (int, optional): Maximum wait time in seconds (default: 300)
- `poll_interval` (int, optional): Polling interval in seconds (default: 5)
- `include_config` (bool, optional): Include the configuration the run captured,
  as `raw_data["config"]` (default: True). Pass `False` when you do not need it: on a
  profile with one class per document it is most of the response, and the response's
  size limit is what bounds how much per-field detail it can carry.

**Returns:** `TestRunResult` with evaluation metrics

```python
# Get result immediately (may be evaluating)
result = client.testing.get_test_result(
    test_run_id="Fake-W2-Tax-Forms-20260410-173735"
)

# Wait for evaluation to complete
result = client.testing.get_test_result(
    test_run_id="Fake-W2-Tax-Forms-20260410-173735",
    wait=True,
    timeout=900
)

print(f"Status: {result.status}")
print(f"Overall Accuracy: {result.overall_accuracy:.2%}")
print(f"Precision: {result.accuracy_breakdown['precision']:.2%}")
print(f"Recall: {result.accuracy_breakdown['recall']:.2%}")
print(f"F1 Score: {result.accuracy_breakdown['f1_score']:.2%}")
print(f"Total Cost: ${result.total_cost:.2f}")
```

### testing.compare_test_runs()

Compare multiple Test Studio evaluation runs.

**Parameters:**
- `test_run_ids` (list[str], required): List of test run identifiers to compare (minimum 2)
- `stack_name` (str, optional): Stack name override

**Returns:** `TestComparisonResult` with `metrics` for each test run and `configs`,
the differences between the configurations the runs captured.

⚠️ **`configs` has three values and `None` is not `[]`.** A run records the
configuration it ran under, and the comparison reads it back, so:

| `configs` | Meaning |
|---|---|
| a list of `{"setting": "<dotted path>", "values": {"<test run id>": "<value>"}}` | those settings differ between the runs; `<missing>` means a run has no such setting |
| `[]` | the configurations were compared and are identical |
| `None` | **nothing was compared** — fewer than two distinct runs returned a configuration |

Treating `None` as "no differences" reports the runs as identically configured
without having looked, which is the most misleading answer available when two runs
score differently. A run returns its configuration once its evaluation results have
been aggregated, and not at all if the run could not be retrieved. Metadata such as
save timestamps, and the class definitions, are excluded from the comparison.

```python
result = client.testing.compare_test_runs(
    test_run_ids=[
        "Fake-W2-Tax-Forms-20260410-173735",
        "Fake-W2-Tax-Forms-20260409-191545"
    ]
)

for test_run_id, metrics in result.metrics.items():
    print(f"\nTest Run: {test_run_id}")
    print(f"  Accuracy: {metrics['overallAccuracy']:.2%}")
    print(f"  Completed: {metrics['completedFiles']}/{metrics['filesCount']}")
    print(f"  Cost: ${metrics['totalCost']:.2f}")

if result.configs is None:
    print("\nConfigurations were not compared.")
elif not result.configs:
    print("\nConfigurations are identical.")
else:
    for difference in result.configs:
        print(f"\n{difference['setting']}")
        for test_run_id, value in difference["values"].items():
            print(f"  {test_run_id}: {value}")
```

### testing.abort_test_run()

Abort one or more Test Studio runs: stops their running document workflows and sets the runs' status to `ABORTED`. Only runs whose status is `QUEUED` or `RUNNING` can be aborted. The operation behind `idp-cli abort-test-run`.

**Parameters:**
- `test_run_ids` (list[str], required): Test run identifiers to abort
- `stack_name` (str, optional): Stack name override

**Returns:** `dict` with `success` (whether any run was aborted), `message`, `aborted_count`, `failed_count` and `errors`. Raises `IDPProcessingError` if the operation fails.

```python
result = client.testing.abort_test_run(["Fake-W2-Tax-Forms-20260410-173735"])
print(result["message"])
```

### testing.delete_deleted_runs_reporting_rows()

Delete the reporting rows that Test Studio runs deleted by an earlier release left in the reporting database. Deleting a run now deletes its rows; this removes those of runs that no longer exist, and no other run's or document's. The operation behind `idp-cli clean-test-run-reporting`. Runs with your own AWS credentials, which need the permissions that command lists, `s3:ListBucketVersions` and `s3:DeleteObjectVersion` among them: each object is deleted with every version and delete marker it has, because the reporting bucket is versioned.

**Parameters:**
- `stack_name` (str, optional): Stack name override
- `since` (`datetime.date`, optional): Only list reporting partitions on or after this date
- `until` (`datetime.date`, optional): Only list reporting partitions on or before this date
- `dry_run` (bool, default `True`): Report what would be deleted without deleting

**Returns:** `dict` with `deletedCount`, `unverifiedCount` (objects whose name matched a deleted run but whose rows could not be read, which are left), `listedCount`, the `deleted` and `unverified` object keys, `runs` (the folders treated as deleted runs: named like a run, with no run record), `readerMissing` (true when pyarrow is not installed, so no object's rows could be read), `dryRun` and `reportingBucket`. Raises `IDPProcessingError` if the cleanup fails.

```python
report = client.testing.delete_deleted_runs_reporting_rows()
print(report["deletedCount"], "objects would be deleted")
client.testing.delete_deleted_runs_reporting_rows(dry_run=False)
```

---

## Response Models

All operations return typed result objects — Pydantic models for the document,
batch, stack and config surfaces, and dataclasses for the evaluation and search
ones. Either way the fields are the same to read. Import them from the top-level
`idp_sdk` package:

```python
from idp_sdk import (
    # Document models
    DocumentUploadResult,
    DocumentStatus,
    DocumentDownloadResult,
    DocumentReprocessResult,
    DocumentRerunResult,
    DocumentDeletionResult,
    DocumentMetadata,
    DocumentInfo,
    DocumentListResult,
    ReviewInfo,
    ReviewPolicyFailure,

    # Batch models
    BatchResult,
    BatchProcessResult,
    BatchStatus,
    BatchInfo,
    BatchListResult,
    BatchReprocessResult,
    BatchRerunResult,
    BatchDownloadResult,
    BatchDeletionResult,

    # Evaluation models
    EvaluationReport,
    EvaluationMetrics,
    EvaluationBaselineListResult,
    BaselineResult,
    BaselineInfo,
    FieldComparison,
    DeleteResult,

    # Assessment models
    AssessmentConfidenceResult,
    AssessmentFieldConfidence,
    AssessmentGeometryResult,
    AssessmentFieldGeometry,
    AssessmentMetrics,

    # Search models
    SearchResult,
    SearchCitation,
    SearchDocumentReference,

    # Stack models
    StackDeploymentResult,
    StackDeletionResult,
    StackResources,
    StackOperationInProgress,
    StackMonitorResult,
    StackStableStateResult,
    FailureCause,
    FailureAnalysis,
    BucketInfo,
    CancelUpdateResult,
    OrphanedResourceCleanupResult,

    # Config models
    ConfigCreateResult,
    ConfigMigrateResult,
    ConfigValidationResult,
    ConfigUploadResult,
    ConfigDownloadResult,
    ConfigActivateResult,
    ConfigVersionInfo,
    ConfigListResult,
    ConfigDeleteResult,

    # Discovery models
    DiscoveryResult,
    DiscoveryBatchResult,

    # Manifest models
    ManifestDocument,
    ManifestResult,
    ManifestValidationResult,

    # Testing models
    StopWorkflowsResult,
    ExecutionsStoppedResult,
    DocumentsAbortedResult,
    LoadTestResult,
    TestRunResult,
    TestComparisonResult,

    # Enums
    DocumentBucket,
    DocumentState,
    Pattern,
    RerunStep,
    StackState,

    # State classification
    classify_document_state,

    # Exceptions
    IDPError,
    IDPConfigurationError,
    IDPStackError,
    IDPProcessingError,
    IDPResourceNotFoundError,
    IDPValidationError,
    IDPTimeoutError,
    ChatSessionRefusedError,
)
```

---

## Error Handling

```python
from idp_sdk import IDPClient, IDPProcessingError, IDPResourceNotFoundError

client = IDPClient(stack_name="my-stack")

try:
    result = client.document.process(file_path="./invoice.pdf")
except IDPProcessingError as e:
    print(f"Processing error: {e}")
except IDPResourceNotFoundError as e:
    print(f"Resource not found: {e}")
except Exception as e:
    print(f"Unexpected error: {e}")
```

---

## Complete Example

```python
from idp_sdk import DocumentBucket, IDPClient, RerunStep
import time

# Initialize client
client = IDPClient(stack_name="my-idp-stack", region="us-west-2")

# Upload single document
doc_result = client.document.process(file_path="./invoice.pdf")
doc_id = doc_result.document_id

# Monitor document processing. Stop on an outcome, or when the document is
# held for human review (nothing more happens until a reviewer works it).
while True:
    status = client.document.get_status(document_id=doc_id)
    print(f"Status: {status.status.value}")

    if status.bucket in (
        DocumentBucket.COMPLETED,
        DocumentBucket.FAILED,
        DocumentBucket.AWAITING_REVIEW,
    ):
        break

    time.sleep(5)

# Download results if successful
if status.status.value == "COMPLETED":
    client.document.download_results(
        document_id=doc_id,
        output_dir="./results"
    )
    print("Results downloaded successfully")

# Process a batch
batch_result = client.batch.process(source="./documents/")
batch_id = batch_result.batch_id

# Monitor batch progress
while True:
    batch_status = client.batch.get_status(batch_id=batch_id)
    print(f"Progress: {batch_status.completed}/{batch_status.total}")

    if batch_status.all_complete:
        break

    time.sleep(10)

# Download batch results
client.batch.download_results(
    batch_id=batch_id,
    output_dir="./batch_results"
)

print(f"Batch complete! Success rate: {batch_status.success_rate:.1%}")
```

---

## See Also

- [IDP CLI Documentation](./idp-cli.md) - Command-line interface
- [SDK Examples](../lib/idp_sdk/examples/) - Code examples
- [API Reference](../lib/idp_sdk/README.md) - Detailed API documentation
