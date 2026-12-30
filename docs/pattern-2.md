---
title: "Pipeline Mode: Bedrock Classification and Extraction"
description: "Textract + Bedrock classification and extraction"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Pipeline Mode: Bedrock Classification and Extraction

Pipeline mode is the processing mode of the unified pattern selected by
`use_aws_blueprints: false`, which is the default. It processes a document as a sequence
of steps you configure: OCR, then classification and extraction with Amazon Bedrock
(Nova or Claude models), with per-field confidence as an output of extraction, followed
by the shared tail that both modes run (see
[State Machine Workflow](#state-machine-workflow)). Before the unified pattern it was
deployed as its own pattern stack, Pattern 2. The other processing mode is
[Blueprint mode](./pattern-1.md).

For the current architecture diagram, see the unified architecture in [architecture.md](./architecture.md).

## Choosing settings in pipeline mode

Each step is configured in the configuration profile, not with stack parameters, and
each has one page that documents it in full:

| Step | What you choose | Where it is documented |
|---|---|---|
| OCR | The OCR backend, the DPI, image resizing and preprocessing | [Bedrock OCR Feature](#bedrock-ocr-feature) and [OCR Configuration](#ocr-configuration) on this page |
| Classification | The strategy (`combined` or `split_then_classify`) and the granularity (`page` or `packet`) | [Classification: choosing granularity, modality and strategy](./classification.md#choosing-granularity-modality-and-strategy) |
| Few-shot examples | Whether classes carry example documents (`x-aws-idp-examples`) | [Few-Shot Examples](./few-shot-examples.md) |
| Extraction | Simple or Advanced (agentic) extraction, and the class attributes and prompts | [Extraction & Confidence: choosing a configuration](./extraction-and-confidence.md#0-choosing-a-configuration-start-here) |
| Confidence | The confidence mode (`off`, `separate` or `integrated`) | [The three confidence modes](./extraction-and-confidence.md#the-three-confidence-modes) |
| Human review | Whether the Review Routing switch holds documents for review | [Human-in-the-Loop (HITL)](#human-in-the-loop-hitl) below, and the [Human-in-the-Loop Review Guide](./human-review.md) |

### For large documents, prefer Advanced (agentic) extraction

For sections that can hold more than about 400 list rows, and for very large
documents, prefer **Advanced (agentic) extraction** — it shards both extraction and
confidence assessment. On the v0.6.16 benchmark, at the study's control extraction
model, it returned every row with every row confidence-scored at every size from 25
to 3,200 rows, where Simple mode left 8–77% of rows unscored at 1,200–1,600 rows
across three runs per size; at the shipped default model, Simple mode returned part of
an 800-row list on 7 of 13 runs and Advanced mode all of it on 6 of 6. With Textract
`TABLES` OCR Advanced mode was also the cheaper mode from 100 rows upward
([config-guidance §3](./benchmarking/config-guidance.md#3-scaling-limits-by-document-size),
[§5.5](./benchmarking/config-guidance.md#55-recommendations-by-document-profile)).
On real-world forms Simple mode was as accurate at less than half the cost
([§2c](./benchmarking/config-guidance.md#2c-real-corpus-accuracy-realkie-fcc-verified-omniai-ocr-benchmark)).

## Architecture Overview

The workflow consists of three main processing steps with an optional assessment step:
1. OCR processing using Amazon Textract
2. Document classification using Amazon Bedrock. `classification.strategy`
   chooses between two strategies, and the page-reading call then works at one of
   two granularities:
   - `combined` (*Split and classify together (one call)* in the configuration
     editor): one call returns a
     page's or packet's section boundaries and classes together
   - `split_then_classify`: boundaries first, with no class vocabulary in the prompt, then
     one call per detected section to classify it
   - Within either, `granularity: page` makes one call per page and
     `granularity: packet` one call per packet or window of `window_pages` pages
3. Field extraction using Claude via Amazon Bedrock
4. **Assessment** (optional): Confidence evaluation of extraction results using LLMs

### State Machine Workflow

The Step Functions state machine (`workflow.asl.json`) orchestrates the following flow:

```
OCRStep → ClassificationStep → ProcessSections (Map: extraction and assessment per section) → Pipeline_AssembleDocumentStep → shared tail
```

The shared tail is the same in both modes: policy rule validation, `RoutingStep`
(Review Routing), summarization and evaluation. A run does not have to start at
`OCRStep`: a reprocess can start at classification, extraction, assessment or a step of
the shared tail, and the workflow's first state, `CheckRunPlan`, sends the run there
(see [Reprocessing](./document-versions.md#reprocessing)).

Each step includes comprehensive retry logic for handling transient errors:
- Initial retry after 2 seconds
- Exponential backoff with rate of 2
- Maximum of 8-10 retry attempts depending on the step

### Lambda Functions

#### OCR Function
- **Purpose**: Converts input documents to page images and text with the OCR backend the configuration selects
- **Key Features**:
  - Supports five `ocr.backend` values: Amazon Textract (`textract`, the default),
    Amazon Bedrock LLMs (`bedrock`), Amazon Bedrock Data Automation (`bda`),
    [Amazon Textract Insights](./textract-insights.md#as-an-ocr-backend-in-pipeline-mode)
    (`textract-insights`), and image-only (`none`). The values and what each does
    are listed in [Bedrock OCR Configuration](./idp-configuration-best-practices.md#bedrock-ocr-configuration)
  - Concurrent page processing with ThreadPoolExecutor
  - **Configurable Image Processing**: Enhanced image resizing with aspect-ratio preservation
  - **Configurable DPI**: Adjustable DPI for PDF-to-image conversion
  - **Dual Image Strategy**: Stores original high-DPI images while using resized images for OCR processing
  - **Smart Resizing**: Only downsizes images when necessary (scale factor < 1.0)
  - Image preprocessing and optimization
  - Comprehensive error handling and retries
  - Detailed metrics tracking
- **Input**:
  ```json
  {
    "execution_arn": "<ARN>",
    "output_bucket": "<BUCKET>",
    "input": {
      "detail": {
        "bucket": { "name": "<BUCKET>" },
        "object": { "key": "<KEY>" }
      }
    }
  }
  ```
- **Output**:
  ```json
  {
    "metadata": {
      "input_bucket": "<BUCKET>",
      "object_key": "<KEY>",
      "output_bucket": "<BUCKET>",
      "output_prefix": "<PREFIX>",
      "num_pages": "<NUMBER OF PAGES>"
    },
    "pages": {
      "<PAGE_NUMBER>": {
        "rawTextUri": "<S3_URI>",
        "parsedTextUri": "<S3_URI>",
        "imageUri": "<S3_URI>"
      }
    }
  }
  ```

#### Classification Function
- **Purpose**: Classifies pages or packets using Claude via Bedrock and splits the document into sections
- **Key Features**:
  - Two classification granularities, set by `classification.combined.granularity` under the default `combined` strategy and by `classification.split_then_classify.splitting.llm.granularity` under `split_then_classify` (see [Classification](./classification.md)):
    - Page granularity (the default): one call per page
    - Packet granularity: one call per packet
  - RVL-CDIP dataset categories for classification
  - Concurrent page processing
  - Automatic image resizing and optimization
  - Robust error handling with exponential backoff
  - **Few shot example support for improved accuracy**
- **Input**: Output from OCR function
- **Output**:
  ```json
  {
    "metadata": "<FROM_OCR>",
    "sections": [
      {
        "id": "<GROUP_ID>",
        "class": "<CLASS>",
        "pages": [...]
      }
    ]
  }
  ```

#### Extraction Function
- **Purpose**: Extracts fields using Claude via Bedrock
- **Key Features**:
  - Document class-specific attribute extraction
  - Configurable extraction attributes
  - Comprehensive error handling
  - Token usage tracking
  - **Few shot example support for improved accuracy**
- **Input**: Individual section from Classification output
- **Output**:
  ```json
  {
    "section": {
      "id": "<ID>",
      "class": "<CLASS>",
      "page_ids": ["<PAGEID>", ...],
      "outputJSONUri": "<S3_URI>"
    },
    "pages": [...]
  }
  ```

#### ProcessResults Function
- **Purpose**: Consolidates results from all sections
- **Output**: Standardized format for GenAIIDP parent stack:
  ```json
  {
    "Sections": [{
      "Id": "<ID>",
      "PageIds": ["<PAGEID>", ...],
      "Class": "<CLASS>",
      "OutputJSONUri": "<S3_URI>"
    }],
    "Pages": [{
      "Id": "<ID>",
      "Class": "<CLASS>",
      "TextUri": "<S3_URI>",
      "ImageUri": "<S3_URI>"
    }],
    "PageCount": "<TOTAL_PAGES>"
  }
  ```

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

### Monitoring and Metrics

The pattern includes a comprehensive CloudWatch dashboard with:

#### Performance Metrics
- Document and page throughput
- Token usage (input/output/total)
- Bedrock request statistics
- Processing latencies
- Throttling and retry metrics

#### Error Tracking
- Lambda function errors
- Long-running invocations
- Classification/extraction failures
- Throttling events

#### Lambda Function Metrics
- Duration
- Memory usage
- Error rates
- Concurrent executions

### Template Outputs

The pattern exports these outputs to the parent stack:

- `StateMachineName`: Name of Step Functions state machine
- `StateMachineArn`: ARN of Step Functions state machine
- `StateMachineLogGroup`: CloudWatch log group for state machine
- `DashboardName`: Name of pattern-specific dashboard
- `DashboardArn`: ARN of pattern-specific dashboard

### Configuration

**Stack Deployment Parameters:**

Pipeline mode has no deployment parameters of its own. The stack is deployed with the
main template's parameters, among them:
- `ConfigurationPreset`: the starting configuration, a directory under `config_library/unified/`
- `CustomConfigPath`: the S3 URI of your own configuration file, which overrides the preset
- `MaxConcurrentWorkflows`: Workflow concurrency limit
- `LogRetentionDays`: CloudWatch log retention period
- `ExecutionTimeThresholdMs`: Latency threshold for alerts

Summarization is controlled by the configuration's `summarization.enabled` property.

**Configuration Management:**
- Model selection is now handled through configuration files rather than CloudFormation parameters
- The presets are the directories under `config_library/unified/`
- Configuration can be updated through the Web UI without stack redeployment
- Model choices are constrained through enum constraints in the configuration schema

## Bedrock OCR Feature

### Overview

Pipeline mode supports Amazon Bedrock LLMs (Claude, Nova) as an alternative OCR backend alongside the traditional Amazon Textract service. This feature enables multimodal document processing where large language models can extract text from document images using their vision capabilities.

### Configuration

Bedrock OCR is configured through the pattern's configuration files. The OCR backend can be selected using the `backend` parameter:

```yaml
ocr:
  backend: "bedrock"  # Options: "textract", "bedrock", "bda", "textract-insights", "none"
  model_id: "us.anthropic.claude-sonnet-4-6"
  system_prompt: "You are an expert OCR system. Extract all text from the provided image accurately, preserving layout where possible."
  task_prompt: "Extract all text from this document image. Preserve the layout, including paragraphs, tables, and formatting."
```

### Enabling Bedrock OCR

To use Bedrock OCR:

1. **Set the backend**: Configure `backend: "bedrock"` in your OCR configuration
2. **Choose a model**: Pick from the **Model** dropdown under OCR in the
   configuration editor. It is generated from the `ocr.model_id` enum in
   `patterns/unified/template.yaml`, and spans the `us.`, `eu.` and `global.`
   Claude and Nova families, `qwen.qwen3-vl-235b-a22b`, Grok and the OpenAI
   models. Commonly used: `us.amazon.nova-lite-v1:0` for clean
   text-heavy scans, `us.amazon.nova-pro-v1:0` for mixed layouts,
   `us.anthropic.claude-sonnet-4-6` for handwriting and dense tables. Select
   `LambdaHook` to route OCR to your own Lambda function instead.

3. **Configure prompts**: Customize system and task prompts for your specific use case
4. **Deploy**: The configuration can be updated through the Web UI without stack redeployment

### Benefits

**Advantages of Bedrock OCR:**
- **Multimodal Understanding**: LLMs can understand both visual layout and textual content
- **Context Awareness**: Better handling of complex document structures and relationships
- **Flexibility**: Customizable prompts for domain-specific terminology and formats
- **Advanced Reasoning**: Can handle challenging cases like handwritten text, poor quality scans, or complex layouts
- **Unified Processing**: Same models used for OCR, classification, and extraction provide consistency

> ⚠️ **Measured, Bedrock OCR is the one backend that gets values wrong.** On the
> v0.6.16 benchmark (typed synthetic bank statements, the default OCR model Amazon
> Nova 2 Lite) it returned every row at cell accuracy **0.9956**, where Textract
> `TABLES`, Textract `LAYOUT` and BDA were all at 1.000, it got the document's account
> number and statement period right 10 times in 14 where every other configuration got
> 13 or 14, and it perturbed fixed-width identifiers such as account numbers. Do not use it where identifiers or amounts
> matter ([config-guidance §2a, finding 4](./benchmarking/config-guidance.md#2a-ocr-backend-extraction-mode-and-confidence-mode)).
> Handwritten and low-quality documents were not measured.

**When to Use Bedrock OCR:**
- Documents with complex layouts or mixed content types
- Handwritten or low-quality documents where Textract struggles (not measured; test
  on your own documents first)
- Domain-specific documents requiring contextual understanding
- When you want unified processing across the entire pipeline
- For experimental or specialized use cases requiring prompt customization

### Cost Considerations

**Bedrock OCR Pricing:**
- Charged per input/output token rather than per page
- Not necessarily dearer than Textract: on the v0.6.14 benchmark statements the
  default OCR model (Amazon Nova 2 Lite) cost about $0.004 per page for OCR, the same
  as Textract `LAYOUT` and about a quarter of Textract `TABLES`' $0.015 (the OCR phase
  of `benchmarks/results/v0.6.14/core/summary.json`). On the v0.6.16 benchmark the
  Bedrock OCR configuration was the cheapest Simple-mode cell of the grid ($0.3465
  against $0.5592 for `TABLES`), though Advanced extraction with Textract `TABLES`
  cost less again ($0.3020)
  ([config-guidance §2a](./benchmarking/config-guidance.md#2a-ocr-backend-extraction-mode-and-confidence-mode))
- Cost varies significantly by model (Nova Lite < Nova Pro < Claude models)
- Image tokens are more expensive than text tokens

**Cost Optimization Tips:**
1. **Model Selection**: Use Nova Lite for cost-sensitive applications, Claude for quality-critical use cases
2. **Image Preprocessing**: Enable image resizing and preprocessing to reduce token consumption
3. **Prompt Optimization**: Use concise, focused prompts to minimize token usage
4. **Hybrid Approach**: Use Textract for standard documents, Bedrock for complex cases
5. **Batch Processing**: Process multiple pages efficiently with concurrent processing

## OCR Configuration

The OCR service in pipeline mode supports enhanced image processing capabilities for optimal text extraction:

### DPI Configuration

Configure DPI (Dots Per Inch) for PDF-to-image conversion:

```python
# Example OCR service initialization with custom DPI
ocr_service = OcrService(
    dpi=400,  # Higher DPI for better quality (default: 300)
    resize_config={
        'target_width': 1200,
        'target_height': 1600
    }
)
```

### Image Resizing Configuration

The OCR service supports optional image resizing for processing optimization:

```yaml
# OCR configuration example
ocr:
  image:
    target_width: 951     # Target width for processing
    target_height: 1268   # Target height for processing
    dpi: 400              # PDF-to-image rasterization DPI
    preprocessing: true   # Enable adaptive binarization preprocessing
```

All four settings sit directly under `ocr.image`, and there is no
`resize_config` level in the configuration — the service builds that dictionary
itself from `target_width` and `target_height`. The `resize_config=` and `dpi=`
constructor keywords in the Python example above are the deprecated
back-compatibility path; pass the configuration instead and set the values
there. When neither dimension is set, `OcrService` applies its own 2600×3600
ceiling.

### OCR Image Processing Features

- **Configurable DPI**: Higher DPI (400+) for better quality, standard DPI (300) for balanced performance
- **Dual Image Strategy**: 
  - Stores original high-DPI images in S3 for archival and downstream processing
  - Uses resized images for OCR processing to optimize performance
- **Aspect Ratio Preservation**: Images are resized proportionally without distortion
- **Smart Scaling**: Only downsizes images when necessary (scale factor < 1.0)
- **Image Preprocessing**: Optional adaptive binarization to improve OCR accuracy on challenging documents
- **Enhanced Logging**: Detailed logging for DPI and resize operations

### Image Preprocessing Configuration

The OCR service supports optional adaptive binarization preprocessing to improve OCR accuracy on challenging documents:

```yaml
# Enable preprocessing for improved OCR accuracy
ocr:
  image:
    preprocessing: true  # Enable adaptive binarization
```

**Adaptive Binarization Benefits:**
- **Improved OCR Accuracy**: Significantly enhances text extraction on documents with uneven lighting, shadows, or low contrast
- **Background Noise Reduction**: Removes background gradients and noise that can interfere with OCR
- **Enhanced Edge Detection**: Sharpens text boundaries for better character recognition
- **Robust Processing**: Handles challenging document conditions like poor scans or faded text

**When to Enable Preprocessing:**
- Documents with uneven lighting or shadows
- Low contrast text or faded documents
- Scanned documents with background noise
- Handwritten or mixed content documents
- When standard OCR accuracy is insufficient

### Configuration Benefits

- **Quality Control**: Higher DPI settings improve OCR accuracy for complex documents
- **Performance Optimization**: Resized images reduce processing time and memory usage
- **Storage Efficiency**: Dual strategy balances quality preservation with processing efficiency
- **Preprocessing Enhancement**: Adaptive binarization improves OCR accuracy on challenging documents
- **Flexibility**: Runtime configuration allows adjustment without code changes
- **Backward Compatibility**: Default values maintain existing behavior

### Best Practices for OCR

1. **DPI Selection**:
   - Use 300 DPI for standard documents
   - Use 400+ DPI for documents with small text or complex layouts
   - Consider processing costs when using higher DPI settings

2. **Image Resizing**:
   - Enable resizing for large documents to improve processing speed
   - Maintain aspect ratios to preserve text readability
   - Test different dimensions based on document types

3. **Performance Tuning**:
   - Monitor processing times and adjust DPI/resize settings accordingly
   - Use concurrent processing for multi-page documents
   - Balance quality requirements with processing costs

## Customizing Classification

Classification runs at one of two granularities, `page` (the default) or `packet`,
under one of two strategies, `combined` (the default) or `split_then_classify`. Both are
configuration settings, not stack parameters: change them in the configuration (for
example in the web UI's configuration editor). [Classification](./classification.md)
covers both granularities, the split-then-classify strategy, their prompts, and how to
choose between them.

## Few Shot Example Feature

Pipeline mode supports few shot learning through example-based prompting for
classification and extraction: a class can carry example documents
(`x-aws-idp-examples`) with their expected classification and attribute values, and the
`{FEW_SHOT_EXAMPLES}` placeholder places them into the prompts. The
`rvl-cdip-with-few-shot-examples` preset demonstrates how to set up examples.
[Few-Shot Examples](./few-shot-examples.md) covers the configuration, example images,
the prompt placeholders, prompt caching and best practices.

## Customizing Extraction

The extraction system is customized through the configuration files rather than
CloudFormation parameters: attributes are defined per document class in the `classes`
section of the configuration, in JSON Schema format; the `system_prompt` and
`task_prompt` carry the model's guidance; and the model is chosen from the enum in the
configuration schema, which can be changed through the Web UI without redeployment.
[Extraction & Confidence](./extraction-and-confidence.md#2-document-classes-attributes--prompts)
covers document classes and attributes, per-class model and prompt overrides, and the
prompt placeholders.

## Confidence (Assessment)

As of **config format 0.6**, per-field **confidence** and **geometry** are **outputs of
extraction**, not a separate downstream stage. Their settings live under
`extraction.confidence.*` and `extraction.geometry.*` (there is no top-level
`assessment.{model, geometry_mode, ...}` block anymore).
`extraction.confidence.mode` controls where per-field confidence is produced (`separate`,
the default, `integrated` or `off`), and long list fields are scored in batches of
`extraction.confidence.list_batch_size` rows. The full reference is
[Extraction & Confidence](./extraction-and-confidence.md), in particular
[The three confidence modes](./extraction-and-confidence.md#the-three-confidence-modes)
and [Large-list batching](./extraction-and-confidence.md#large-list-batching-list_batch_size).

## Best Practices

1. **Configuration Management**:
   - Start from the configuration library preset closest to your use case (the directories under `config_library/unified/`)
   - Test configuration changes thoroughly before production deployment
   - Leverage the Web UI for configuration updates without redeployment

2. **Throttling Management**:
   - Implement exponential backoff with jitter
   - Configure appropriate retry limits
   - Monitor throttling metrics

3. **Error Handling**:
   - Comprehensive error logging
   - Graceful degradation
   - Clear error messages

4. **Performance Optimization**:
   - Concurrent processing where appropriate
   - Image optimization
   - Resource pooling

5. **Monitoring**:
   - Detailed CloudWatch metrics
   - Performance dashboards
   - Error tracking

6. **Security**:
   - KMS encryption
   - Least privilege IAM roles
   - Secure configuration management

7. **Image Processing Optimization**:
   - Configure appropriate image dimensions for each service based on document complexity
   - Use higher DPI (400+) for OCR when processing documents with small text or complex layouts
   - Balance image quality with processing performance and costs
   - Test different image configurations with your specific document types
   - Monitor memory usage and processing times when adjusting image settings
   - Leverage the dual image strategy in OCR to preserve quality while optimizing processing