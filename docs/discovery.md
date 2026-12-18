---
title: "Discovery Module"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Discovery Module

The Discovery module is an intelligent document analysis system that automatically identifies document structures, field types, and organizational patterns to generate document processing configurations. Discovery works identically in both processing modes of the [unified pattern](architecture.md) — **Blueprint mode** (`use_aws_blueprints: true`) and **Pipeline mode** (`use_aws_blueprints: false`). When Blueprint mode is active, discovery also automates BDA blueprint creation and management.

Demo video (Single Doc Discovery) (4m)

https://github.com/user-attachments/assets/9c3923fb-f4ff-43cd-a563-44c7c6132921

Demo video (Multiple Doc Discovery) (4m)

https://github.com/user-attachments/assets/b0bc5df0-cd8f-472c-98c6-299ac3a9bd43


## Table of Contents

- [Overview](#overview)
  - [What is Discovery](#what-is-discovery)
  - [Key Features](#key-features)
  - [Use Cases](#use-cases)
- [Architecture](#architecture)
  - [Core Components](#core-components)
  - [Processing Flow](#processing-flow)
  - [Integration Points](#integration-points)
- [Discovery Methods](#discovery-methods)
  - [Discovery Without Ground Truth](#discovery-without-ground-truth)
  - [Discovery With Ground Truth](#discovery-with-ground-truth)
  - [Multi-Section Package Discovery](#multi-section-package-discovery)
  - [Multi-Document Collection Discovery](#multi-document-collection-discovery)
  - [Choosing the Right Method](#choosing-the-right-method)
- [Configuration](#configuration)
  - [Model Configuration](#model-configuration)
  - [Prompt Customization](#prompt-customization)
  - [Output Format Configuration](#output-format-configuration)
  - [Configuration Management](#configuration-management)
- [Using the Discovery Module](#using-the-discovery-module)
  - [Web UI Interface](#web-ui-interface)
  - [API Integration](#api-integration)
  - [Processing Results](#processing-results)
  - [Class name normalization](#class-name-normalization)
- [BDA Integration](#bda-integration)
  - [Automated Blueprint Creation](#automated-blueprint-creation)
  - [Intelligent Update Detection](#intelligent-update-detection)
  - [BDA Schema Conversion](#bda-schema-conversion)
  - [Blueprint Lifecycle Management](#blueprint-lifecycle-management)
  - [BdaIDP Sync Feature](#bdaidp-sync-feature)
- [Best Practices](#best-practices)
  - [Document Selection](#document-selection)
  - [Ground Truth Preparation](#ground-truth-preparation)
  - [Configuration Tuning](#configuration-tuning)
- [Troubleshooting](#troubleshooting)
  - [Common Issues](#common-issues)
  - [Error Handling](#error-handling)
- [Limitations](#limitations)
  - [Known Limitations](#known-limitations)


## Overview

### What is Discovery

The Discovery module analyzes document samples to automatically identify:

- **Document Structure**: Logical groupings of fields and sections
- **Field Types**: Data types (string, number, date, etc.) for each field
- **Field Descriptions**: Contextual information about field purpose and location
- **Document Classes**: Categorization and naming of document types
- **Organizational Patterns**: How fields are grouped and related

This analysis produces structured configuration templates that can be used to configure document processing workflows. The discovery process is the same regardless of whether you run in Blueprint mode or Pipeline mode — the only difference is that Blueprint mode adds automatic blueprint creation as a downstream step.

### Key Features

- **🤖 Automated Analysis**: Uses advanced LLMs to analyze document structure without manual intervention
- **📋 Configuration Generation**: Creates ready-to-use configuration templates for document processing
- **🎯 Ground Truth Support**: Leverages existing labeled data to improve discovery accuracy
- **📄 Multi-Section Discovery**: Discover multiple document classes from a single multi-page PDF package by defining page ranges
- **✨ AI Auto-Detect Sections**: Automatically identify section boundaries using LLM analysis
- **🏷️ Class Name Hints**: Pre-label discovered classes from auto-detect or manual labels
- **🔧 Configurable Models**: Supports multiple Bedrock models with customizable parameters
- **📝 Custom Prompts**: Allows fine-tuning of analysis behavior through prompt engineering
- **🔄 Iterative Refinement**: Enables progressive improvement of document understanding
- **🌐 Multi-Format Support**: Handles PDF documents and various image formats
- **⚡ Real-Time Processing**: Provides immediate feedback through the web interface
- **📊 PDF Page Thumbnails**: Visual page preview with color-coded range highlighting in the browser
- **🔗 BDA Blueprint Automation**: Automatic BDA blueprint creation when running in Blueprint mode
- **📦 Multi-Document Collection Discovery**: Discover document classes from a collection of documents using embedding-based clustering (local or S3)

### Use Cases

**New Document Type Onboarding:**
- Analyze sample documents to understand structure
- Generate initial processing configuration
- Reduce time-to-production for new document types

**Configuration Optimization:**
- Improve existing document processing accuracy
- Identify missing fields or incorrect field types
- Refine field descriptions and groupings

**Document Understanding:**
- Explore unknown document formats
- Understand complex document structures
- Document field relationships and dependencies

**Rapid Prototyping:**
- Quickly bootstrap new document processing workflows
- Test processing approaches with minimal setup
- Validate document processing concepts

## Architecture

### Core Components

**Discovery Processor Lambda (`src/lambda/discovery_processor/index.py`):**
- Handles discovery jobs from the SQS queue
- Orchestrates document analysis workflow using common services
- Consistent job status management and error reporting
- Triggers configuration updates (including BDA blueprint automation in Blueprint mode)

**Classes Discovery Service (`lib/idp_common_pkg/idp_common/discovery/classes_discovery.py`):**
- Core discovery engine for document analysis and structure identification
- LLM-powered document understanding with configurable Bedrock models
- Generates standardized document class definitions
- Supports both guided (ground truth) and unguided discovery methods

**Discovery Panel UI (`src/ui/src/components/discovery/DiscoveryPanel.tsx`):**
- Unified web interface for all discovery operations
- Job status tracking by polling `listDiscoveryJobs` every 10 seconds while a job
  is active and filtering client-side for the job id
  (`src/ui/src/components/discovery/DiscoveryJobDetails.tsx`); there is no
  `getDiscoveryJob` operation, and GraphQL subscriptions are not used
- PDF page thumbnail rendering with color-coded range highlighting
- Configuration export and integration

**Discovery Tracking Table (DynamoDB):**
- Job status tracking and progress monitoring
- Metadata storage for job information
- Enables real-time UI updates via event coordination

**Configuration Table (DynamoDB):**
- Discovered classes are stored as "custom" configuration classes
- Shared across both Blueprint and Pipeline processing modes

**BDA Blueprint Automation (Blueprint mode only):**
- **Sync BDA/IDP Resolver** (`nested/api-resolvers/src/lambda/sync_bda_idp_resolver/index.py`): Synchronizes blueprints between a configuration profile and a BDA project. It backs the `syncBdaIdp` operation, so it runs **only when a user asks for it** from the Configuration page — nothing triggers it on a configuration change. Supports `bda_to_idp`, `idp_to_bda`, `bidirectional` (the default) and `cleanup_orphaned` directions, and enforces Admin/Author plus configuration-profile scope server-side
- **Blueprint Optimization Function** (`src/lambda/blueprint_optimization/index.py`): Iteratively refines a discovered class's BDA blueprint against a supplied ground-truth file. Invoked asynchronously by the discovery processor, and only when `use_aws_blueprints` and `enable_blueprint_optimization` are both set, a ground-truth file was provided, and the document is a PDF
- **BDA Blueprint Service** (`lib/idp_common_pkg/idp_common/blueprints/service.py`): Blueprint lifecycle management, schema conversion, and project synchronization
- **Schema Converter** (`lib/idp_common_pkg/idp_common/blueprints/schema_converter.py`): Transforms discovery results to BDA-compatible schemas

### Processing Flow

```mermaid
graph TD
    A[Document Upload] --> B[Discovery Job Creation]
    B --> C[SQS Queue]
    C --> D[Discovery Processor Lambda]
    D --> E{Ground Truth Available?}
    E -->|Yes| F[Discovery with Ground Truth]
    E -->|No| G[Discovery without Ground Truth]
    F --> H[Bedrock LLM Analysis]
    G --> H
    H --> I[Structure Extraction]
    I --> J[Configuration Generation]
    J --> K[Configuration Table Update]
    K --> L{Blueprint Mode?}
    L -->|Yes| M[BDA Blueprint Automation]
    M --> N[Create/Update Blueprints]
    N --> O[Job Completion]
    L -->|No| O
    O --> P[UI Notification]
```

### Integration Points

**S3 Integration:**
- Document storage and retrieval
- Ground truth file processing
- Result artifact storage

**DynamoDB Integration:**
- Job tracking and status management
- Configuration storage and retrieval
- Metadata persistence

**Bedrock Integration:**
- LLM-powered document analysis
- Configurable model selection
- Prompt-based structure extraction

**Web UI API Integration:**
- Job status written to DynamoDB and read by the UI, which polls `listDiscoveryJobs` through the REST API while a job is in flight
- Operations routed by the shared dispatcher at `POST /op/{field}` (`nested/api-resolvers/`)
- Configuration management APIs

## Discovery Methods

### Discovery Without Ground Truth

This method analyzes documents from scratch without any prior knowledge or labeled examples.

**How it Works:**
1. Document is processed through OCR or direct text extraction
2. LLM analyzes the document structure and content
3. Fields are identified based on visual layout and text patterns
4. Document class and description are generated automatically
5. Field groupings and relationships are determined

**Best For:**
- Completely new document types
- Exploratory analysis of unknown formats
- Initial document understanding
- Rapid prototyping scenarios

**Configuration Example:**
```yaml
discovery:
  without_ground_truth:
    model_id: "us.amazon.nova-pro-v1:0"
    temperature: 0.0
    top_p: 0.1
    max_tokens: ""    # empty = the model's maximum output
    system_prompt: >-
      You are an expert in processing forms. Analyze forms line by line to identify 
      field names, data types, and organizational structure. Focus on creating 
      comprehensive blueprints for document processing without extracting actual values.
    user_prompt: >-
      This image contains forms data. Analyze the form line by line...
```

**Output Structure:**
```json
{
  "document_class": "W4-Form",
  "document_description": "Employee withholding allowance certificate",
  "groups": [
    {
      "name": "EmployeeInformation",
      "description": "Personal details of the employee",
      "attributeType": "group",
      "groupType": "normal",
      "groupAttributes": [
        {
          "name": "FirstName",
          "dataType": "string",
          "description": "Employee's first name from line 1"
        }
      ]
    }
  ]
}
```

### Discovery With Ground Truth

This method uses existing labeled data or known field definitions to optimize the discovery process.

**How it Works:**
1. Ground truth data is loaded from S3 (JSON format)
2. Document is analyzed with reference to expected fields
3. LLM matches document structure to ground truth patterns
4. Field descriptions and types are refined based on known data
5. Missing or additional fields are identified and documented

**Best For:**
- Improving existing configurations
- Leveraging known document structures
- Ensuring consistency with established patterns
- Optimizing field extraction accuracy

**Ground Truth Format:**
```json
{
  "document_class": "W4Form",
  "employee_name": "John Smith",
  "ssn": "123-45-6789",
  "address": "123 Main Street",
  "filing_status": "Single",
  "dependents": 0
}
```

**Configuration Example:**
```yaml
discovery:
  with_ground_truth:
    model_id: "us.amazon.nova-pro-v1:0"
    temperature: 0.0
    top_p: 0.1
    max_tokens: ""    # empty = the model's maximum output
    system_prompt: >-
      You are an expert in processing forms. Use provided ground truth data as 
      reference to optimize field extraction and ensure consistency with expected 
      document structure and field definitions.
    user_prompt: >-
      This image contains unstructured data. Analyze the data line by line using 
      the provided ground truth as reference...
      <GROUND_TRUTH_REFERENCE>
      {ground_truth_json}
      </GROUND_TRUTH_REFERENCE>
```

### Multi-Section Package Discovery

For multi-page document packages (e.g., lending packages, insurance packets, healthcare bundles) that contain multiple different document types, the Discovery module supports discovering **multiple classes from a single PDF** by defining page ranges.

#### Discovery Modes

When a PDF file is selected, the UI presents two discovery modes:

- **Single Section Document**: Discovers one class from the entire document (with optional ground truth). This is the original behavior.
- **Multi-Section Package**: Define page ranges to discover multiple classes from different sections of the document. Each range creates a separate, independent discovery job.

#### Page Range Selection

In Multi-Section Package mode, the UI displays:

1. **PDF Page Thumbnails** — rendered in the browser using `pdfjs-dist`, showing a visual grid of all pages with color-coded highlighting for each defined range
2. **Page Range Inputs** — editable start/end page numbers for each range
3. **Document Type Labels** — optional text field per range for labeling the document type (e.g., `W2-Form`, `Invoice`). When provided, the label is used as a class name hint for the discovery LLM. Labels are normalized to the class-name character set before use (see [Class name normalization](#class-name-normalization)).

#### AI Auto-Detect Sections

The **"✨ Auto-detect sections"** button uses an LLM to automatically identify section boundaries:

1. The PDF is uploaded to S3
2. The `autoDetectSections` operation (`POST /op/autoDetectSections`) calls a Lambda that sends the full PDF to Bedrock
3. The LLM returns a JSON array of sections: `[{"start": 1, "end": 2, "type": "Letter"}, ...]`
4. Page ranges are auto-populated with the LLM's boundary detection, including type labels
5. User can review, adjust ranges, edit labels, then click "Start Discovery"

The auto-detect prompt is fully configurable via the Discovery Configuration in View/Edit Configuration (`discovery.auto_split` section).

#### Configuration

```yaml
discovery:
  auto_split:
    model_id: "us.anthropic.claude-opus-4-6-v1:1m"
    temperature: 0.0    # Low temperature for consistent boundary detection
    top_p: 0.1
    max_tokens: ""      # empty = the model's maximum output
    system_prompt: >-
      You are an expert document analyst. Your task is to identify
      distinct document sections within a multi-page document package.
      Return only valid JSON.
    user_prompt: >-
      Analyze this multi-page document package. Identify the page boundaries
      where different document types or sections begin and end...
```

#### API Usage

```python
from idp_common.discovery.classes_discovery import ClassesDiscovery

discovery = ClassesDiscovery(
    input_bucket="my-bucket",
    input_prefix="lending_package.pdf",
    version="my-config-profile"
)

# Auto-detect section boundaries
sections = discovery.auto_detect_sections(
    input_bucket="my-bucket",
    input_prefix="lending_package.pdf"
)
# Returns: [{"start": 1, "end": 2, "type": "Letter"}, {"start": 3, "end": 5, "type": "W2-Form"}, ...]

# Discover a specific page range with class name hint
result = discovery.discovery_classes_with_document(
    input_bucket="my-bucket",
    input_prefix="lending_package.pdf",
    page_range="3-5",
    class_name_hint="W2-Form"
)

# Override the Bedrock model for a single call
# (e.g. swap in Claude Opus without editing base-discovery.yaml or redeploying)
result = discovery.discovery_classes_with_document(
    input_bucket="my-bucket",
    input_prefix="lending_package.pdf",
    page_range="3-5",
    class_name_hint="W2 Form",
    model_id="us.anthropic.claude-opus-4-6-v1",
)
```

> **Model override (issue [#309](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/309)):**
> `auto_detect_sections`, `discovery_classes_with_document`, and
> `discovery_classes_with_document_and_ground_truth` all accept an optional
> `model_id` parameter. When supplied, it replaces the configured discovery
> model (`auto_split.model_id`, `without_ground_truth.model_id`, or
> `with_ground_truth.model_id`) for that call only — behavior is unchanged
> when the parameter is `None`. This is exposed end-to-end through the
> [SDK](./idp-sdk.md#discoveryrun) and the
> [CLI](./idp-cli.md#discover) as `--model-id`.

#### How Page Extraction Works

When a `page_range` is specified for a PDF, the system uses `pypdfium2` to extract only the specified pages into a new sub-PDF before sending to the Bedrock LLM. This means:
- The LLM only sees the relevant pages, improving accuracy
- Each page range job is independent and can run in parallel
- The original document is never modified

### Multi-Document Collection Discovery

While the other discovery methods analyze a single document at a time, **Multi-Document Collection Discovery** discovers document classes from a *collection* of documents using embedding-based clustering. Given a folder of mixed documents (e.g., invoices, W-2s, bank statements), it automatically groups similar documents together and generates a JSON Schema and classification for each group.

> **Requires extra dependencies:** `pip install -e "lib/idp_common_pkg[multi_document_discovery]"` or `make setup` from the project root. This installs scikit-learn, scipy, numpy, strands-agents, and pypdfium2.

> **Minimum 2 documents per class:** Clusters with fewer than 2 documents are filtered as noise. Ensure you provide at least 2 documents for each expected document type.

#### How It Works

```mermaid
graph LR
    A[Document Collection] --> B[Embed]
    B --> C[Cluster]
    C --> D[Analyze]
    D --> E[Reflect]
    E --> F[Discovered Classes + Schemas]
```

1. **Embed** — Each document's first page is rendered to an image and embedded as a vector using Amazon Bedrock (`us.cohere.embed-v4:0` by default; a stack deployed in an EU Region uses `eu.cohere.embed-v4:0` and one in Canada `global.cohere.embed-v4:0`, because the `us.` profile cannot be called from either — see [EU Region Model Support](eu-region-model-support.md))
2. **Cluster** — Embeddings are clustered using KMeans with automatic K selection via silhouette analysis (scikit-learn). Clusters with fewer than `min_cluster_size` (default: 2) documents are filtered as noise.
3. **Analyze** — For each cluster, a Strands agent with Claude (`us.anthropic.claude-sonnet-4-6` by default; `eu.anthropic.claude-sonnet-4-6` in an EU Region) examines sample document images and generates a classification name + JSON Schema definition. The name is reduced to the class-name character set before it is shown in the job's results, put in the reflection prompt or sent to Quick Start, so `Bank Statement` is reported as `Bank-Statement`; the schema's own `$id` is what the profile saves, normalized as described in [Class name normalization](#class-name-normalization)
4. **Reflect** — The agent produces a Markdown reflection report reviewing all discovered classes, their relationships, and potential overlaps

#### Supported File Types

`.pdf`, `.png`, `.jpg`, `.jpeg`, `.tiff`, `.tif`, `.webp`

#### Two Execution Modes

| Mode | Documents Source | Use Case | Entry Point |
|------|-----------------|----------|-------------|
| **Local** | Local filesystem | CLI/SDK development, no AWS infra needed | `run_local_pipeline()` |
| **S3** | Amazon S3 bucket | Lambda/Step Functions, production workloads | `run_full_pipeline()` |

Both modes produce identical `MultiDocDiscoveryResult` output and support the same pipeline steps.

#### Usage — IDP CLI

The simplest way to run multi-document discovery:

```bash
# Discover classes from a directory of documents
idp-cli discover-multidoc --dir /path/to/documents/

# With explicit files
idp-cli discover-multidoc -d invoice1.pdf -d invoice2.pdf -d w2_form.pdf -d w2_form2.pdf

# Save results to a configuration profile
idp-cli discover-multidoc --dir /path/to/documents/ --save-to-config --config-profile v1
```

See [IDP CLI Reference — `discover-multidoc`](idp-cli.md) for all options.

#### Usage — IDP SDK

```python
from idp_sdk import IDPClient

client = IDPClient()
result = client.discovery.run_multi_doc(
    document_dir="/path/to/documents/",
    progress_callback=lambda step, data: print(f"{step}: {data}"),
)

print(f"Status: {result.status}")
print(f"Found {result.total_clusters} clusters from {result.total_documents} documents")

for cls in result.discovered_classes:
    print(f"  {cls.classification} — {cls.document_count} docs")
    if cls.json_schema:
        print(f"    Fields: {list(cls.json_schema.get('properties', {}).keys())}")

print(result.reflection_report)
```

See [IDP SDK Reference — `discovery.run_multi_doc()`](idp-sdk.md) for all parameters.

#### Usage — idp_common Directly

```python
from idp_common.discovery.multi_document_discovery import MultiDocumentDiscovery

discovery = MultiDocumentDiscovery(
    region="us-east-1",
    config={
        "embedding_model_id": "us.cohere.embed-v4:0",
        "analysis_model_id": "us.anthropic.claude-sonnet-4-6",
        "min_cluster_size": 2,
    },
)

# Local pipeline
result = discovery.run_local_pipeline(
    document_dir="/path/to/documents/",
    config_version="v1",  # Optional: configuration profile to save into
)

# Or S3 pipeline
result = discovery.run_full_pipeline(
    bucket="my-bucket",
    prefix="documents/batch-001/",
)
```

See [idp_common API Reference — MultiDocumentDiscovery](idpcommon-api-reference.md#multidocumentdiscovery--multi-document-collection-discovery) for full method-level documentation.

#### Output

The pipeline returns a `MultiDocDiscoveryResult` containing:

| Field | Description |
|-------|-------------|
| `discovered_classes` | List of discovered classes, each with `classification`, `json_schema`, `document_count`, `sample_doc_ids` |
| `reflection_report` | Markdown report analyzing all discovered classes |
| `total_documents` | Total documents processed |
| `num_clusters` | Number of clusters found |
| `num_failed_embeddings` | Documents that failed embedding; they were never clustered |
| `failed_embedding_keys` | The paths or S3 keys of those documents |
| `noise_document_keys` | Documents that were embedded but left in no class, because clustering put them in a cluster smaller than `min_cluster_size` and dropped it as noise. Disjoint from `failed_embedding_keys` |
| `num_noise_documents` | The length of `noise_document_keys` |
| `num_successful_schemas` / `num_failed_schemas` | Schema generation success/failure counts |

A noise document is a sample no discovered class covers. Add another document of the same type to the collection and run discovery again if you need a class for it.

A cluster's agent keeps every document image it views in its conversation, including a second view of the same document, and sends all of them again with each request. Each request is held under the image-size budget that applies to every Amazon Bedrock request the solution sends (25,000,000 bytes of base64-encoded images): when a request is over it, the images sent with that request are re-encoded at lower JPEG quality, then at a smaller size, in a fixed number of steps. If the last step still does not fit, the request is not sent and that cluster fails with an error naming the byte budget. A model with a larger context window does not help, because Bedrock limits a request's size separately from its token count. `max_sample_size` limits how many different documents the agent views, not how often it views one again: lowering it helps when the documents' images are large, and when the error reports many more images than `max_sample_size`, the agent was viewing the same documents repeatedly and running discovery again may succeed.

#### Web UI

The Web UI includes a **Multi-Doc Discovery** tab in the Discovery panel. This tab allows you to:
- Select a directory of documents or upload multiple files
- Monitor pipeline progress with step-by-step status updates
- View discovered classes and their generated schemas

> **Note:** The Web UI multi-doc discovery feature requires the IDP stack to be deployed with the multi-document discovery nested stack enabled.

#### Best For

- **Bulk onboarding**: You have a folder of hundreds of mixed documents and want to automatically discover all document types
- **No prior knowledge**: You don't know what types of documents are in the collection
- **Classification + Schema in one step**: Generates both the document class names and extraction schemas simultaneously
- **Local development**: Run from your workstation with just Bedrock model access — no AWS deployment needed

### Choosing the Right Method

| Factor | Without Ground Truth | With Ground Truth | Multi-Section Package | Multi-Document Collection |
|--------|---------------------|-------------------|-----------------------|--------------------------|
| **Input** | Single document | Single document + ground truth | Single multi-page PDF | Collection of documents |
| **Use Case** | New document exploration | Configuration optimization | Mixed document packages | Bulk class discovery |
| **Accuracy** | Good for structure discovery | Higher for known patterns | Good per-section | Good for clustering |
| **Speed** | Fast, single-pass | Optimized with reference | Parallel per range | Minutes for 100+ docs |
| **Setup Effort** | Minimal | Requires ground truth | Define page ranges | Just point at a folder |
| **Output** | 1 class + schema | 1 class + schema | N classes + schemas | N classes + schemas |
| **Best For** | Unknown document types | Improving existing workflows | Known multi-doc packages | Unknown mixed collections |
| **Extra Deps** | None | None | None | `multi_document_discovery` pip extra |

## Configuration

The Discovery module supports comprehensive configuration through the deployment template and configuration files. All settings can be customized through the web UI's View/Edit Configuration panel or configuration files.

### Model Configuration

**Supported Models:**

Discovery is not covered by the benchmark suite, so the notes below describe the
models rather than rank their discovery quality. Try candidates on your own
documents.

- `us.amazon.nova-lite-v1:0` - Lowest input and output token prices of the models
  listed here (`config_library/pricing.yaml`)
- `us.amazon.nova-pro-v1:0` - The shipped default for discovery with and without
  ground truth (`base-discovery.yaml`)
- `us.anthropic.claude-haiku-4-5-20251001-v1:0`
- `us.anthropic.claude-haiku-5-5` - First Haiku with reasoning effort
- `us.anthropic.claude-sonnet-4-5-20250929-v1:0` - An AWS Health notice puts it
  in legacy with end of life on 2027-04-08
- `us.anthropic.claude-sonnet-4-6` - Active
- `us.anthropic.claude-sonnet-5`
- `us.anthropic.claude-sonnet-5-5` - 1M default context window. **Not available for Multi-Document Discovery
  cluster analysis** — see the note below

> **⚠️ Two Claude models are not available for Multi-Document Discovery cluster
> analysis**, although both work for every other Discovery mode: **Claude Opus
> 5.5** and **Claude Sonnet 5.5**. Cluster analysis
> (`discovery.multi_document.analysis_model_id`) is the one path that asks the agent
> framework for structured output, and the framework retries with a **forced** tool
> call when the model answers in prose instead of calling the tool — which is a
> normal outcome, not an error. Both models reject a forced `toolChoice` with a 400,
> so they would appear to work and then lose one cluster's analysis whenever the
> retry happened to be needed. They are therefore absent from that one picklist, and
> `idp-cli config-validate` rejects a hand-edited config that names either, since a
> config can name a model the picklist does not list. Claude **Sonnet 5**, **Opus 5**
> and **Haiku 5.5** all accept forcing and are offered — the restriction is per model
> id, not per family.

> **⚠️ OpenAI GPT-5.x is NOT supported for Discovery.** Discovery ingests whole
> PDFs as Bedrock `document` content blocks, which the OpenAI Responses API
> (`bedrock-mantle`) cannot accept (text + image only). All `openai.gpt-5.*`
> models (including GPT-5.6 Sol/Terra/Luna) are intentionally absent from the
> discovery model picklists;
> selecting one via a hand-edited config is rejected by `idp-cli config-validate`
> and raises at runtime. Use a Claude or Nova model for Discovery. See
> [OpenAI GPT-5.x Models](openai-models.md).

> **⚠️ xAI Grok is NOT supported for Discovery either.** Grok 4.6
> (`us.xai.grok-4.6`, `global.xai.grok-4.6`) reaches the Converse API and works
> for extraction, but it rejects `document` content blocks outright — *"This
> model doesn't support documents"* — because its input modalities are text and
> image only. Both Grok IDs are absent from the discovery model picklists, and
> selecting one via a hand-edited config is rejected by config validation at save
> time. Note this does **not** limit Grok for agentic extraction, which it fully
> supports. See [xAI Grok Models](grok-models.md).

> **⚠️ OpenAI GPT-6 Astra is NOT supported for Discovery either.** Astra
> (`us.openai.gpt-6-astra`, `global.openai.gpt-6-astra`) reaches the Converse API
> and is fully supported for extraction — including agentic extraction — but it
> rejects `document` content blocks: *"This model doesn't support the document
> field for user messages"*. Its input modalities are text and image only. Both
> Astra IDs are absent from the discovery model picklists, and selecting one via a
> hand-edited config is rejected by config validation at save time. See
> [OpenAI Models](openai-models.md#gpt-6-astra-converse).

**Model Parameters:**
```yaml
discovery:
  without_ground_truth:
    model_id: "us.amazon.nova-pro-v1:0"
    temperature: 0.0        # Creativity level (0.0-1.0)
    top_p: 0.1             # Nucleus sampling (0.0-1.0)
    max_tokens: ""         # Maximum response length; empty = the model's maximum
```

**Parameter Guidelines:**
- **Temperature**: Use 1.0 for creative structure discovery, 0.0 for consistent results
- **Top P**: Lower values (0.1) for focused analysis, higher for diverse interpretations
- **Max Tokens**: leave empty (the default), which requests the model's maximum output; set a number only to cap the response below that

### Prompt Customization

**System Prompt Configuration:**
```yaml
discovery:
  without_ground_truth:
    system_prompt: >-
      You are an expert in processing forms. Extracting data from images and documents. 
      Analyze forms line by line to identify field names, data types, and organizational 
      structure. Focus on creating comprehensive blueprints for document processing 
      without extracting actual values.
```

**User Prompt Configuration:**
```yaml
discovery:
  without_ground_truth:
    user_prompt: >-
      This image contains forms data. Analyze the form line by line.
      Image may contains multiple pages, process all the pages. 
      Form may contain multiple name value pair in one line. 
      Extract all the names in the form including the name value pair which doesn't have value. 
      Organize them into groups, extract field_name, data_type and field description.
      Field_name should be less than 60 characters, should not have space use '-' instead of space.
      field_description is a brief description of the field and the location of the field 
      like box number or line number in the form and section of the form.
      Field_name should be unique within the group.
      Add two fields document_class and document_description. 
      For document_class generate a short name based on the document content like W4, I-9, Paystub. 
      For document_description generate a description about the document in less than 50 words. 
      Group the fields based on the section they are grouped in the form. 
      Group should have attributeType as "group".
      If the group repeats, add an additional field groupType and set the value as "Table".
      Do not extract the values.
      Return the extracted data in JSON format.
```

**Ground Truth Prompt Features:**
- **Placeholder Support**: Use `{ground_truth_json}` for dynamic ground truth injection
- **Reference Integration**: Automatically includes ground truth data in analysis context
- **Consistency Enforcement**: Ensures field names and types match reference patterns

### Output Format Configuration

**Sample JSON Structure:**
```yaml
discovery:
  output_format:
    sample_json: >-
      {
        "document_class": "Form-1040",
        "document_description": "Brief summary of the document",
        "groups": [
          {
            "name": "PersonalInformation",
            "description": "Personal information of Tax payer",
            "attributeType": "group",
            "groupType": "normal",
            "groupAttributes": [
              {
                "name": "FirstName",
                "dataType": "string",
                "description": "First Name of Taxpayer"
              },
              {
                "name": "Age",
                "dataType": "number",
                "description": "Age of Taxpayer"
              }
            ]
          }
        ]
      }
```

**Field Types Supported:**
- `string` - Text fields, names, addresses
- `number` - Numeric values, amounts, quantities
- `date` - Date fields in various formats
- `boolean` - Yes/no, checkbox fields
- `array` - Lists or repeated elements

**Group Types:**
- `normal` - Standard field groupings
- `List` - Repeating tabular data structures

### Configuration Management

**Schema Definition:**

The Discovery configuration is defined in the CloudFormation template with comprehensive UI schema support:

```yaml
UpdateSchemaConfigG2:
  Type: AWS::CloudFormation::CustomResource
  Properties:
    ServiceToken: !Ref UpdateConfigurationFunctionArn
    Schema:
      type: object
      properties:
        discovery:
          order: 5
          type: object
          sectionLabel: Discovery Configuration
          description: Configuration for document class discovery functionality
          properties:
            without_ground_truth:
              order: 0
              type: object
              sectionLabel: Discovery Without Ground Truth
              # ... detailed field definitions
```

**UI Integration Features:**
- **Dropdown Model Selection**: Predefined list of supported Bedrock models
- **Range Validation**: Temperature, top_p with proper min/max values
- **Textarea Prompts**: Multi-line editing for system and user prompts
- **Real-time Validation**: Immediate feedback on configuration changes
- **Help Text**: Contextual descriptions for each configuration option

**Default Settings:**
```yaml
discovery:
  without_ground_truth:
    model_id: "us.amazon.nova-pro-v1:0"
    temperature: 0.0
    top_p: 0.1
    max_tokens: ""    # empty = the model's maximum output
    system_prompt: "You are an expert in processing forms..."
    user_prompt: "This image contains forms data..."
  with_ground_truth:
    model_id: "us.amazon.nova-pro-v1:0"
    temperature: 0.0
    top_p: 0.1
    max_tokens: ""    # empty = the model's maximum output
    system_prompt: "You are an expert in processing forms..."
    user_prompt: "This image contains unstructured data..."
  output_format:
    sample_json: "{...}"
```

**Configuration Loading Priority:**
1. Custom configuration from DynamoDB (if available)
2. Mode-specific system defaults (`pattern-1.yaml` for Blueprint mode, `pattern-2.yaml` for Pipeline mode)
3. Built-in default configuration
4. Environment variable fallbacks

**Customization Options:**

- **Model Selection**: Choose models based on document complexity and processing requirements. Balance accuracy vs. cost vs. speed. Consider context window limits for large documents.
- **Prompt Engineering**: Customize system prompts for domain-specific terminology. Adjust user prompts for specific document layouts. Include examples or constraints in prompts.
- **Parameter Tuning**: Adjust temperature for consistency vs. creativity. Modify top_p for focused vs. diverse analysis. Set appropriate max_tokens for document complexity.
- **Output Customization**: Define custom field naming conventions. Specify required field types and formats. Configure grouping and organizational patterns.

## Using the Discovery Module

### Web UI Interface

![Single Document Discovery form: configuration profile, save mode and document file](../images/discovery-single-document.png)

**Accessing Discovery:**
1. Navigate to the main application dashboard
2. Click on the "Discovery" tab or panel
3. Select a **Configuration Profile** to save discovered classes to, or, as an
   Admin, click **Create profile** to create one on the fly (the new profile
   inherits its settings and existing document classes from a chosen source
   profile). An Author is offered only the profiles they may write: `default` and
   stack-managed profiles can be changed by an Admin only, and only an Admin
   creates a profile, so when no other profile exists the panel says so and an
   Admin has to create one first
4. Choose a **Save mode**:
   - **Add to existing schema** (default) — keeps the profile's existing document
     classes and adds/updates the discovered ones. A discovered class with the
     same name has its **properties** replaced by what discovery found, while
     the class-level settings you configured on it (extraction model, prompts,
     confidence thresholds, classification regexes, multi-instance, few-shot
     examples) are **preserved** — see
     [Re-discovering a class you have configured](#re-discovering-a-class-you-have-configured)
   - **Replace existing schema** — removes all existing document classes in the
     selected profile first, then saves only the newly discovered ones. For
     multi-section discovery, the schema is cleared once before the batch runs,
     so all sections in the run are rebuilt into a clean schema. A confirmation
     warning is shown while Replace is selected. Replace is refused on the
     **active** profile, because documents arriving during the run would be
     classified against an empty class list; use Add, or discover into another
     profile and activate it afterwards.
5. Upload a document file (PDF, PNG, JPG, TIFF)
6. For PDFs, choose a **Discovery Mode**:
   - **Single Section Document** — discovers one class from the whole document; optionally upload a ground truth JSON file
   - **Multi-Section Package** — define page ranges (manually or via ✨ Auto-detect) to discover multiple classes
7. Click **"Start Discovery"** (or "Start Discovery (N sections)" for multi-section)
8. Monitor progress in real-time in the Discovery Jobs table below

Several discovery jobs can save into one profile at once, for example one per
uploaded document or one per cluster of a multi-document run. They save one at a
time: each holds the profile's discovery save lease while it writes, and a job
that waits more than a minute for it fails and can be run again. See the
[discovery module README](../lib/idp_common_pkg/idp_common/discovery/README.md#discovery-saves-into-one-profile-run-one-at-a-time).

> **Note:** "Save mode" and "Create profile" apply to Single Document,
> Multiple Documents (multi-doc clustering), and Policy Discovery alike. In
> Replace mode, class discovery clears the profile's `classes` list while Policy
> Discovery clears its `policy_classes` list.

**Which profiles you can use.** Discovery holds the profile you choose to your
configuration-profile scope (`allowedConfigVersions`), as the Configuration page
does: the picker lists only the profiles in your scope, and the server refuses any
other. A discovery job must name the profile it saves into; it is never saved into
whichever profile happens to be active. See [RBAC](rbac.md#scope-enforcement-points).

**What discovery saves.** Everything a model writes into a discovered class or rule
— descriptions, titles, `examples`, `enum` and `default` values, prompts, and any
other text — and the multi-document reflection report are kept to plain text before
they are saved or shown: URLs, markdown images and HTML are removed (a markdown link
keeps its text), and lengths are capped — 1,000 characters for a description, 4,000
for a prompt, 200 for other values and 10 example values per field. String values of `$schema`,
`$id`, `$ref`, `type`, `format`, `pattern` and `-regex` keys are machine syntax, and
the field names in `required` must keep matching the properties, so those are saved
as discovered. Classes you wrote yourself are not changed. Multi-document
discovery's agent views only documents in the cluster it is analysing, and at most
the configured `max_sample_size` of them, and for a user with a configuration-profile
scope it reads only the discovery bucket or an Input-bucket prefix that a
configuration prefix mapping places inside that scope.

**Monitoring Progress:**
- Progress messages refreshed by 10-second polling (e.g., "Analyzing document structure with AI...", "Saving to configuration..."); GraphQL subscriptions are not used
- Live elapsed time counter for active jobs
- Discovered document class name shown as a green badge on success (e.g., `W4-Form`)
- Failure root cause displayed in expandable error details with user-friendly messages
- Search/filter bar to find jobs by document name, config profile, status, or class name
- Time range selector (Last hour, 24 hours, 2 days, 7 days, All time)
- Pagination with configurable page size
- Resizable columns and column visibility preferences (settings gear icon)
- Multi-select with delete capability to clean up old jobs

**Reviewing Results:**
- Discovered class name prominently displayed as a badge in the Result column
- Config Profile hyperlinked to the configuration editor
- Original document filename displayed (timestamp prefix stripped)
- Duration column showing total processing time
- Export options for configuration integration
- Comparison with existing configurations

### API Integration

These are the operations the UI sends to `POST /op/{field}`. The names and
argument shapes come from the retained schema contract in
`nested/api-resolvers/src/api/schema.graphql`.

**Starting a single-document job.** There is no separate "start" mutation —
`uploadDiscoveryDocument` mints the presigned upload URL *and* creates the
tracking row, unless you pass `skipJobCreation`:

```graphql
mutation UploadDiscoveryDocument($fileName: String!, $discoveryType: String, $version: String) {
  uploadDiscoveryDocument(
    fileName: $fileName
    discoveryType: $discoveryType
    version: $version
  ) {
    presignedUrl
    objectKey
  }
}
```

**Starting a multi-document job:**

```graphql
mutation StartMultiDocDiscovery($s3Bucket: String!, $s3Prefix: String!, $configVersion: String) {
  startMultiDocDiscovery(
    s3Bucket: $s3Bucket
    s3Prefix: $s3Prefix
    configVersion: $configVersion
  ) {
    jobId
    status
  }
}
```

Upload the archive for that job with `uploadMultiDocDiscoveryZip`.

**Reading job status.** `listDiscoveryJobs` is the only read path; there is no
`getDiscoveryJob`. Poll it and filter client-side for the job id, which is what
`DiscoveryJobDetails.tsx` does:

```graphql
query ListDiscoveryJobs {
  listDiscoveryJobs {
    DiscoveryJobs {
      jobId
      status
      statusMessage
      discoveredClassName
    }
  }
}
```

`deleteDiscoveryJob` removes a job. `updateDiscoveryJobStatus` is the
backend-only status writer — it is `@aws_iam` and the dispatcher's manifest
marks it IAM-only, so a signed-in user cannot call it.

All of the above require the **Admin** or **Author** group.

GraphQL subscriptions are not used. `onDiscoveryJobStatusChange` is still
declared in the schema, but no GraphQL service evaluates it and it has no entry
in the dispatcher's RBAC manifest, so it is a schema-only vestige rather than a
transport.

**Direct API Usage:**
```python
from idp_common.discovery.classes_discovery import ClassesDiscovery

# Initialize with configuration
discovery = ClassesDiscovery(
    input_bucket="my-documents",
    input_prefix="sample-form.pdf",
    config=my_discovery_config,
    region="us-west-2"
)

# Run discovery without ground truth
result = discovery.discovery_classes_with_document(
    input_bucket="my-documents",
    input_prefix="sample-form.pdf"
)

# Run discovery with ground truth
result = discovery.discovery_classes_with_document_and_ground_truth(
    input_bucket="my-documents",
    input_prefix="sample-form.pdf",
    ground_truth_key="ground-truth.json"
)
```

### Processing Results

**Result Structure:**
```json
{
  "status": "SUCCESS",
  "jobId": "discovery-job-12345",
  "message": "Discovery completed successfully",
  "configuration": {
    "document_class": "W4Form",
    "document_description": "Employee withholding certificate",
    "groups": [...],
    "metadata": {
      "processing_time": "45.2s",
      "model_used": "us.amazon.nova-pro-v1:0",
      "confidence_score": 0.92
    }
  }
}
```

**Integration Options:**
- **Direct Configuration Update**: Automatically update existing configuration
- **Export for Review**: Download configuration for manual review and editing
- **Merge with Existing**: Combine with current document class definitions
- **Create New Class**: Add as new document type to existing configuration

### Samples that hold several records of one class

Discovery is the one stage that sees the pages while authoring the schema, so it
is also asked — in the same model call, as diagnostic metadata that is stripped
before the schema is validated — how many separate, complete records (instances) of
the discovered class the sample contains. The question is the one the extraction
[multi-instance detection probe](extraction-and-confidence.md#multi-instance-sections-x-aws-idp-multi-instance)
uses ("count complete documents, not pages, sections or repeated headers"), so the
two signals agree.

When the answer is two or more, the job carries a **suggestion**, never a config
write:

- **Job details page** (single-document discovery): *"This sample appears to
  contain N 'X' records"* with an **Enable several records per section** action.
  Clicking it sets `x-aws-idp-multi-instance: true` on that class in the job's
  configuration profile (clearing any `x-aws-idp-instance-array` designation) and
  reminds you that committed evaluation baselines for the class then need
  `scripts/migrate_multi_instance_baselines.py`. If the class already has the flag
  (a re-run keeps it), the panel says so instead.
- **Jobs table**: a blue *"N records in sample"* badge next to the class name.
- **API / SDK**: the job's `multiInstanceHint` field, a JSON string
  `{"instance_count", "class_name", "already_multi_instance", "message"}`; the
  `ClassesDiscovery` result dict carries the same object as `multi_instance_hint`
  (`None` for one record).

Why suggest rather than set: enabling the flag changes the shape of every result
for the class (`{"instances": [...]}`), which invalidates baselines and downstream
consumers, and one sample cannot tell "this class is multi-record" from "this
packet should have been split into several sections" — those want different fixes
(`x-aws-idp-multi-instance` versus classification section splitting), and only
you know which. Not setting it costs nothing until a multi-record document
arrives, and the extraction-time detection probe is there to catch that.

Measured once, on the shipped `samples/paystub_multi_instance.pdf` (three
records) and `samples/bank-statement-multipage.pdf` (one document, several pages)
with the default discovery model: the count was
right in every run (3 in four of four runs, 1 in one of one), and the key never
reached the saved schema. Three control runs without the question produced the
same 12 properties each time, while three runs with it produced 12, 11 and 12
with some property-name variance — too few runs to call an effect, but if you see
schema drift on a re-run, that is the first thing to suspect.

### Class name normalization

A document class id (`$id` / `x-aws-idp-document-type`) is not only a label: it
is composed into names in downstream AWS APIs. The strictest consumer is Bedrock
Data Automation, whose `CreateBlueprint` requires the blueprint name to match
`[a-zA-Z0-9-_]+` — and the accelerator builds that name as
`{stack}-{class_id}-{suffix}`. A class id containing a space therefore fails the
API call outright rather than degrading.

Discovery's prompts ask the model for a name in that character set, but a prompt
is guidance, not a guarantee. Discovery therefore normalizes the id before
saving it:

| Discovered id | Saved as |
|---|---|
| `Task cards` | `Task-cards` |
| `Blank page` | `Blank-page` |
| `Invoice (Final)` | `Invoice-Final` |
| `Bank_Statement` | `Bank_Statement` (unchanged) |
| `W2-Form` | `W2-Form` (unchanged) |

Notes:

- **Letters, digits, hyphens and underscores are preserved as-is.** An id that
  already works is never rewritten, so no BDA blueprint (or anything else keyed
  on the class name) is orphaned by a rename.
- **The original text is kept** in the class `description` when the class has no
  description of its own, so the human-readable name is not lost.
- **A profile saved before normalization is repaired in place.** If the config
  already holds the un-normalized spelling of a class (`Task cards`),
  re-discovering that document replaces that entry rather than adding
  `Task-cards` beside it — two classes sharing a normalized id would also share
  a BDA blueprint name prefix. Classes you are not re-discovering are never
  renamed, including two curated classes that happen to normalize to the same
  id.
- **An id with nothing usable in it** (e.g. `???`) is left unchanged and logged
  as a warning — inventing a name would present a fabricated class as if the
  model had produced it. Rename it in the Schema Builder before using features
  that derive resource names from the class id.
- The Web UI's Schema Builder enforces the same character set when you author or
  edit a class by hand.
- **Multi-document discovery's type name** for each cluster (the `classification`
  in the job's results) follows the same character rule, with three differences:
  URLs and markup are removed first rather than turned into hyphens, it is cut to
  64 characters, and a name with nothing usable in it is reported as
  `Cluster_<n>`. It is a label for the results, the reflection report, Quick
  Start and the per-class schema file names `idp-cli discover-multidoc --output` writes, not
  the saved class id, whose length is not bounded.

### Re-discovering a class you have configured

Running Discovery again on a document class that already exists in the target
configuration profile **updates the class's properties and keeps its class-level
settings**. Discovery owns what it produces — the property list, and the class id
when there was none. Everything else you configured on that class in the Schema
Designer or in YAML is carried forward:

| Setting | Kept across re-discovery |
|---|---|
| `x-aws-idp-extraction-model`, `-extraction-escalation-model` | ✅ |
| `x-aws-idp-extraction-system-prompt`, `-extraction-task-prompt` | ✅ |
| `x-aws-idp-confidence-threshold`, `-confidence-escalation-model` | ✅ |
| `x-aws-idp-document-name-regex`, `-document-page-content-regex` | ✅ |
| `x-aws-idp-page-types` (class-level) | ✅ |
| `x-aws-idp-exclude-from-processing`, `-exclusion-reason` | ✅ |
| `x-aws-idp-examples` (few-shot) | ✅ |
| `x-aws-idp-multi-instance` | ✅ |
| `x-aws-idp-instance-array` | ✅ **only if** the named array property is still in the new schema (see below) |
| `properties` (the fields and their descriptions) | ❌ — replaced by what discovery found |
| `description` | ❌ — discovery is asked for one, so its text replaces yours (logged) |
| `required`, `$defs` | ❌ — they describe the old properties, so they are dropped with them |
| Per-**property** `x-aws-idp-evaluation-method` / `-evaluation-threshold` | ❌ — replaced with the property |
| Per-**property** `x-aws-idp-source-page-types` | ❌ — replaced with the property |

The rule is "preserve anything discovery did not produce", so a class-level
setting added in a future release is covered without changing this list. If
discovery does replace a setting, it is logged at write time (a `WARNING` naming
the key) rather than only becoming visible in the next document processed.

Three consequences worth knowing:

- **Per-attribute** settings are not preserved — evaluation method/threshold, and
  the `x-aws-idp-source-page-types` that drives BLANK-vs-MISSING page handling.
  A re-discovered attribute can legitimately come back with a different type, and
  a stale evaluation method on it can score worse than none. Re-apply these after
  a re-discovery, or use **Replace existing schema** deliberately.
- **`x-aws-idp-instance-array` is dropped if its property is gone.** It names a
  top-level array property, and a configuration naming a property that does not
  exist is rejected outright — keeping it would fail the whole save rather than
  lose one setting. The drop is logged; re-declare it on the new schema if the
  class still holds several records per section.
- Normalizing a class id (`Task cards` → `Task-cards`) carries the old entry's
  settings across the rename, so repairing an id does not reset the class. If two
  spellings normalize to the same id, the settings come from one of them (chosen
  deterministically) and the other is named in a warning.

Use **Replace existing schema** when you *want* a clean rebuild — it removes the
profile's document classes first, so nothing is carried forward.

## BDA Integration

When running in **Blueprint mode** (`use_aws_blueprints: true`), discovery provides additional automation for BDA blueprint management. This section covers BDA-specific features that are not active in Pipeline mode. It describes Bedrock Data Automation, the default `blueprint_service`; for a profile that runs Blueprint mode on Amazon Textract Insights, see [Amazon Textract Insights](./textract-insights.md), including which of these features it does not support.

### Automated Blueprint Creation

When discovery completes in Blueprint mode, the system automatically:

1. **Analyzes Discovery Results**: Processes the discovery output
2. **Converts to BDA Schema**: Transforms field definitions to BDA-compatible format
3. **Creates/Updates Blueprints**: Manages blueprint lifecycle in the BDA project
4. **Versions Blueprints**: Automatically creates new versions when changes are detected
5. **Integrates with Project**: Ensures blueprints are available for document processing

**Blueprint Naming Convention:**
```
{StackName}-{DocumentClass}-{UniqueId}
Example: IDP-W4Form-a1b2c3d4
```

**BDA Blueprint Automation Flow:**
```mermaid
graph TD
    A[View/Edit Configuration UI] --> B[Save Changes]
    B --> C[Configuration Update Event]
    C --> D[BDA Discovery Lambda — Blueprint Service]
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
# Example of intelligent update detection
if blueprint_exists:
    if self._check_for_updates(custom_class, existing_blueprint):
        # Update existing blueprint
        self.blueprint_creator.update_blueprint(
            blueprint_arn=blueprint_arn,
            stage="LIVE",
            schema=json.dumps(blueprint_schema)
        )
        # Create new version
        self.blueprint_creator.create_blueprint_version(
            blueprint_arn=blueprint_arn,
            project_arn=self.dataAutomationProjectArn
        )
    else:
        logger.info("No updates needed - blueprint unchanged")
```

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
- Blueprints are automatically associated with the configured BDA project
- Project ARN is specified during stack deployment
- Multiple document classes can share the same BDA project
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

## Best Practices

### Document Selection

**Choose Representative Samples:**
- Select documents that represent typical variations
- Include both simple and complex examples
- Ensure all important sections are represented
- Use high-quality, clear document images

**Document Quality Guidelines:**
- **Resolution**: Minimum 150 DPI for text clarity
- **Format**: PDF preferred, high-quality images acceptable
- **Completeness**: Include all pages of multi-page documents
- **Legibility**: Ensure text is readable and not corrupted

**Sample Size Recommendations:**
- **Single Document**: Good for initial exploration
- **2-3 Documents**: Better for understanding variations
- **5+ Documents**: Optimal for comprehensive analysis
- **Different Layouts**: Include various form versions if available

### Ground Truth Preparation

**JSON Format Requirements:**
```json
{
  "document_class": "FormName",
  "field_name_1": "expected_value_1",
  "field_name_2": "expected_value_2",
  "nested_object": {
    "sub_field": "sub_value"
  },
  "array_field": ["item1", "item2"]
}
```

**Best Practices:**
- **Field Names**: Use descriptive, consistent naming conventions
- **Data Types**: Include examples of all expected data types
- **Completeness**: Cover all important fields in the document
- **Accuracy**: Ensure ground truth data is correct and validated
- **Structure**: Reflect the logical organization of document fields

**Ground Truth Sources:**
- Existing database schemas or data models
- Manual annotation of sample documents
- Previous extraction results (validated)
- Domain expert knowledge and requirements

### Configuration Tuning

**Model Selection Guidelines:**
- **Nova Pro** is the shipped default. Discovery model quality has not been
  benchmarked, so if the default's output is not good enough for your documents,
  compare it against a larger model (a Claude Sonnet, for example) on a few
  representative samples.

**Parameter Optimization:**
```yaml
# For consistent, structured output
discovery:
  without_ground_truth:
    temperature: 0.0    # Low creativity
    top_p: 0.1         # Focused sampling
    
# For creative structure discovery
discovery:
  without_ground_truth:
    temperature: 1.0    # High creativity
    top_p: 0.3         # Diverse sampling
```

**Prompt Engineering Tips:**
- **Be Specific**: Clearly define expected field types and formats
- **Include Examples**: Show desired output structure in prompts
- **Set Constraints**: Specify field naming conventions and limitations
- **Domain Context**: Include relevant domain knowledge and terminology

**Iterative Improvement:**
1. Start with default configuration
2. Run discovery on sample documents
3. Review and validate results
4. Adjust prompts and parameters based on findings
5. Re-run discovery to validate improvements
6. Repeat until satisfactory results are achieved

## Troubleshooting

### Common Issues

**Issue: Discovery Job Fails to Start**
```
Symptoms: Job status remains "PENDING" or shows "FAILED" immediately
Causes: 
- Invalid document format or corrupted file
- Insufficient permissions for S3 access
- Missing or invalid configuration

Solutions:
- Verify document is valid PDF or supported image format
- Check S3 bucket permissions and access policies
- Validate configuration syntax and required fields
- Review CloudWatch logs for specific error messages
```

**Issue: BDA Blueprint Creation Fails (Blueprint mode only)**
```
Symptoms: Discovery completes but BDA blueprints are not created/updated
Causes:
- Missing BDA permissions
- Invalid BDA project ARN
- Schema conversion errors
- BDA service throttling

Solutions:
- Verify BDA permissions in IAM role
- Check the BDA project ARN on the configuration profile. It is not a stack
  parameter: it is stored on the configuration record in the Configuration
  table, as the BdaProjectArn attribute alongside BdaSyncStatus and
  BdaLastSyncedAt. Read it in the UI under Configuration -> View/Edit Config,
  where the BDA Project Status banner shows the linked project and flags
  "Sync Required" when the blueprints have drifted
- Review the Sync BDA/IDP Resolver and Blueprint Optimization Function logs
- Implement retry logic for throttling
- Validate generated schema format
```

**Issue: Configuration Events Not Processing**
```
Symptoms: Discovery completes but configuration updates don't occur
Causes:
- SQS queue configuration issues
- Lambda function errors
- Event routing problems
- Permission issues

Solutions:
- Check SQS queue visibility and permissions
- Review Lambda function logs
- Verify event source mappings
- Validate IAM permissions for event processing
```

**Issue: Poor Field Detection Quality**
```
Symptoms: Missing fields, incorrect field types, poor grouping
Causes:
- Document quality issues (low resolution, poor scan)
- Inappropriate model selection for document complexity
- Generic prompts not suited for document type

Solutions:
- Use higher resolution documents (minimum 150 DPI)
- Try different models (Claude Sonnet 4.6 for complex documents)
- Customize prompts with domain-specific terminology
- Provide ground truth data for better guidance
```

**Issue: Inconsistent Results Between Runs**
```
Symptoms: Different field structures on repeated analysis
Causes:
- High temperature setting causing creative variation
- Ambiguous document structure or layout
- Insufficient prompt constraints

Solutions:
- Reduce temperature to 0.0 for consistent results
- Add more specific constraints in user prompts
- Use ground truth data to establish expected patterns
- Include examples in prompts for guidance
```

**Issue: Timeout or Performance Problems**
```
Symptoms: Jobs taking too long or timing out
Causes:
- Large documents exceeding processing limits
- Complex layouts requiring extensive analysis
- Model capacity or throttling issues

Solutions:
- Split large documents into smaller sections
- Try a smaller model, such as Nova Lite, for initial analysis (discovery latency is not benchmarked, so compare on your own document)
- Implement retry logic with exponential backoff
- Consider preprocessing to simplify document structure
```

### Error Handling

**Configuration Validation:**
```python
def validate_discovery_config(config):
    """Validate discovery configuration before processing."""
    required_fields = ['model_id', 'system_prompt', 'user_prompt']
    
    for scenario in ['without_ground_truth', 'with_ground_truth']:
        scenario_config = config.get('discovery', {}).get(scenario, {})
        for field in required_fields:
            if not scenario_config.get(field):
                raise ValueError(f"Missing required field: {field} in {scenario}")
    
    # Validate model ID
    supported_models = [
        'us.amazon.nova-lite-v1:0',
        'us.amazon.nova-pro-v1:0',
        # ... other supported models
    ]
    
    model_id = scenario_config.get('model_id')
    if model_id not in supported_models:
        raise ValueError(f"Unsupported model: {model_id}")
```

**Graceful Degradation:**
```python
def discovery_with_fallback(discovery_service, document_key, ground_truth_key=None):
    """Attempt discovery with fallback strategies."""
    try:
        # Try with ground truth if available
        if ground_truth_key:
            return discovery_service.discovery_classes_with_document_and_ground_truth(
                input_bucket, document_key, ground_truth_key
            )
        else:
            return discovery_service.discovery_classes_with_document(
                input_bucket, document_key
            )
    except Exception as e:
        logger.warning(f"Discovery failed with error: {e}")
        
        # Fallback to simpler model or configuration
        fallback_config = get_fallback_config()
        fallback_service = ClassesDiscovery(
            input_bucket=input_bucket,
            input_prefix=document_key,
            config=fallback_config
        )
        
        return fallback_service.discovery_classes_with_document(
            input_bucket, document_key
        )
```

## Limitations

### Known Limitations

**Configuration Table:**
- Discovery feature stores all custom classes as an array in Configuration table with "custom" key.
- DynamoDB limits an item to 400 KB, so configuration data is gzip-compressed before it is stored. `lib/idp_common_pkg/tests/unit/config/test_compression_matrix.py` asserts that synthetic configurations of at least 500 classes fit within that limit at 10, 20 and 30 fields per class, and its sweep currently reaches its 3,000-class ceiling at each without exceeding it. Its classes are highly repetitive, so a real configuration compresses less; check the size of yours if it holds hundreds of classes.

**Discovery Output Format:**
- Output format is configured via View/Edit Configuration. JSON format should follow custom classes format.  
- Output in any other format will result in failure.

**Production Usage:**
- We recommend not to use the Discovery module in production. This is to reduce the risk of any hallucination during the document discovery. 
- We recommend using the Discovery module in your lower environment to discover and construct the configurations. Export the tested configuration to production deployment.


The Discovery module provides a powerful foundation for understanding and processing new document types. By following these guidelines and best practices, you can effectively leverage the module to bootstrap document processing workflows and continuously improve their accuracy and coverage.
