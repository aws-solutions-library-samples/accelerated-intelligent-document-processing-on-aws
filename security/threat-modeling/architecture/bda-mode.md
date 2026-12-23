# BDA Mode Threat Analysis

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 3.3 |
| **Last Updated** | 2026-12-22 |
| **Applies to release** | v0.7.0 |
| **Classification** | Internal |
| **Processing Mode** | Blueprint mode, formerly BDA mode (`use_aws_blueprints: true`; `use_bda` is read as it), on Amazon Bedrock Data Automation or Amazon Textract Insights (`blueprint_service`) |

## 1. Overview

Blueprint mode hands OCR, splitting, classification and extraction for a document to an AWS managed blueprint service in a single job. Since v0.7.0 the service is chosen per configuration profile by `blueprint_service`: Amazon Bedrock Data Automation (`bedrock-data-automation`, the default) or Amazon Textract Insights (`textract-insights`). Both services run a profile's own project, which holds one blueprint per document class, and the stack maps the job's results into the standard pipeline output for the shared downstream steps. The mode reduces infrastructure complexity and trades granular configurability for simplicity. The threats below were written for BDA and apply to both services unless an entry says otherwise; "BDA project" in an entry means the profile's project on whichever service it selects.

> **Two distinct uses of each service.** This document covers **whole-pipeline
> Blueprint mode** (`use_aws_blueprints: true`). Both services can *also* be the
> **OCR engine** of Pipeline mode (`ocr.backend: bda` since v0.6.0, and
> `ocr.backend: textract-insights` since v0.7.0) feeding the normal
> classification and extraction pipeline. In that configuration the Pipeline Mode
> threats apply (see [pipeline-mode.md](pipeline-mode.md)), with BDA.T01, BDA.T04
> and BDA.T05 additionally relevant for the OCR call itself.
>
> **Per-stack OCR projects.** Each OCR backend runs on a stack-scoped project with no
> blueprints: `<stackname>_OCR_StdOutput` on Bedrock Data Automation
> (`Custom::BDAOCRProject`, logical id `BDAOCRProjectG2`, since v0.6.1) and a
> project named from the stack name on Textract Insights
> (`Custom::TextractInsightsOCRProject`, `TextractInsightsOCRProjectG2`, since
> v0.7.0). Before v0.6.1 the BDA OCR project was auto-created at runtime under one
> hardcoded, account-global name (`GENAIIDP-OCR-StandardOutput`), so stacks in an
> account shared it and one stack's changes affected another's processing; such a
> project is orphaned and can be deleted once every stack is upgraded. The stack
> parameters `EnableBDAOCRProject` and `EnableTextractInsightsOCRProject` (both
> default `true`) leave either project out, for an account whose policy denies the
> service or a VPC with no endpoint for it; a project that is denied or cannot be
> reached fails the deployment within minutes naming its switch. The handlers act
> on a Delete only when the stack itself is being deleted or a create is rolling
> back, and a Create adopts the stack's existing project, so an update that renames
> the custom resource keeps the project.
>
> **Hook-only profiles.** A profile with `model_routing.require_lambda_hook: true`
> cannot be saved with Blueprint mode on, or with the `bda` OCR backend, because
> both services run their own models on the document and cannot route them to a
> LambdaHook.

## 2. Architecture Components

```mermaid
flowchart TD
    subgraph Blueprint Mode
        BDAInvoke[Invoke Lambda] --> Service[Amazon Bedrock Data Automation<br/>or Amazon Textract Insights]
        Service -->|"completion event"| Completion[Completion Lambda]
        Completion -->|"resumes the workflow"| BDAProcess[Process Results Lambda]
        BDAInvoke -.->|"wait timed out"| Describe[DescribeDataAutomationTimeoutStep<br/>read-only job status]
        BDAProcess --> S3Out[S3: Normalized Output]
    end

    S3Input[S3: Input Document] --> BDAInvoke
    S3Out --> SharedTail[Shared Processing Tail]
```

### 2.1 Processing Steps

| Step | Lambda | AWS Service | Input | Output |
|------|--------|-------------|-------|--------|
| **Invoke** (`InvokeDataAutomationStep`) | `InvokeBDAFunction` | Bedrock Data Automation (`InvokeDataAutomationAsync`) or Textract Insights (`StartDocumentInsights`) | S3 document URI, the profile's project ARN | Job ID; the step waits up to `BDACallbackTimeoutSeconds` (default 7,200 s) for the completion event |
| **Timeout description** (`DescribeDataAutomationTimeoutStep`) | `InvokeBDAFunction` | `bedrock:GetDataAutomationStatus` or `textract:GetDocumentInsights` (read-only) | The job the wait gave up on | A failed execution naming the job and the service's error, or that the job was still running |
| **Process Results** | `BDAProcessResultsFunction` | S3 | The job's results | Normalized pipeline-format output |

### 2.2 Blueprint Configuration

- **Project**: linked per configuration profile, never set at deployment. **Sync blueprints** (`syncBdaIdp`, `idp-cli config-sync-blueprints`; `config-sync-bda` is an alias) creates or updates the profile's project on the selected service with one blueprint per class, creating a new blueprint version only for a class whose schema changed and keeping the project's pinned version and stage for the others. A field declared nullable (`["string", "null"]`) is sent with its one non-null type. Blueprints are created and updated only on a sync or an activation, never on a save
- **Routing**: a document whose profile selects Blueprint mode with no project linked runs in Pipeline mode and carries a `routing_bda_project_not_linked` warning naming the profile
- **Output Mapping**: results are transformed into the standard pipeline output format for compatibility with shared downstream steps, and each document records the service that processed it
- **Supported formats**: PDF, images, and other document types the selected service supports; Textract Insights is available only in some Regions and may need account access

## 3. BDA-Specific Threats

### BDA.T01: BDA Service Opacity

| Attribute | Value |
|-----------|-------|
| **Threat ID** | BDA.T01 |
| **Category** | STRIDE: Information Disclosure, Repudiation |
| **Description** | Bedrock Data Automation and Textract Insights are managed services with limited visibility into internal processing. Unlike Pipeline mode, customers cannot inspect intermediate OCR results, model prompts, or processing logic |
| **Attack Vector** | Not directly exploitable; represents a visibility/auditability gap |
| **Impact** | Difficulty diagnosing processing errors, limited ability to detect adversarial document manipulation, reduced forensic capability |
| **Likelihood** | Medium |
| **Severity** | Medium |
| **Affected Components** | Invoke Lambda, Bedrock Data Automation, Textract Insights |
| **Mitigations** | BDA output validation, comparison with Pipeline mode results for critical documents (the stack-managed `lending-package-pipeline`, `lending-package-bda` and `lending-package-textract-insights` profiles run one preset in each mode), evaluation framework, CloudWatch metrics monitoring. Each document's details name the service that processed it. A job that outlasts the wait no longer fails with an empty cause: `DescribeDataAutomationTimeoutStep` reads the job's status and the execution fails naming the job and the service's error. A Blueprint-mode profile with no linked project is reported on the document rather than switched to Pipeline mode silently |
| **Residual risk / recommendation** | Neither service exposes the models or prompts it runs on a document, and this repository does not state which models Textract Insights uses. |
| **Evidence** | `patterns/unified/tests/test_blueprint_wait_timeout_catch.py::test_the_wait_routes_its_timeout_to_the_describe_step`; `patterns/unified/tests/test_blueprint_wait_timeout_catch.py::test_the_describe_step_always_ends_the_execution_as_failed`; `src/lambda/queue_processor/test_run_plan_input.py::TestTheModeTheRunTakes::test_the_pipeline_fallback_is_recorded_on_the_document`; UNVERIFIED: output validation and the comparison with Pipeline mode are not matched to a test |

### BDA.T02: BDA Output Format Mapping Errors

| Attribute | Value |
|-----------|-------|
| **Threat ID** | BDA.T02 |
| **Category** | STRIDE: Tampering |
| **Description** | The normalization layer that maps a blueprint service's output to standard pipeline format could introduce data loss, misrepresentation, or injection if the service returns unexpected output structures. Textract Insights writes its results in a different layout from BDA, so the results step reads two layouts |
| **Attack Vector** | The service returns malformed or unexpected output that exploits mapping logic |
| **Impact** | Data corruption in downstream processing, incorrect extraction results passed to shared tail |
| **Likelihood** | Low |
| **Severity** | Medium |
| **Affected Components** | BDA Process Results Lambda |
| **Mitigations** | Strict output schema validation after mapping, defensive parsing, error handling with fallback to error state. A step that rebuilds a section's lists on a reloaded document discards the stored totals with the old lists, so a stale count does not outlive the list it described |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

### BDA.T03: BDA Project Configuration Tampering

| Attribute | Value |
|-----------|-------|
| **Threat ID** | BDA.T03 |
| **Category** | STRIDE: Tampering, Elevation of Privilege |
| **Description** | Modification of a profile's project (blueprints, extraction schemas) could alter processing behavior for every document that profile processes in Blueprint mode. Historically amplified by project sharing: before v0.6.1 the BDA-as-OCR project was account-global under a hardcoded name, so a change made by (or a compromise of) **any** stack in the account altered every other stack's processing — a cross-stack tampering path that bypassed per-stack RBAC entirely. |
| **Attack Vector** | Compromised admin account or direct AWS API access to modify project settings; an Admin or Author linking a profile to a project another deployment uses |
| **Impact** | Systematic misprocessing of documents, data extraction to wrong schemas |
| **Likelihood** | Low |
| **Severity** | High |
| **Affected Components** | Bedrock Data Automation and Textract Insights projects and blueprints, `sync_bda_idp_resolver`, Invoke Lambda, the OCR project functions |
| **Mitigations** | RBAC: the profile's project and the sync (`syncBdaIdp`) are Admin/Author operations, scope-checked, with Authors refused on `default` and stack-managed profiles. A project ARN a caller supplies is accepted only when it is a Bedrock Data Automation or Textract Insights project in the deployment's own partition, account and Region. A re-sync creates a version only for a class whose schema changed and keeps the pinned version and stage of every other class's entry, so it no longer resets a project's pins. CloudTrail logs both services' API calls. **Per-stack OCR projects (v0.6.1, v0.7.0)**: each OCR backend's project is a stack-owned custom resource named from the stack, adopted on a Create and destroyed only on a stack delete, so cross-stack interference through a shared account-global OCR project is eliminated. **Profile deletion (v0.6.18)**: deleting a configuration profile deletes its linked project, on either service, only when this deployment created that project for the profile and no other profile links it (`ConfigurationManager.bda_project_owned_by`); a project another profile links, or one the deployment did not create for it, is unlinked and left in place, and a failed project delete is reported as a warning. |
| **Residual risk / recommendation** | The bound on which project a profile may link is the account and Region, not the stack: an Admin or Author may link a profile to another deployment's project in the same account and Region and then sync into it, and the sync and OCR-project roles hold their project actions on every project ARN in the account and Region (`data-automation-project/*`, `project/*`). Deploy stacks that must not affect each other in separate accounts. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/bda/test_bda_blueprint_creator.py::TestBulkUpdateAgainstTheServiceModel::test_an_unchanged_blueprint_keeps_the_projects_pinned_entry`; `lib/idp_common_pkg/tests/unit/blueprints/test_textract_insights.py::TestReadBack::test_a_repeat_sync_keeps_the_projects_pinned_versions`; `src/lambda/textract_insights_ocr_project/tests/test_index.py::test_an_existing_project_is_reused_and_its_settings_brought_current`; UNVERIFIED: the account-and-Region check on a supplied ARN and the profile-deletion ownership rule are read from the code and not matched to a test here |

### BDA.T04: BDA Service Availability

| Attribute | Value |
|-----------|-------|
| **Threat ID** | BDA.T04 |
| **Category** | STRIDE: Denial of Service |
| **Description** | Throttling, outage, quota exhaustion or a missing Regional endpoint of the selected blueprint service stops document processing in Blueprint mode, and stops Pipeline mode for a profile whose OCR backend is that service |
| **Attack Vector** | Volume-based attacks exceeding service limits, regional service disruption, an account without access to Textract Insights |
| **Impact** | Complete processing stoppage for Blueprint-mode deployments |
| **Likelihood** | Medium |
| **Severity** | Medium |
| **Affected Components** | Invoke Lambda, Bedrock Data Automation, Textract Insights, the OCR project functions |
| **Mitigations** | SQS retry with DLQ, CloudWatch alarms on service errors, capacity planning, ability to switch to Pipeline mode or the other service via configuration. A job is bounded by `BDACallbackTimeoutSeconds`, after which `DescribeDataAutomationTimeoutStep` fails the execution naming why. With the `textract-insights` OCR backend a page that meets the account's concurrent-job limit waits for a free slot and is retried by the workflow if the limit does not clear. A stack still deploys where Textract Insights is not available, and either OCR project can be turned off with its stack parameter; a denied or unreachable project fails the deployment within minutes, naming its switch, instead of leaving it waiting an hour |
| **Evidence** | `src/lambda/textract_insights_ocr_project/tests/test_index.py::test_a_region_without_the_service_deploys_with_an_empty_arn`; `src/lambda/textract_insights_ocr_project/tests/test_index.py::test_a_connect_timeout_fails_the_stack_naming_the_endpoint_and_the_switch`; `scripts/tests/test_ocr_project_parameters.py::test_every_resource_of_the_project_is_gated_and_the_arn_falls_back_to_empty`; `patterns/unified/tests/test_blueprint_wait_timeout_catch.py::test_the_message_names_the_bound_the_wait_used`; UNVERIFIED: retry, DLQ and alarm behaviour are not matched to a test here |

### BDA.T05: S3 Cross-Access via BDA

| Attribute | Value |
|-----------|-------|
| **Threat ID** | BDA.T05 |
| **Category** | STRIDE: Information Disclosure |
| **Description** | Bedrock Data Automation and Textract Insights read documents from S3 and write results there for the invoking function. Misconfigured S3 bucket policies could allow the service to access unintended objects |
| **Attack Vector** | Overly permissive S3 bucket policies or IAM roles granting the service access beyond intended scope |
| **Impact** | The service processes unintended documents, potential data exposure |
| **Likelihood** | Low |
| **Severity** | Medium |
| **Affected Components** | S3 Input Bucket, `InvokeBDAFunction` role |
| **Mitigations** | The invoking function's role reads only the stack's Input bucket and writes only its Working and Output buckets, and the input and output URIs are built from the document's own key; Textract Insights reads the input and writes results with that role's S3 and KMS grants. The role's added `textract:GetDocumentInsights` and `bedrock:GetDataAutomationStatus` grants are read-only status reads of jobs in the account. Every bucket denies non-TLS requests and blocks public access |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

## 4. BDA vs. Pipeline Mode Comparison

| Security Dimension | Pipeline Mode | Blueprint Mode |
|-------------------|---------------|----------|
| **Processing visibility** | Full visibility (separate steps, intermediate outputs) | Limited (one managed job, opaque processing) |
| **Configuration granularity** | Per-step model/prompt control | Project and blueprint configuration per profile |
| **Attack surface** | Multiple API calls (Textract + Bedrock) | One job on the selected service |
| **Prompt injection risk** | Direct (prompts visible in config) | Indirect (the service's internal prompts) |
| **Intermediate data** | Stored in S3 per step | Only final output stored |
| **Audit trail** | Detailed per-step logging | Service API call logging |
| **Model routing** | Each step may use a LambdaHook; hook-only profiles possible | Not hook-routable; refused in a hook-only profile |
| **Fallback option** | Independent of the blueprint services | Can fall back to Pipeline mode or the other service |

## 5. BDA Mode Security Controls Summary

| Control | Implementation | Threats Mitigated |
|---------|---------------|-------------------|
| **Output validation** | Schema validation of normalized output | BDA.T01, BDA.T02 |
| **IAM scoping** | Project and blueprint actions limited to the account and Region; invoking role limited to starting and reading jobs | BDA.T03, BDA.T05 |
| **Supplied-ARN check** | A linked project must be on one of the two services, in the deployment's partition, account and Region | BDA.T03 |
| **Pin-preserving sync** | A re-sync versions only changed classes and keeps every other class's pinned version and stage | BDA.T03 |
| **CloudTrail** | Log both services' API calls | BDA.T03 |
| **IAM scoping (S3)** | Invoking role limited to the stack's Input, Working and Output buckets | BDA.T05 |
| **Retry/DLQ** | SQS retry with dead letter queue | BDA.T04 |
| **Bounded wait, named failure** | `BDACallbackTimeoutSeconds` and `DescribeDataAutomationTimeoutStep` | BDA.T01, BDA.T04 |
| **Optional OCR projects** | `EnableBDAOCRProject`, `EnableTextractInsightsOCRProject`; fail fast naming the switch | BDA.T04 |
| **Mode switching** | Runtime toggle to Pipeline mode or the other service as fallback; a missing project is reported on the document | BDA.T01, BDA.T04 |
| **Evaluation** | Ground truth comparison for accuracy monitoring | BDA.T01 |
| **RBAC** | Admin/Author project configuration and sync, scope-checked; Authors refused on `default` and stack-managed profiles | BDA.T03 |
