---
title: "Blueprint Mode: Bedrock Data Automation (BDA)"
description: "Bedrock Data Automation (BDA), the default Blueprint mode service: concepts and behavior"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Blueprint Mode: Bedrock Data Automation (BDA)

Blueprint mode is the processing mode of the unified pattern selected by
`use_aws_blueprints: true`. It hands the document to an AWS managed blueprint service,
which splits it into sections, classifies them and extracts their data. This page
describes Amazon Bedrock Data Automation (BDA), the default `blueprint_service`, which
does that with the blueprints of the BDA project linked to the configuration profile.
The other service is Amazon Textract Insights, selected per profile with
`blueprint_service: textract-insights`; see [Amazon Textract Insights](./textract-insights.md).
Before the unified pattern, Blueprint mode was deployed as its own pattern stack,
Pattern 1. The other processing mode is [Pipeline mode](./pattern-2.md).

For the current architecture diagram, see the unified architecture in [architecture.md](./architecture.md).

## Decisions to make

- **Which blueprint service runs the profile.** Bedrock Data Automation is the default.
  Amazon Textract Insights is the other, and does not support every feature on this
  page; blueprint optimization, for one, is a Bedrock Data Automation API. See
  [Amazon Textract Insights](./textract-insights.md).
- **Where the document classes are defined.** Each blueprint corresponds to a document
  class of the profile. Define the classes in the configuration and push them to BDA
  with **Sync blueprints…**, or define them in BDA and pull them in with **Sync from
  BDA…**. A sync has a direction and a `replace` or `merge` mode. See
  [BdaIDP Sync Feature](#bdaidp-sync-feature).
- **Whether the class schemas fit BDA.** BDA does not accept nested objects within
  objects or arrays of objects within an object definition, and it rejects some
  characters in descriptions and class names, which the sync rewrites. See
  [BDA Schema Limitations](#bda-schema-limitations).
- **Whether to optimize blueprints.** Blueprint optimization refines a blueprint
  against the ground truth of a discovery job. It is disabled by default. See
  [Blueprint Optimization](#blueprint-optimization).
- **How documents are corrected.** A Blueprint-mode document is corrected on its edit
  page without re-invoking BDA, and the structural and re-extraction actions are
  disabled. See [Editing BDA Documents](#editing-bda-documents).

## Architecture Overview

### Flow Overview
1. Document events from S3 trigger workflow execution
2. BDA Invoke Lambda starts BDA job asynchronously with a task token
3. BDA Completion Lambda processes job completion events from EventBridge
4. Completion Lambda sends task success/failure to Step Functions using the stored token
5. Process Results Lambda copies output files to designated location



https://github.com/user-attachments/assets/24547356-6d68-4935-b0fd-ddeed9c25ba8



### Components
- **Main Functions**:
  - BDA Invoke Function (bda_invoke_function): Initiates BDA jobs and stores task tokens
  - BDA Completion Function (bda_completion_function): Handles job completion events
  - Process Results Function (processresults_function): Copies and organizes output files
- **State Machine**: Coordinates workflow execution using waitForTaskToken pattern
- **EventBridge**: Routes BDA job completion events to the Completion Function
- **DynamoDB**: Tracks task tokens for asynchronous callback
- **S3 Buckets**: Input, Working, and Output storage

### State Machine Workflow
```
InvokeDataAutomationStep (with waitForTaskToken)
    |
    ├── Success -> BDA_AssembleDocumentStep -> shared tail
    |
    └── Failure -> WorkflowFailed
```

The shared tail is the same in both modes: policy rule validation, `RoutingStep`
(Review Routing), summarization and evaluation. A reprocess of a Blueprint-mode document can
start at the beginning or at a step of the shared tail (see
[Reprocessing](./document-versions.md#reprocessing)).

## Deployment

### Prerequisites
- A BDA project does not have to exist beforehand. The solution creates one for a
  configuration profile when the profile first needs one — for example the first
  time the profile is synced with BDA — and records it on the profile
- Required AWS permissions for Bedrock, Lambda, Step Functions, and S3

### Configuration

**Stack Deployment Parameters:**

Blueprint mode has no deployment parameters of its own. The stack is deployed with the
main template's parameters, and the starting configuration is chosen with
`ConfigurationPreset` (a directory under `config_library/unified/`) or
`CustomConfigPath` (the S3 URI of your own configuration file). The BDA project is
not a stack parameter: it is linked to each configuration profile (see
[BdaIDP Sync Feature](#bdaidp-sync-feature)). Summarization is controlled by
the configuration's `summarization.enabled` property.

**Configuration Management:**
- The presets are the directories under `config_library/unified/`. None is specific to Blueprint mode: set `use_aws_blueprints: true` on whichever you choose
- Configuration can be updated through the Web UI without stack redeployment
- Summarization functionality is controlled through the configuration file `summarization.enabled` property rather than CloudFormation parameters

**Note on BDA Configuration:**
In Blueprint mode, classification and extraction are performed by BDA, using the
blueprints of the BDA project linked to the configuration profile. Those blueprints
correspond to the profile's document classes, and **Sync blueprints…** and **Sync from
BDA…** on the Configuration page keep the two in step in either direction, so the classes
can be defined in the solution's configuration and pushed to BDA, or defined in BDA
and pulled into the configuration. See [BdaIDP Sync Feature](#bdaidp-sync-feature).

## Editing BDA Documents

A document processed in Blueprint mode (its configuration profile sets `use_aws_blueprints`) is corrected
on its edit page, without re-invoking Bedrock Data Automation. The Web UI decides this
from the document's configuration profile, and the `processChanges` operation refuses any
section or page change to such a document for every role; see
[Blueprint-mode documents offer data-only editing](./web-ui.md#blueprint-mode-documents-offer-data-only-editing).

### Capabilities

- **Edit Extraction Data**: Choose **Edit Data** in a section row's **⋮** menu (or
  **Edit** in the document page's action bar) to open the document's edit page, whose
  **Visual Editor** tab edits the fields
- **Modify Predictions**: Update predicted field values and review confidence scores
- **Edit the evaluation baseline**: With **Show Evaluation** on, edit the baseline values the document is evaluated against. A test set's ground truth is edited in Test Studio
- **Process the corrections**: The edit page's **Process Changes** saves the edits and
  processes the document again from policy rule validation, without BDA re-invocation:
  policy rule validation, Review Routing, summarization and evaluation run on the
  corrected values. The confirmation lists the steps before the run starts (see
  [What Process Changes runs](./web-ui.md#what-process-changes-runs))
- **Regroup pages**: **More Actions › Edit Page Grouping › Save page grouping** on the
  document page saves a new page grouping and keeps the extracted values; nothing is
  reprocessed

### Limitations

BDA splits the document into sections, classifies them and extracts their data, so
the document page's structural and re-extraction actions are disabled in Blueprint mode: **Edit
Page Class** (on the document page and the edit page), **Save and Re-extract**,
**Re-extract Sections**, **Edit Page Text** and **Reset Page Class** show the reason.
Correct values with **Edit Data** (the edit page) instead.

### How It Works

When the edit page's **Process Changes** runs on a document whose sections all have
their extracted values:

1. The run starts at policy rule validation, so the BDA branch of the workflow is not
   entered and Bedrock Data Automation is not invoked
2. Policy rule validation runs when it is enabled for the profile, then Review
   Routing, which can hold the document for review when the profile's routing rules
   say so
3. Summarization and evaluation run
4. Document status updates to COMPLETED when finished, unless the document is held

A document that is not ready for that start runs from the beginning instead. When it
has pages and sections, the workflow detects them, skips the BDA invocation, and goes
on to the same steps.

This is useful for:
- Correcting extraction errors on the edit page
- Adding baseline data for evaluation comparison
- Re-running evaluation after data corrections
- Updating document summaries after data modifications

## BDA Integration

When running in **Blueprint mode** (`use_aws_blueprints: true`), discovery provides additional automation for BDA blueprint management. This section covers BDA-specific features that are not active in Pipeline mode. It describes Bedrock Data Automation, the default `blueprint_service`; for a profile that runs Blueprint mode on Amazon Textract Insights, see [Amazon Textract Insights](./textract-insights.md), including which of these features it does not support.

### Automated Blueprint Creation

Blueprints are not created when discovery completes, and not when a configuration is
saved. Discovery adds the classes it found to the configuration profile; a **sync** then
turns the profile's classes into blueprints. A sync runs when one of these starts it:

- **Sync blueprints…** on the Configuration page, which calls the Sync BDA/IDP resolver
- `idp-cli config-sync-blueprints`, or the SDK's `sync_blueprints`
- Activating a Blueprint-mode profile, which runs an `idp_to_bda` sync in replace mode
  before it activates the profile: on the Configuration Profiles page once you confirm,
  and with `idp-cli config-activate` or the SDK's `activate`

The only Blueprint-mode step discovery starts by itself is
[Blueprint Optimization](#blueprint-optimization), and only when it is enabled. A sync:

1. **Converts to BDA Schema**: Transforms field definitions to BDA-compatible format
2. **Creates/Updates Blueprints**: Manages blueprint lifecycle in the profile's BDA project
3. **Versions Blueprints**: Creates new versions when changes are detected
4. **Integrates with Project**: Ensures blueprints are available for document processing

**Blueprint Naming Convention:**
```
{StackName}-{DocumentClass}-{UniqueId}
Example: IDP-W4Form-a1b2c3d4
```

**BDA Blueprint Sync Flow:**
```mermaid
graph TD
    A[Configuration page] --> B[Sync blueprints]
    B --> C[Sync BDA/IDP Resolver]
    C --> D[Blueprint Service]
    D --> E{Blueprint Exists?}
    E -->|Yes| F[Check for Changes]
    E -->|No| G[Create New Blueprint]
    F -->|Changes Found| H[Update Blueprint]
    F -->|No Changes| N[Skip Update]
    G --> I[Schema Converter]
    H --> I
    I --> J[Generate BDA Schema]
    J --> K[Create/Update in BDA]
    K --> L[Create Blueprint Version]
    L --> M[Update Project]
    M --> N[Success Response]
```

### Intelligent Update Detection

The system only updates blueprints when actual changes are detected:

**Change Detection Logic:**
- **Document Class Changes**: Name or description modifications
- **Field Changes**: New fields, modified descriptions, or data type changes
- **Group Changes**: Structural changes in field organization
- **Schema Changes**: Any modification that affects BDA blueprint structure

**Update Process:**
```python
# Abridged from BlueprintService._process_single_class
# (lib/idp_common_pkg/idp_common/blueprints/service.py)
if blueprint_arn:
    if self._check_for_updates(
        custom_class=custom_class, blueprint=blueprint_exists
    ):
        # Property names are sanitized before the class is transformed,
        # as on the create path
        sanitized_class, name_mapping = self._sanitize_property_names(
            deepcopy(custom_class)
        )
        # The sanitized names are written back into custom_class, which is
        # what the transform below reads
        if name_mapping:
            custom_class.clear()
            custom_class.update(sanitized_class)
            classes_modified = True

        blueprint_schema = self._transform_json_schema_to_bedrock_blueprint(
            custom_class
        )
        self.blueprint_creator.update_blueprint(
            blueprint_arn=blueprint_arn,
            stage="LIVE",
            schema=json.dumps(blueprint_schema),
        )
        # Create a version but don't associate it with the project yet
        version_result = (
            self.blueprint_creator.create_blueprint_version_without_project_update(
                blueprint_arn=blueprint_arn
            )
        )
    # An unchanged blueprint is left as it is, with no new version
```

Each class is processed in parallel, so no class updates the project itself. When
every class has finished, `_process_classes_parallel` associates every class's blueprint
with the BDA project in one call, carrying the new version where one was created and
none for an unchanged blueprint. A class skipped because its blueprint would have no
properties (reported with an `empty_blueprint` warning) has no blueprint to associate
(`bulk_update_data_automation_project`), which avoids a race between threads updating
the same project.

### BDA Schema Conversion

**Field Type Mapping:**
Discovery field types are automatically converted to BDA-compatible formats:

| Discovery Type | BDA Schema Type | Description |
|----------------|-----------------|-------------|
| `string` | `string` | Text fields, names, addresses |
| `number` | `number` | Numeric values, amounts |
| `date` | `string` with date format | Date fields with validation |
| `boolean` | `boolean` | Yes/no, checkbox fields |
| `array` | `array` | Lists or repeated elements |

**Group Conversion:**
- **Normal Groups**: Converted to BDA object definitions
- **Table Groups**: Converted to BDA array structures with item templates
- **Nested Groups**: Supported through BDA schema references

**Example Schema Conversion:**
```json
// Discovery Result
{
  "name": "W4Form",
  "description": "Employee withholding certificate",
  "groups": [
    {
      "name": "PersonalInfo",
      "groupAttributes": [
        {
          "name": "FirstName",
          "dataType": "string",
          "description": "Employee first name from line 1"
        }
      ]
    }
  ]
}

// Generated BDA Schema
{
  "class": "W4Form",
  "description": "Employee withholding certificate",
  "definitions": {
    "PersonalInfo": {
      "type": "object",
      "properties": {
        "first-name": {
          "type": "string",
          "instruction": "Employee first name from line 1"
        }
      }
    }
  }
}
```

### Blueprint Lifecycle Management

**Creation Workflow:**
1. **Discovery Completion**: Discovery results are generated and saved to the configuration table
2. **Sync Request**: A user starts a sync from the Configuration page, reaching the Sync BDA/IDP Resolver. Nothing runs automatically on a configuration change
3. **Blueprint Service**: Processes configuration and manages blueprint lifecycle
4. **Schema Generation**: Converts discovery results to BDA schema format
5. **Blueprint Creation**: Creates new blueprint in BDA service
6. **Project Integration**: Associates blueprint with BDA project
7. **Version Management**: Creates initial blueprint version

**Update Workflow:**
1. **Change Detection**: Compares new discovery results with existing blueprint
2. **Schema Update**: Generates updated BDA schema if changes detected
3. **Blueprint Update**: Updates existing blueprint with new schema
4. **Version Creation**: Creates new blueprint version
5. **Project Sync**: Ensures project references latest version

**Project Association:**
- Blueprints are associated with the BDA project linked to the configuration profile
- The project is not a stack parameter. Each profile has its own linked project, and a
  sync that sends classes to BDA (`idp_to_bda` or `bidirectional`) for a profile that
  has none creates one and records its ARN on the profile (see
  [Configuration](#configuration))
- All document classes of a profile share that profile's project
- Projects always reference the latest blueprint version

**Required Permissions:**
```yaml
BDABlueprintPermissions:
  - bedrock:CreateBlueprint
  - bedrock:UpdateBlueprint
  - bedrock:CreateBlueprintVersion
  - bedrock:ListBlueprints
  - bedrock:GetBlueprint
  - bedrock:DeleteBlueprint
  - bedrock:InvokeBlueprintOptimizationAsync
  - bedrock:GetBlueprintOptimizationStatus
```

**Monitoring:**
- Blueprint creation/update activities are logged to CloudWatch
- Schema conversion details are captured
- Error conditions are clearly documented

### Blueprint Optimization

The Blueprint Optimization feature uses the BDA `InvokeBlueprintOptimizationAsync` API to automatically improve extraction accuracy for discovered document classes. When a discovery job includes a ground truth file, the system can optimize the BDA blueprint by comparing extraction results against the ground truth and refining the blueprint schema.

#### How It Works

1. **Blueprint Lookup**: The optimizer checks if a blueprint already exists for the discovered class in the BDA project. If found, it reuses the existing blueprint; otherwise, it creates a new one following the standard naming convention (`{StackName}-{ClassName}-{hash}`).
2. **S3 Asset Preparation**: The sample document (PDF) and ground truth (JSON) S3 URIs are constructed from the discovery bucket.
3. **Optimization Invocation**: The `InvokeBlueprintOptimizationAsync` API is called with the blueprint ARN, sample document, ground truth, and an output S3 prefix.
4. **Status Polling**: The system polls `GetBlueprintOptimizationStatus` with exponential backoff (5s initial, 30s max, 15-minute timeout) until a terminal state is reached.
5. **Results Evaluation**: The optimization results (stored at `{outputPrefix}/optimization_results.json`) contain before/after metrics. The system compares `exactMatch` and `f1` scores.
6. **Schema Application**: If the optimized schema shows improvement, the blueprint is updated with the new schema, a new version is created, and the IDP class configuration is updated.

#### Optimization Flow

```mermaid
graph TD
    A[Discovery Completes with Ground Truth] --> B[Blueprint Optimization Lambda]
    B --> C{Existing Blueprint?}
    C -->|Yes| D[Reuse Existing Blueprint]
    C -->|No| E[Create New Blueprint]
    D --> F[Invoke Optimization API]
    E --> F
    F --> G[Poll for Completion]
    G --> H{Result?}
    H -->|Success| I[Fetch Results from S3]
    H -->|ServiceError/ClientError| J[Report Failure]
    H -->|Timeout| J
    I --> K{Improved?}
    K -->|Yes| L[Update Blueprint Schema]
    K -->|No| M[Keep Original Schema]
    L --> N[Create Blueprint Version]
    N --> O[Update IDP Config]
    O --> P[Report OPTIMIZATION_COMPLETED]
    M --> P
    J --> Q[Report OPTIMIZATION_FAILED]
```

#### UI Status Display

The Discovery Panel shows optimization progress with dedicated status indicators:

| Status | UI Label | Description |
|--------|----------|-------------|
| `OPTIMIZATION_IN_PROGRESS` | Optimizing | Optimization is running (blueprint creation, API invocation, polling) |
| `OPTIMIZATION_COMPLETED` | Optimized | Optimization finished (improved or no improvement) |
| `OPTIMIZATION_FAILED` | Optimization Failed | Optimization encountered an error |

The Result column shows additional context:
- **Improved**: Class name badge + accuracy improvement message (e.g., "exactMatch: 0.78 → 0.91")
- **No improvement**: Message indicating original schema was kept
- **Failed**: Expandable error details

#### Components

- **`BlueprintOptimizer`** (`lib/idp_common_pkg/idp_common/blueprints/optimizer.py`): Core orchestrator — manages the full optimization lifecycle including blueprint lookup/creation, API invocation, polling, evaluation, and schema application.
- **`blueprint_optimization` Lambda** (`src/lambda/blueprint_optimization/index.py`): Async Lambda handler invoked by the discovery processor. Writes job status to the tracking table (which the UI polls) and reports errors.
- **`OptimizationResult`**: Dataclass returned by the optimizer with status, metrics, blueprint ARN, and optionally the optimized schema.

#### Configuration

Blueprint optimization uses a Bedrock Data Automation API, so it is not available for a profile with `blueprint_service: textract-insights`. It is disabled by default. To enable it, set both `use_aws_blueprints: true` and `enable_blueprint_optimization: true` in your configuration profile via the View/Edit Configuration UI or directly in the config YAML:

```yaml
use_aws_blueprints: true
enable_blueprint_optimization: true
```

When enabled, the optimizer uses:
- The same BDA project as the main blueprint service (per configuration profile)
- The same blueprint naming convention (`{StackName}-{ClassName}-{hash}`)
- The discovery bucket for S3 input/output URIs
- The `bedrock-data-automation` client with `boto3>=1.42.0` (bundled in the Lambda function's `requirements.txt`)

#### IAM Permissions

The Blueprint Optimization Lambda requires these additional Bedrock permissions (configured in `template.yaml`):

```yaml
- bedrock:InvokeBlueprintOptimizationAsync
- bedrock:GetBlueprintOptimizationStatus
```

Resource ARN patterns:
```yaml
- arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:blueprint/*
- arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:blueprint-optimization-invocation/*
```

#### Retry and Error Handling

- **S3 Eventual Consistency**: The optimization results file may not be immediately available after the API reports success. The system retries up to 5 times with 2-second delays.
- **Polling Timeout**: If optimization doesn't complete within 15 minutes, the result is `TIMED_OUT`.
- **API Errors**: `ServiceError` and `ClientError` from the BDA API are captured and reported as `OPTIMIZATION_FAILED`.
- **Blueprint Not Found**: If the blueprint stage doesn't match (must be `LIVE`), the API returns `ResourceNotFoundException`.

### BdaIDP Sync Feature

The BdaIDP Sync feature provides bidirectional synchronization between BDA (Bedrock Data Automation) blueprints and IDP custom classes. This feature enables seamless integration between BDA's blueprint management system and IDP's document class configuration, with support for AWS Standard blueprints, optimized parallel processing, and configurable **Replace** or **Merge** sync modes.



https://github.com/user-attachments/assets/6016614d-e582-4956-8c39-c189a52f63c6



#### How BdaIDP Sync Works

The sync feature operates through the `sync_bda_idp_resolver` Lambda function, which orchestrates the synchronization process:

1. **Flexible Sync Directions**: Supports three synchronization directions:
   - `bidirectional`: Syncs both directions (default, backward compatible)
   - `bda_to_idp`: Syncs from BDA blueprints to IDP classes only
   - `idp_to_bda`: Syncs from IDP classes to BDA blueprints only
2. **Configurable Sync Modes**: Each direction supports two modes:
   - `replace` (default): Full replacement — target is aligned to match source exactly. Items not in the source are removed.
   - `merge`: Additive — source items are added to the target without removing existing items.
3. **AWS Standard Blueprint Support**: Automatically converts AWS-managed blueprints to custom blueprints
4. **Schema Transformation**: Converts between IDP JSON Schema format and BDA blueprint format
5. **Change Detection**: Only updates when actual schema changes are detected
6. **Cleanup Management**: Removes orphaned blueprints that no longer have corresponding IDP classes (replace mode only)
7. **Parallel Processing**: Uses multi-threading for improved performance with configurable worker count

#### Sync Process Flow

```mermaid
graph TD
    A[Sync Request with Direction] --> B{Sync Direction?}
    B -->|bda_to_idp or bidirectional| C[Phase 1: BDA to IDP Sync]
    B -->|idp_to_bda or bidirectional| D[Phase 2: IDP to BDA Sync]
    
    C --> E[Retrieve BDA Blueprints]
    E --> F{AWS Standard Blueprints?}
    F -->|Yes| G[Convert AWS Blueprints in Parallel]
    F -->|No| H[Load Custom Classes]
    G --> I[Normalize AWS Blueprint Schema]
    I --> J[Transform to IDP Format]
    J --> K[Create Custom Blueprints]
    K --> L[Remove AWS Blueprints from Project]
    L --> M[Save New IDP Classes]
    
    D --> N[Load IDP Custom Classes]
    N --> O[Retrieve Existing BDA Blueprints]
    O --> P[Process Classes in Parallel]
    P --> Q{Blueprint Exists?}
    Q -->|Yes| R[Check for Changes with DeepDiff]
    Q -->|No| S[Sanitize Property Names]
    R -->|Changes Found| T[Sanitize Property Names]
    R -->|No Changes| U[Skip Update]
    S --> V[Transform to BDA Format]
    T --> V
    V --> W[Create/Update Blueprint]
    W --> X[Create Blueprint Version]
    X --> Y[Update Project]
    Y --> Z[Cleanup Orphaned Blueprints]
    Z --> AA[Save Modified Classes]
    
    M --> AB[Sync Complete]
    AA --> AB
    U --> AB
```

#### Key Sync Features

**🔄 Flexible Sync Directions**
- **Bidirectional** (default): Full two-way synchronization between BDA and IDP
- **BDA to IDP**: One-way sync from BDA blueprints to IDP classes
- **IDP to BDA**: One-way sync from IDP classes to BDA blueprints
- Configurable via `sync_direction` parameter in API calls

**🎯 Intelligent Change Detection**
- Uses DeepDiff library to compare schemas and detect actual changes
- Only triggers updates when meaningful differences are found
- Prevents unnecessary blueprint versions and API calls
- Compares transformed schemas to ensure accurate change detection

**🧹 Automatic Cleanup**
- Removes BDA blueprints that no longer have corresponding IDP classes
- Maintains clean blueprint inventory in BDA projects
- Prevents accumulation of obsolete blueprints
- Only runs during `idp_to_bda` or `bidirectional` sync

**📋 Schema Transformation**
- Converts IDP JSON Schema (draft 2020-12) to BDA blueprint format (draft-07)
- Handles field type mapping and structural differences
- Preserves semantic meaning across format conversions
- Bidirectional transformation support for both sync directions

**🏢 AWS Standard Blueprint Management**
- Automatically detects AWS-managed blueprints in BDA projects
- Converts AWS Standard blueprints to custom blueprints
- Normalizes AWS blueprint schemas to fix common issues
- Creates corresponding IDP classes for AWS blueprints
- Removes AWS blueprints from project after conversion

**⚡ Parallel Processing**
- Multi-threaded processing for improved performance
- Configurable worker count via the `BDA_SYNC_MAX_WORKERS` environment variable (default: 5), for the CLI and SDK sync paths
- Parallel blueprint creation and updates
- Parallel AWS blueprint conversion
- Thread-safe operations with proper locking mechanisms

**🔧 Property Name Sanitization**
- Automatically removes special characters from property names
- Ensures BDA compatibility by sanitizing field names
- Maintains mapping of original to sanitized names
- Prevents blueprint creation failures due to invalid characters

#### Sync Direction Configuration

The sync direction can be specified when calling the sync operation:

**API operation** (`POST /op/syncBdaIdp`; the shape below is the contract in `schema.graphql`):
```graphql
mutation SyncBdaIdp {
  syncBdaIdp(direction: "bidirectional") {
    success
    message
    processedClasses
    direction
  }
}
```

**Python API:**
```python
from idp_common.blueprints.service import BlueprintService

# Initialize service
service = BlueprintService(
    dataAutomationProjectArn="arn:aws:bedrock:us-west-2:123456789012:project/my-project"
)

# Bidirectional sync (default)
result = service.create_blueprints_from_custom_configuration(
    sync_direction="bidirectional"
)

# BDA to IDP only (replace mode - removes IDP classes not in BDA)
result = service.create_blueprints_from_custom_configuration(
    sync_direction="bda_to_idp", sync_mode="replace"
)

# BDA to IDP only (merge mode - adds BDA classes, keeps existing IDP classes)
result = service.create_blueprints_from_custom_configuration(
    sync_direction="bda_to_idp", sync_mode="merge"
)

# IDP to BDA only (replace mode - removes BDA blueprints not in IDP)
result = service.create_blueprints_from_custom_configuration(
    sync_direction="idp_to_bda", sync_mode="replace"
)

# IDP to BDA only (merge mode - adds IDP classes to BDA, keeps BDA-only blueprints)
result = service.create_blueprints_from_custom_configuration(
    sync_direction="idp_to_bda", sync_mode="merge"
)
```

**Sync Mode Behavior:**

| Direction | Mode | Behavior |
|-----------|------|----------|
| `bda_to_idp` | `replace` (default) | IDP classes are replaced with BDA blueprints. Classes not in BDA are removed. |
| `bda_to_idp` | `merge` | BDA blueprints are added to IDP. Existing IDP classes are kept. |
| `idp_to_bda` | `replace` (default) | BDA blueprints are replaced with IDP classes. Orphaned blueprints are deleted. |
| `idp_to_bda` | `merge` | IDP classes are pushed to BDA. Existing BDA-only blueprints are kept. |

**Environment Configuration:**
```bash
# Configure maximum parallel workers (default: 5).
# Read from the calling process, so this applies to `idp-cli config-sync-blueprints`
# and the SDK. A sync started from the Web UI always uses the default.
BDA_SYNC_MAX_WORKERS=10
```

#### AWS Standard Blueprint Conversion

The sync feature includes automatic conversion of AWS Standard blueprints to custom blueprints:

**Conversion Process:**
1. **Detection**: Identifies AWS-managed blueprints (containing `aws:blueprint` in ARN)
2. **Normalization**: Fixes common issues in AWS blueprint schemas:
   - Adds missing `$schema` field (draft-07)
   - Adds missing `type` fields to root and definitions
   - Adds missing `instruction` fields to `$ref` properties
   - Fixes array items with BDA-specific fields
   - Fixes double-escaped quotes in instruction strings
3. **Transformation**: Converts normalized BDA schema to IDP class format
4. **Blueprint Creation**: Creates new custom blueprint from transformed schema
5. **Project Update**: Removes AWS blueprint and adds custom blueprint to project
6. **Configuration Save**: Saves new IDP class to configuration table

**Schema Normalization Examples:**

```python
# Before normalization (AWS blueprint)
{
  "definitions": {
    "Address": {
      "properties": {
        "street": {
          "$ref": "#/definitions/Street"
          # Missing instruction field
        },
        "items": {
          "type": "array",
          "items": {
            "type": "string",
            "inferenceType": "explicit",  # Should not be in items
            "instruction": "Item description"
          }
        }
      }
    }
  }
}

# After normalization
{
  "$schema": "http://json-schema.org/draft-07/schema#",  # Added
  "type": "object",  # Added
  "definitions": {
    "Address": {
      "type": "object",  # Added
      "properties": {
        "street": {
          "$ref": "#/definitions/Street",
          "instruction": "-"  # Added
        },
        "items": {
          "type": "array",
          "instruction": "-",  # Added
          "inferenceType": "explicit",  # Moved to array level
          "items": {
            "type": "string"  # Cleaned up
          }
        }
      }
    }
  }
}
```

**Parallel Conversion:**
- AWS blueprints are converted in parallel using ThreadPoolExecutor
- Configurable worker count (default: min(3, BDA_SYNC_MAX_WORKERS))
- Thread-safe operations with proper locking
- Skips blueprints that already have corresponding IDP classes

#### Limitations and Constraints

##### BDA Schema Limitations

**Nested Objects Not Supported:**
BDA currently has limitations with complex nested structures that affect sync operations:

```json
// ❌ NOT SUPPORTED: Nested objects within objects
{
  "employee": {
    "type": "object",
    "properties": {
      "personalInfo": {
        "type": "object",
        "properties": {
          "name": {"type": "string"},
          "address": {"type": "string"}
        }
      }
    }
  }
}

// ✅ SUPPORTED: Flat object structure
{
  "employee": {
    "type": "object",
    "properties": {
      "name": {"type": "string"},
      "address": {"type": "string"},
      "department": {"type": "string"}
    }
  }
}
```

A top-level object like `employee` can be written inline, as above, or under `$defs` and referenced with `$ref`. BDA itself accepts only the second form, so the sync converts an inline object into a blueprint definition and a reference to it. The field keeps its name in the blueprint either way.

**Arrays of Objects Within Objects Not Supported:**
BDA does not accept an array of objects inside an object definition:

```json
// ❌ NOT SUPPORTED: An array of objects within an object definition
{
  "Employee": {
    "type": "object",
    "properties": {
      "shifts": {
        "type": "array",
        "items": {"$ref": "#/$defs/Shift"}
      }
    }
  }
}

// ✅ SUPPORTED: Top-level arrays
{
  "employees": {
    "type": "array",
    "items": {"$ref": "#/$defs/Employee"}
  }
}
```

An array of plain values, such as `{"type": "array", "items": {"type": "string"}}`, is kept inside an object definition, as long as no top-level array uses that object as its items. BDA rejects an array nested inside an array's items, so in an object such as `Employee` above, which `employees` uses as its items, an array of plain values is dropped too. Each dropped field is reported as a warning for the class.

**Characters BDA does not accept in descriptions:**
BDA rejects a whole blueprint when the class description or any field's description (which becomes the field's instruction) contains a character outside the set it accepts. That set is ASCII without `^`, `` ` ``, `{`, `}` and `~`, plus the accented Latin letters and a few symbols such as `€`, `£`, `°` and `©`. Typographic dashes, the left single quote (`‘`), the ellipsis, the no-break space, bullets, Greek, Cyrillic, CJK and emoji are all rejected. The right single quote and both curly double quotes are accepted.

The sync therefore rewrites those characters in the blueprint it sends. Your configuration is not changed. Where an equivalent exists, the character is replaced: dashes become `-`, the left single quote and backticks become `'`, other curly quotes outside the set become straight quotes, `…` becomes `...`, unusual spaces become a plain space, a bullet becomes `-`, `×` becomes `x`, `→` becomes `->`, and `{` and `}` become `(` and `)`. Accented letters outside the set lose the accent, so `ý` becomes `y`. A character with no equivalent, such as a CJK character, `^` or `~`, is removed. Each removal is reported as an `unsupported_characters` warning for the class, and a description that is blank, or has nothing left after removal, becomes `-`.

**Characters BDA does not accept in a class name:**
The class name becomes the blueprint's `class`, which BDA limits to the same characters as descriptions and to 60 characters. The sync does not replace the characters there, because the class name is what comes back from BDA: a sync from BDA to IDP reads it as the class name. Instead, each character BDA does not accept is written as `_x` followed by its code point and `_`, so `Invoice — {EU}` reaches BDA as `Invoice _x2014_ _x007B_EU_x007D_`, and the accelerator turns it back into `Invoice — {EU}` when it reads the class from BDA, including in the results it stores for each document. A class name that only uses characters BDA accepts is sent unchanged. A class whose name is longer than 60 characters after this escaping fails to sync with a message that says so; shorten the name.

**Integer fields:**
BDA rejects a whole blueprint that declares `"type": "integer"` anywhere. The sync sends such a field as `number` and adds `(a whole number)` to its instruction, or `(whole numbers)` for a list of integers, so BDA is still told to return a whole number. Your configuration is not changed. A later sync from BDA to IDP reads the field back as `number`.

**Classes with no fields BDA can hold:**
BDA rejects a blueprint with no fields. A class that has no properties, such as one describing boilerplate pages, or whose every field is dropped for one of the reasons above, is therefore not sent to BDA. The sync names it in a warning, alongside the fields it dropped from it, and does not count it as synced; the rest of the sync goes ahead. The Web UI shows the warning in the sync message, `idp-cli config-sync-blueprints` and `config-activate` list the class as not sent, and the SDK returns it in `unsent_classes` (`bda_unsent_classes` from `activate`). In replace mode, a blueprint synced for that class earlier is removed. In merge mode it is kept, with the fields it had when it was last synced. To have BDA recognise such a document type, give the class at least one field BDA can represent.

##### AWS Standard Blueprint Handling

- AWS-provided blueprints (identifiable by `aws:blueprint` in ARN) are read-only
- During `bda_to_idp` or `bidirectional` sync, AWS blueprints are automatically converted to custom blueprints, transformed into IDP classes, and removed from the BDA project after successful conversion
- Conversion only occurs if no corresponding IDP class exists
- Failed conversions are logged but don't stop the sync process

#### Sync Performance

**Multi-Threading Configuration:**

```bash
# Read from the calling process's environment; default 5
BDA_SYNC_MAX_WORKERS=10

# Processing breakdown:
# - IDP to BDA sync: Uses max_workers threads
# - AWS blueprint conversion: Uses min(3, max_workers) threads
# - Thread-safe operations with locking mechanisms
```

⚠️ **This variable only applies to the CLI and SDK sync path, not to the Web
UI's.** `BlueprintService` reads it with `os.environ.get`, so it picks up
whatever the calling process exports. That works for `idp-cli config-sync-blueprints`
and for the `idp_sdk` config operations, which construct the service in-process
— export it in your shell before running them. No CloudFormation template sets
it, so the Web UI's **Sync blueprints** / **Sync from BDA** buttons run in
`SyncBdaIdpResolverFunction` with the default of 5 and cannot be tuned without
editing the template.

**Performance Characteristics:**

| Operation | Processing Mode | Default Workers | Typical Time |
|-----------|----------------|-----------------|--------------|
| IDP to BDA Sync | Parallel | 5 | 2-5s per class |
| AWS Blueprint Conversion | Parallel | 3 | 3-7s per blueprint |
| Change Detection | Sequential | N/A | <1s per class |
| Schema Transformation | Sequential | N/A | <1s per class |

**Optimization Tips:**
- When syncing many classes from the CLI or SDK, export
  `BDA_SYNC_MAX_WORKERS` at 10-20 before running. This has no effect on a sync
  started from the Web UI
- Monitor CloudWatch logs for thread execution times
- Consider sync direction to avoid unnecessary operations
- Use `idp_to_bda` when only updating blueprints from IDP changes
- Use `bda_to_idp` when only importing AWS blueprints or BDA changes

#### Best Practices for Sync

**1. Choose Appropriate Sync Direction:**
```python
# After modifying IDP classes in UI
service.create_blueprints_from_custom_configuration(
    sync_direction="idp_to_bda"  # Only update BDA blueprints
)

# After adding AWS Standard blueprints to BDA project
service.create_blueprints_from_custom_configuration(
    sync_direction="bda_to_idp"  # Only import to IDP
)

# For complete synchronization
service.create_blueprints_from_custom_configuration(
    sync_direction="bidirectional"  # Full two-way sync
)
```

**2. Use Simplified IDP Schemas:**

Flatten complex structures — avoid nested objects and place arrays at the top level only:

```json
{
  "properties": {
    "employees": {
      "type": "array",
      "description": "List of employees",
      "items": {"$ref": "#/$defs/Employee"}
    }
  },
  "$defs": {
    "Employee": {
      "type": "object",
      "properties": {
        "name": {"type": "string"},
        "id": {"type": "string"}
      }
    }
  }
}
```

**3. Pre-Sync Validation Checklist:**
- ✅ No nested objects within object definitions
- ✅ No arrays of objects within object definitions, and no arrays at all in an object used as a top-level array's items
- ✅ All array properties have description or instruction fields
- ✅ Field names follow BDA naming conventions (no special characters like &, /)
- ✅ Schema uses supported data types (string, number, boolean)
- ✅ Property names are less than 60 characters
- ✅ No double-escaped quotes in instruction strings

**4. Schema Design — Recommended Pattern:**
```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "SimpleInvoice",
  "type": "object",
  "description": "Simple invoice document",
  "properties": {
    "invoiceNumber": {
      "type": "string",
      "description": "Invoice number"
    },
    "invoiceDate": {
      "type": "string", 
      "description": "Invoice date"
    },
    "lineItems": {
      "type": "array",
      "description": "Invoice line items",
      "items": {"$ref": "#/$defs/LineItem"}
    }
  },
  "$defs": {
    "LineItem": {
      "type": "object",
      "properties": {
        "description": {"type": "string", "description": "Item description"},
        "quantity": {"type": "number", "description": "Item quantity"},
        "unitPrice": {"type": "number", "description": "Unit price"},
        "totalPrice": {"type": "number", "description": "Total price"}
      }
    }
  }
}
```

#### Troubleshooting Sync Issues

**Common Error Patterns:**

| Error | Cause | Solution |
|-------|-------|----------|
| `Skipping nested object property 'personalInfo'` | Nested objects not supported by BDA | Flatten the object structure into individual fields |
| `Array property missing required 'instruction' field` | Missing metadata | Handled automatically (defaults to "-") |
| `BDA schema validation failed` | Invalid schema format | Ensure schema follows BDA draft-07 requirements |
| `Property name contains invalid characters` | Special characters in names | Automatically sanitized; check logs for name mapping |
| `Failed to normalize AWS blueprint schema` | Unsupported AWS blueprint structures | Check AWS blueprint format; may need manual intervention |
| `Thread execution error during parallel processing` | Parallel processing failure | Check CloudWatch logs. If you are syncing from the CLI or SDK, lower `BDA_SYNC_MAX_WORKERS`; a sync started from the Web UI is already at the default of 5, so retry it and read the thread logs instead |

**Debugging Steps:**

1. **Check CloudWatch Logs**: Review `sync_bda_idp_resolver` and `BlueprintService` logs for detailed error messages, thread execution logs, and property name sanitization mappings.
2. **Validate Schema Structure**: Use JSON Schema validators; look for nested objects/arrays in definitions; check for special characters in property names.
3. **Test with Simplified Schema**: Start with a minimal test schema, verify sync works, then gradually add complexity.
4. **Verify Sync Direction**: Confirm the correct direction for your use case; test each direction independently if issues occur.

## Monitoring and Metrics

### CloudWatch Metrics
The pattern publishes detailed metrics to CloudWatch:

- **BDA API Metrics**:
  - `BDARequestsTotal`: Total number of API requests
  - `BDARequestsSucceeded`: Successful API requests
  - `BDARequestsFailed`: Failed API requests
  - `BDARequestsThrottles`: API throttling events
  - `BDARequestsRetrySuccess`: Successful retries after throttling
  - `BDARequestsMaxRetriesExceeded`: Cases where max retries were exhausted
  - `BDARequestsLatency`: API request duration in milliseconds
  - `BDARequestsTotalLatency`: Total duration including retries

- **BDA Job Metrics**:
  - `BDAJobsTotal`: Total number of BDA jobs
  - `BDAJobsSucceeded`: Successfully completed jobs
  - `BDAJobsFailed`: Failed job executions

### Dashboard Components
The included CloudWatch dashboard provides visibility into the workflow:

- **API Request Panels**:
  - API request success/failure rates per minute
  - API throttling and retry metrics
  - Job execution success/failure trends

- **Lambda Performance**:
  - Function duration for all Lambda functions
  - Long-running invocation tracking
  - Memory utilization metrics

- **Error Tracking**:
  - Log-based panels for API throttling events
  - Job execution failures with detailed error messages
  - Lambda function errors and timeouts

## Concurrency and Throttling

### BDA API Throttling
Implements exponential backoff with retry handling for transient errors:
```python
MAX_RETRIES = 7
INITIAL_BACKOFF = 2  # seconds
MAX_BACKOFF = 300   # 5 minutes

# Retryable error codes
retryable_errors = [
    'ThrottlingException',
    'ServiceQuotaExceededException',
    'RequestLimitExceeded',
    'TooManyRequestsException',
    'InternalServerException'
]
```

### Error Handling
- Retries on transient failures with exponential backoff
- Clear distinction between retryable and non-retryable errors
- Detailed metrics for tracking throttling events and retries
- Dead Letter Queue for EventBridge target to capture unprocessed events
- Comprehensive error logging with cause and stack traces

## Workflow Details

### Invocation Step
```python
# Example BDA invocation payload
payload = {
    "inputConfiguration": {
        "s3Uri": input_s3_uri
    },
    "outputConfiguration": {
        "s3Uri": output_s3_uri
    },
    "dataAutomationConfiguration": {
        "dataAutomationProjectArn": data_project_arn,
        "stage": "LIVE"
    },
    "dataAutomationProfileArn": f"arn:aws:bedrock:{region}:{account_id}:data-automation-profile/us.data-automation-v1",
    "notificationConfiguration": {
        "eventBridgeConfiguration": {
            "eventBridgeEnabled": True
        }
    }
}
```

### Processing Step
- Tracks execution task tokens in DynamoDB with expiration time
- Listens for EventBridge events from BDA job completion
- Retrieves task token from DynamoDB when job completes
- Sends success or failure to Step Functions workflow
- Publishes detailed metrics for monitoring

### Results Processing
- Copies BDA output files from working bucket to final output location
- Organizes results in the same directory structure as input
- Produces standardized output format for UI consumption
- Updates execution status with job result information

### Human-in-the-Loop (HITL)

Human review is built into the solution's Web UI; it does not use Amazon SageMaker
Augmented AI (A2I). Reviewers validate and correct extracted information when the
system's confidence falls below a specified threshold, or when a
[routing rule](./review-routing.md) of the configuration sends the document to a
review queue.

**Configuration:** Whether documents are held for review is the **Review Routing**
switch of the configuration (Web UI **Configuration → Processing Settings → Review
Routing (Optional)**, or the `hitl.enabled` key in the config YAML),
not a CloudFormation parameter — the `EnableHITL` parameter was removed in v0.4.11.
A newly created stack turns it on; see
[The Review Routing switch](./review-routing.md#the-review-routing-switch) for how
to turn it off for unattended processing.

For comprehensive HITL documentation including workflow details, configuration steps, best practices, and troubleshooting, see the [Human-in-the-Loop Review Guide](./human-review.md). 

## Best Practices
1. **BDA Project Configuration**:
   - Define the document classes in the configuration profile, or in the BDA project's blueprints, and keep the two in step with **Sync blueprints…** and **Sync from BDA…**
   - Use BDA's built-in capabilities for document type detection and field extraction
   - Test BDA configuration thoroughly before integrating with IDP stack

2. **Configuration Management**:
   - Use the configuration library for IDP-specific settings (summarization, evaluation, etc.)
   - Leverage the Web UI for IDP configuration updates without redeployment

3. **Monitoring and Scaling**:
   - Monitor BDA service quotas and adjust concurrency as needed
   - Implement exponential backoff with jitter for API throttling
   - Set up EventBridge rules to capture all job status events
   - Include DLQ for EventBridge targets to capture unprocessed events

4. **Error Handling**:
   - Ensure token storage has appropriate TTL to avoid stale tokens
   - Handle partial successes appropriately in the results processor
   - Maintain comprehensive logging for troubleshooting
   - Use CloudWatch dashboards to monitor performance metrics

5. **Security and Reliability**:
   - Enable detailed CloudWatch metrics for API requests and job executions
   - Configure alerts for unusual throttling or error patterns
   - Use appropriate IAM roles with least privilege principles
   - Implement proper error handling for BDA job failures

6. **HITL Management**:
   - Set the confidence threshold (`hitl.confidence_threshold`) in the configuration based on business requirements
   - Regularly check the review queues for pending items to avoid processing delays
   - Establish consistent correction guidelines if multiple reviewers are involved
