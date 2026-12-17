---
title: "Evaluation Framework"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Evaluation Framework

The GenAIIDP solution includes a built-in evaluation framework to assess the accuracy of document processing outputs. This allows you to:

- Compare processing outputs against baseline (ground truth) data
- Generate detailed evaluation reports using configurable methods and thresholds
- Track and improve processing accuracy over time

## Enhanced Reporting

The evaluation framework runs on the pinned `stickler-eval` release
(the version pinned in `lib/idp_common_pkg/pyproject.toml` — see `stickler_version.STICKLER_VERSION` for the resolved
version). Reports include confidence calibration metrics:

- **📊 Confidence Calibration Metrics** - ECE (Expected Calibration Error), Brier score, and AUROC analyze how well-calibrated confidence predictions are
- **📈 Per-Field Confidence Analysis** - Identify which fields have poorly calibrated confidence scores
- **🎯 Coverage Tracking** - Visibility into fields with vs without confidence data

**Field comparison details**: Fine-grain field comparison details. See [evaluation-enhanced-reporting.md](./evaluation-enhanced-reporting.md) for:

- 📊 **Nested field comparison details** - See individual field matches within complex objects and arrays
- 🔍 **Interactive report controls** - Filter to show only unmatched rows for focused debugging
- 📋 **Expandable details** - Drill down into nested comparisons with expand/collapse controls
- 🎯 **Aggregate score annotations** - Clearly distinguish aggregate scores from simple field scores

**Key Benefits:**
- Quickly identify which specific nested fields cause mismatches
- Compact problem view focusing on failed matches
- Both high-level overview and granular diagnostics in one report
- Full backward compatibility with existing configurations

For complete documentation and examples, see [evaluation-enhanced-reporting.md](./evaluation-enhanced-reporting.md).


https://github.com/user-attachments/assets/0ff17f3e-1eb5-4883-9d6f-3d4e4e84cbea


## Table of Contents

- [Evaluation Framework](#evaluation-framework)
  - [Enhanced Reporting](#enhanced-reporting)
  - [Stickler Evaluation Engine](#stickler-evaluation-engine)
    - [Architecture](#architecture)
  - [How It Works](#how-it-works)
  - [Dynamic Schema Generation](#dynamic-schema-generation)
    - [How It Works](#how-it-works-1)
    - [Comparator Inference Rules](#comparator-inference-rules)
    - [Auto-Generated Schema Example](#auto-generated-schema-example)
    - [Result Annotation](#result-annotation)
    - [When to Use Auto-Generation](#when-to-use-auto-generation)
    - [Logging and Monitoring](#logging-and-monitoring)
    - [Implementation Details](#implementation-details)
  - [Evaluation Methods](#evaluation-methods)
    - [Supported Methods and Their Characteristics](#supported-methods-and-their-characteristics)
    - [Threshold Display in Reports](#threshold-display-in-reports)
  - [Field Weighting for Business Criticality](#field-weighting-for-business-criticality)
    - [Configuration](#configuration)
    - [Weighted Score Calculation](#weighted-score-calculation)
    - [Benefits](#benefits)
    - [Best Practices](#best-practices)
  - [Type Coercion and Data Compatibility](#type-coercion-and-data-compatibility)
    - [Automatic Type Conversion](#automatic-type-conversion)
    - [When Type Coercion Happens](#when-type-coercion-happens)
    - [Benefits](#benefits-1)
    - [Limitations](#limitations)
    - [Best Practices](#best-practices-1)
  - [Assessment Confidence Integration](#assessment-confidence-integration)
    - [Confidence Score Display](#confidence-score-display)
    - [Enhanced Evaluation Reports](#enhanced-evaluation-reports)
    - [Quality Analysis Benefits](#quality-analysis-benefits)
    - [Backward Compatibility](#backward-compatibility)
  - [Configuration](#configuration-1)
    - [Stack Deployment Parameters](#stack-deployment-parameters)
    - [Runtime Configuration](#runtime-configuration)
    - [Attribute-Specific Evaluation Methods](#attribute-specific-evaluation-methods)
    - [Simple Attributes](#simple-attributes)
    - [Group Attributes](#group-attributes)
    - [List Attributes](#list-attributes)
    - [Understanding Threshold vs Match-Threshold](#understanding-threshold-vs-match-threshold)
    - [Method Compatibility Rules](#method-compatibility-rules)
  - [Attribute Processing and Evaluation](#attribute-processing-and-evaluation)
    - [Group Attribute Processing](#group-attribute-processing)
    - [List Attribute Processing](#list-attribute-processing)
    - [Evaluation Reports for Nested Structures](#evaluation-reports-for-nested-structures)
    - [Evaluation Metrics for Complex Documents](#evaluation-metrics-for-complex-documents)
  - [Document Split Classification Metrics](#document-split-classification-metrics)
    - [Seeing which pages were misclassified (Web UI)](#seeing-which-pages-were-misclassified-web-ui)
    - [Overview](#overview)
    - [Three Types of Accuracy](#three-types-of-accuracy)
    - [Report Structure](#report-structure)
    - [Data Structure Requirements](#data-structure-requirements)
  - [Setup and Usage](#setup-and-usage)
    - [Step 1: Creating Baseline Data](#step-1-creating-baseline-data)
    - [Understanding the Baseline Structure](#understanding-the-baseline-structure)
    - [Step 2: Viewing Evaluation Reports](#step-2-viewing-evaluation-reports)
  - [Best Practices](#best-practices-2)
    - [Baseline Management](#baseline-management)
    - [Evaluation Strategy](#evaluation-strategy)
    - [Configuration Best Practices](#configuration-best-practices)
  - [Automatic Field Discovery](#automatic-field-discovery)
  - [Semantic vs LLM Evaluation](#semantic-vs-llm-evaluation)
  - [Metrics and Monitoring](#metrics-and-monitoring)
  - [Aggregate Evaluation Analytics and Reporting](#aggregate-evaluation-analytics-and-reporting)
    - [ReportingDatabase Overview](#reportingdatabase-overview)
    - [Querying Evaluation Results](#querying-evaluation-results)
    - [Analytics Notebook](#analytics-notebook)
    - [Data Retention and Partitioning](#data-retention-and-partitioning)
    - [Best Practices for Analytics](#best-practices-for-analytics)
  - [Evaluation Engine](#evaluation-engine)
    - [What Changed](#what-changed)
    - [What Stayed the Same](#what-stayed-the-same)
    - [Migration Checklist](#migration-checklist)
    - [Stickler Version Information](#stickler-version-information)
  - [Troubleshooting Evaluation Issues](#troubleshooting-evaluation-issues)



## Stickler Evaluation Engine

The evaluation framework is powered by [Stickler](https://github.com/awslabs/stickler), AWS's open-source library for structured object comparison. Stickler provides:

- **Field-Level Weighting**: Prioritize accuracy on business-critical fields
- **Optimal List Matching**: Hungarian algorithm for comparing arrays of objects
- **Extensible Comparators**: Support for exact, fuzzy, numeric, semantic, and LLM-based comparison
- **Native JSON Schema Support**: Direct use of JSON Schema with custom extensions

The IDP solution installs Stickler from PyPI (`stickler-eval==1.1.0`, verified at import via `idp_common.evaluation.stickler_version`).

### Architecture

```mermaid
flowchart TD
    IDP[IDP Configuration] --> Mapper[SticklerConfigMapper]
    Mapper --> Schema[JSON Schema with Extensions]
    Schema --> Stickler[Stickler StructuredModel]
    Baseline[Baseline Data] --> Stickler
    Actual[Actual Results] --> Stickler
    Stickler --> Comparison[Field-by-Field Comparison]
    Comparison --> Results[Evaluation Results]
```

The `SticklerConfigMapper` translates IDP's evaluation extensions (`x-aws-idp-evaluation-*`) to Stickler's format (`x-aws-stickler-*`), maintaining independence from any specific evaluation backend.

### Confidence Score Storage

The evaluation service stores confidence scores from extraction results alongside comparison data for downstream calibration analysis:

**How Confidence Scores Are Stored:**

1. **Flattening**: Confidence scores are flattened from nested extraction results, unwrapping structural wrapper keys (e.g., `Item_N`, `Record_N`) using pattern-agnostic detection (≥2 confidence fields indicates a wrapper)

2. **Patching field_path**: Stickler's `compare_with()` returns `field_comparisons` with `expected_key`/`actual_key` but `field_path=None`. The evaluation service patches each comparison with `field_path = expected_key` to enable confidence matching in downstream analysis.

3. **Storage Format**: Both flattened confidences and patched field_comparisons are stored in `stickler_comparison_result`:

```json
{
  "stickler_comparison_result": {
    "confidences": {
      "Agency": 0.99,
      "LineItems[0].LineItemRate": 1.0,
      "LineItems[1].LineItemRate": 0.95,
      ...
    },
    "field_comparisons": [
      {
        "expected_key": "Agency",
        "actual_key": "Agency",
        "field_path": "Agency",
        "matched": true,
        ...
      },
      {
        "expected_key": "LineItems[0].LineItemRate",
        "actual_key": "LineItems[0].LineItemRate", 
        "field_path": "LineItems[0].LineItemRate",
        "matched": true,
        ...
      }
    ],
    ...
  }
}
```

**Storage Location**: `s3://<EvaluationBucket>/evaluations/<document_id>/results.json`

**Implementation**: `lib/idp_common_pkg/idp_common/evaluation/service.py`
- `_convert_to_rich_values()` method: Converts extraction results to Rich Value format with confidence
- Field comparisons patching: Ensures `field_path` is populated for Stickler's ConfidenceCalculator

**Purpose**: Enables downstream confidence calibration analysis (AUROC, ECE, Brier score) by providing both confidence values and correctness labels (matched/unmatched) as inputs to Stickler's `BulkStructuredModelEvaluator` in the aggregation Lambda.

## How It Works

1. **Baseline Data**
   - Store validated baseline data in a dedicated S3 bucket
   - Use an existing bucket or let the solution create one
   - Can use outputs from another GenAIIDP stack to compare different patterns/prompts

2. **Integrated Evaluation Step**
   - Evaluation runs as the final step in the Step Functions workflow (after summarization)
   - Executes **before** the workflow marks documents as COMPLETE, eliminating race conditions
   - When `evaluation.enabled: true` in configuration, evaluates against baseline data if available
   - When `evaluation.enabled: false` in configuration, the step executes, skips the
     comparison, and records `EvaluationStatus=DISABLED` on the document — so a
     document that was deliberately not scored is distinguishable from one whose
     evaluation has not finished. A Test Studio run of such documents completes and
     reports its cost and timing, with no accuracy figures and an explanation on the
     results page in place of them. Note the status is written over by promoting a
     document to an evaluation baseline, which uses the same attribute
   - Writes a markdown report built directly from the comparison results. No model
     is called to write the report. Model calls in evaluation come only from the
     comparisons themselves: an `LLM`-method field calls a Bedrock model, and a
     `SEMANTIC`-method field calls a Bedrock embedding model, once per distinct
     value in the document. Both appear in the document's metering under the
     `Evaluation` context; the Titan embedding models have no entry in
     `config_library/pricing.yaml`, so their calls are counted but not priced

3. **Evaluation Reports**
   - Compare section classification accuracy
   - Show each extracted field's expected and actual value, the comparison method,
     its score and, where the method gives one, its reason
   - Aggregate the field results into section and document metrics

## Dynamic Schema Generation

When running evaluation without explicit configuration for a document class, the evaluation service can automatically generate a default document schema based on the structure of the expected (baseline) document. This enables evaluation even when document classes haven't been formally configured.

### How It Works

```mermaid
flowchart TD
    Start[Start Evaluation] --> CheckConfig{Configuration<br/>Exists?}
    
    CheckConfig -->|Yes| UseConfig[Use Explicit Config]
    CheckConfig -->|No| LoadExpected[Load Expected Results]
    
    LoadExpected --> InferSchema[Infer Schema from<br/>Expected Structure]
    InferSchema --> GenerateConfig[Generate Default<br/>Stickler Config]
    GenerateConfig --> LogWarning[Log Warning:<br/>Using Auto-Generated Schema]
    LogWarning --> CacheConfig[Cache for Session]
    
    UseConfig --> Compare[Compare Results]
    CacheConfig --> Compare
    
    Compare --> Annotate[Annotate Results with<br/>Auto-Generation Notice]
    Annotate --> Results[Return Evaluation Results]
```

### Comparator Inference Rules

Un-annotated leaves are picked by Stickler 1.0's native inference (turned on
by the mapper via `x-aws-stickler-infer-unspecified: true` at the schema root).
The pre-1.0 IDP-side type-only fallback that stamped every string as
`FUZZY@0.85` and every number as `NUMERIC_EXACT@0.01` is deleted — Stickler's
picker is strictly better because it looks at the field NAME as well as the
Python type, so `invoice_id` gets Exact while `notes` gets Fuzzy.

Base defaults (fire on type alone):

| Data Type | Comparator | Default Threshold |
|-----------|------------|-------------------|
| `string` | LevenshteinComparator | 0.70 |
| `integer` / `float` | NumericComparator | 0.95 |
| `string` with `format: date` / `date-time` / `time` | DateComparator | 0.95 |
| `boolean` | ExactComparator | 1.00 |
| `array[object]` | Structured — element fields are picked by these same rules; Hungarian matches rows |
| `array[primitive]` | Element comparator picked by these same rules |

Name-token overrides (fire on top of the type rule, using the field name):

| Field-name suffix or token | Overrides to | Default Threshold |
|----------------------------|--------------|-------------------|
| `*_id` | ExactComparator | 1.00 |
| `notes`, `description` | FuzzyComparator | 0.60 |
| `amount`, `total`, `*_amount` | NumericComparator | 0.95 |
| `*_date`, `*_time`, `date`, `dob` | DateComparator | 0.95 |

For the authoritative and current list see Stickler's release notes
([releases](https://github.com/awslabs/stickler/releases)) — this
table is a summary; upstream is the source of truth. The applied comparator
and its provenance (`configured` vs `auto-inferred`) are recorded per
attribute in every `results.json` (`inference_source` + `inference_why`),
and the Test Studio Compare Test Runs page surfaces them in the Comparator
Changes panel.

### Auto-Generated Schema Example

**Input Data:**
```json
{
  "invoice_number": "INV-12345",
  "amount": 1250.50,
  "customer_address": {
    "street": "123 Main St",
    "city": "Seattle"
  },
  "line_items": [
    {"description": "Widget", "price": 10.50}
  ]
}
```

**Generated Schema:**
```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "type": "object",
  "x-aws-idp-document-type": "Invoice",
  "x-aws-idp-evaluation-match-threshold": 0.8,
  "properties": {
    "invoice_number": {
      "type": "string",
      "x-aws-idp-evaluation-method": "FUZZY",
      "x-aws-idp-evaluation-threshold": 0.85
    },
    "amount": {
      "type": "number",
      "x-aws-idp-evaluation-method": "NUMERIC_EXACT",
      "x-aws-idp-evaluation-threshold": 0.01
    },
    "customer_address": {
      "type": "object",
      "properties": {
        "street": {
          "type": "string",
          "x-aws-idp-evaluation-method": "FUZZY"
        },
        "city": {
          "type": "string",
          "x-aws-idp-evaluation-method": "FUZZY"
        }
      }
    },
    "line_items": {
      "type": "array",
      "x-aws-idp-evaluation-method": "HUNGARIAN",
      "items": {
        "type": "object",
        "properties": {
          "description": {"type": "string"},
          "price": {"type": "number"}
        }
      }
    }
  }
}
```

### Result Annotation

When using auto-generated schemas, all evaluation results include a clear annotation in the `reason` field:

**With Auto-Generated Schema:**
```
"reason": "Exact match. Note: Schema inferred (no config)"
```

**With Explicit Configuration:**
```
"reason": "Exact match"
```

This transparency ensures users can immediately identify which evaluations used carefully crafted configurations versus quick defaults.

### When to Use Auto-Generation

✅ **Recommended For:**
- **Exploratory Testing**: Quick evaluation without config setup
- **Development Iteration**: Fast feedback during development
- **Schema Discovery**: Understanding document structure before formalizing config
- **Ad-hoc Analysis**: One-time evaluations without production setup

⚠️ **Not Recommended For:**
- **Production Workloads**: Lacks domain-specific comparison logic
- **Complex Requirements**: Cannot encode business rules or custom thresholds
- **Regulatory Compliance**: Explicit configs provide audit trail and governance

### Logging and Monitoring

Auto-generation events are logged with WARNING level for visibility:

```
WARNING: Auto-generated schema for document class 'Invoice' from expected data structure.
For production use, please define an explicit configuration. Generated 8 properties.
```

### Implementation Details

The dynamic schema generation uses:
- **genson library**: Industry-standard, production-ready JSON Schema generator
- **Automatic type detection**: Handles strings, numbers, booleans, nested objects, arrays
- **Union type support**: Correctly handles mixed-type fields (e.g., `["string", "integer"]`)
- **Robust edge case handling**: Empty arrays, null values, deeply nested structures


## Evaluation Methods

The framework supports multiple comparison methods. All method names in evaluation reports use **PascalCase** formatting (e.g., `Fuzzy`, `NumericExact`) to match the UI configuration interface.

A score that floating-point rounding leaves within 1e-10 below its threshold counts as a match, the same tolerance Stickler applies, so a value that scores, say, 0.7999999999 against a 0.8 threshold is a match.

### Supported Methods and Their Characteristics

The evaluation framework provides different comparison methods optimized for various data types and use cases:

| Method | Use Case | Uses Threshold? | Default Value | Description |
|--------|----------|----------------|---------------|-------------|
| **Exact** | IDs, codes, booleans | No | N/A | Character-by-character comparison after normalizing whitespace and punctuation. Returns 1.0 for match, 0.0 otherwise |
| **NumericExact** | Amounts, quantities | No (uses tolerance) | N/A | Numeric comparison with configurable tolerance for rounding differences. Uses absolute/relative tolerance, not similarity threshold |
| **Fuzzy** | Names, addresses, general text | Yes | 0.7 | Token-based fuzzy matching allowing minor variations and reordering. Threshold controls minimum similarity score |
| **Levenshtein** | Text with typos, variations | Yes | 0.7 | Edit distance-based string comparison for detecting character-level differences. Threshold controls minimum similarity score |
| **Semantic** | Descriptions, free text | Yes | 0.7 | Embedding-based similarity using Bedrock Titan embeddings for meaning comparison. Threshold controls minimum similarity score. Each distinct value is embedded once per document, so a field inside a list costs about one call per distinct value rather than two per pair compared; the calls are metered under `Evaluation`. A failed or throttled embedding falls back to string equality |
| **Date** | Dates, date ranges | No (binary) | N/A | Format-insensitive date comparison (Stickler's `DateComparator`). Parses both values into dates first, so `01/05/2024`, `2024-01-05`, and `January 5, 2024` all match. Handles ranges. Optionally tuned via `x-aws-idp-evaluation-method-config` (`dayfirst`, `tolerance`, `range_mode`). Not for time-only values |
| **LLM** | Complex semantic equivalence on **scalar** fields | No (binary) | N/A | AI-powered comparison with detailed reasoning. Returns binary match decision (1.0 or 0.0), not similarity score. Judged with the `evaluation.llm_method` model and prompts, including on a field that sets its own `x-aws-idp-evaluation-method-config`. **Not supported inside a list** — see below |
| **Hungarian** | Arrays of structured objects | Yes (match_threshold) | 0.8 | Optimal bipartite matching algorithm for list comparison. Uses the class-level match threshold for item pairing |
| **AggregateObject** | Nested objects | No | N/A | Recursive field-by-field comparison of nested structures. No top-level threshold |

A `threshold` key in a field's `x-aws-idp-evaluation-method-config` sets that field's match threshold for every method except LLM and HUNGARIAN, and must be a number from 0.0 to 1.0 (a quoted number is read as one). `x-aws-idp-evaluation-threshold` takes precedence when both are set, except on NUMERIC_EXACT, where it is the numeric tolerance rather than a match threshold. The attribute's `evaluation_threshold` in the results reports the threshold the field was scored against, whichever key set it, so a method-config `threshold` appears there as an `x-aws-idp-evaluation-threshold` does; on NUMERIC_EXACT it is the method-config value when one is set and the tolerance otherwise. A method-config `threshold` on LLM is not applied and not reported.

### ⚠️ Do not use `LLM` on a field inside a list

Setting `x-aws-idp-evaluation-method: LLM` on a field **inside a list's items** is
downgraded to that field's deterministic type default (string → Levenshtein,
number → NumericExact, boolean → Exact), and a warning names the field.

Lists are matched with the Hungarian algorithm, which compares **every**
ground-truth row against **every** predicted row to find the best pairing. That
means an item field's comparator runs `N × M` times, so one Bedrock call per
comparison costs roughly **N² calls per document**: a 54-row invoice needs about
3,000 sequential model calls (~45 minutes), which cannot complete inside the
evaluation Lambda's 15-minute limit no matter how many times it retries. In a
live deployment this stalled the whole document pipeline.

Use a deterministic method on list fields — it is also the right choice for a
matching cost function. If you have a genuinely small, bounded list and want the
semantic comparison anyway, opt in explicitly:

```yaml
LineItems:
  type: array
  items:
    type: object
    properties:
      Description:
        type: string
        x-aws-idp-evaluation-method: LLM
        x-aws-idp-evaluation-allow-llm-in-list: true   # accepts the O(N²) cost
```

Setting an evaluation method on the **array itself** has no effect and never has
(lists are scored through their item fields, and row pairing is Hungarian). That
is now reported as a warning instead of being silently ignored.

> **`LLM`-method scores from releases before 0.6.6 are not comparable with current
> ones.** The comparison prompt includes the document class, field name and field
> description; before 0.6.6 those were sent to the model blank, so it judged two
> bare values with no idea what field it was grading. Identical values short-circuit
> to a match without calling the model at all.

### Threshold Display in Reports

Evaluation reports display thresholds **only for methods that use similarity-based scoring**:

**Methods WITH Threshold Display:**
- `Fuzzy (threshold: 0.70)` - Using Stickler's default
- `Fuzzy (threshold: 0.85)` - Using field-specific configuration
- `Levenshtein (threshold: 0.70)` - Using default
- `Semantic (threshold: 0.70)` - Using default
- `Hungarian (threshold: 0.80)` - Using class-level match threshold

**Methods WITHOUT Threshold Display:**
- `Exact` - Binary comparison (no threshold concept)
- `NumericExact` - Uses tolerance, not threshold
- `Date` - Binary date-equality decision (uses optional method-config, not a threshold)
- `LLM` - Returns binary match decision
- `AggregateObject` - Recursive comparison

This distinction ensures clarity: thresholds are shown only when they represent a similarity score cutoff, not for binary or tolerance-based comparisons

## Field Weighting for Business Criticality

Stickler supports field-level weights to prioritize accuracy on business-critical fields. Fields with higher weights contribute more to the overall evaluation score, allowing you to maintain high standards for critical data while being more tolerant of errors in less important fields.

### Configuration

Add the `x-aws-idp-evaluation-weight` extension to any field in your schema:

```yaml
classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    x-aws-idp-document-type: invoice
    properties:
      invoice_number:
        type: string
        x-aws-idp-evaluation-method: EXACT
        x-aws-idp-evaluation-weight: 2.0  # Critical field - double weight
      invoice_date:
        type: string
        format: date
        x-aws-idp-evaluation-method: DATE  # Format-insensitive date match
        x-aws-idp-evaluation-weight: 1.5  # Important field
      vendor_name:
        type: string
        x-aws-idp-evaluation-method: FUZZY
        x-aws-idp-evaluation-weight: 1.0  # Normal weight (default)
      vendor_notes:
        type: string
        x-aws-idp-evaluation-method: SEMANTIC
        x-aws-idp-evaluation-weight: 0.5  # Less critical - half weight
```

### Weighted Score Calculation

The evaluation framework calculates a `weighted_overall_score` that reflects field importance:

- **Section-level**: Aggregates weighted scores across all fields in the section
- **Document-level**: Averages section-level weighted scores across all sections
- **Displayed in reports**: Shows alongside traditional accuracy metrics

**Example Calculation:**
```
Field A: score=1.0, weight=2.0 → weighted contribution = 2.0
Field B: score=0.8, weight=1.0 → weighted contribution = 0.8
Field C: score=0.6, weight=0.5 → weighted contribution = 0.3

Weighted Overall Score = (2.0 + 0.8 + 0.3) / (2.0 + 1.0 + 0.5) = 3.1 / 3.5 = 0.886
```

### Benefits

- **Business Alignment**: Evaluation scores reflect business priorities, not just technical accuracy
- **Flexible Tolerances**: Accept minor errors in low-priority fields while demanding perfection for critical data
- **Actionable Metrics**: Quickly identify when important fields are failing evaluation
- **Cost Optimization**: Focus human review efforts on documents with low weighted scores

### Best Practices

1. **Weight Critical Fields Higher**: Give fields such as invoice amounts, dates and IDs a weight above 1.0. A weight states relative business importance; no particular value has been measured to be better than another
2. **Use Default Weight for Standard Fields**: Most fields should use weight=1.0 (or omit for default)
3. **Reduce Weight for Optional Fields**: Notes, descriptions can use weight=0.5
4. **Test Different Weightings**: Adjust weights based on business feedback and error impact analysis

## Type Coercion and Data Compatibility

The evaluation framework automatically coerces data types to match schema expectations, preventing validation errors from type mismatches between baseline and actual data.

### Automatic Type Conversion

The system intelligently converts data types when baseline format differs from schema:

**Common Scenarios:**
- Baseline has float `1250.5` but schema expects string → Converts to `"1250.5"`
- Baseline has string `"123"` but schema expects integer → Converts to `123`
- Baseline has string `"true"` but schema expects boolean → Converts to `true`
- Nested objects and arrays are recursively coerced

### When Type Coercion Happens

Type coercion occurs automatically during evaluation:

1. **Schema Analysis**: System examines expected field types from JSON Schema
2. **Data Loading**: Baseline and actual results loaded from S3
3. **Type Detection**: Identifies mismatches between data and schema types
4. **Automatic Coercion**: Converts values to match schema expectations
5. **Evaluation**: Performs comparison using coerced, type-compatible values

### Benefits

- **Flexible Baselines**: Use baseline data from any source without format concerns
- **Focus on Semantics**: Evaluation focuses on content accuracy, not type strictness
- **Backward Compatibility**: Works with legacy baseline data created before schema standardization
- **Reduced Errors**: Prevents Pydantic validation failures from type mismatches

### Limitations

- **Loss of Precision**: Some conversions may lose precision (e.g., very large integers to floats)
- **String Coercion**: Complex objects converted to strings may not convert back perfectly
- **Null Handling**: Null values are preserved and handled as missing fields

### Best Practices

1. **Create Consistent Baselines**: Use processed outputs as baseline templates when possible
2. **Test with Representative Data**: Validate type coercion with real documents
3. **Monitor Warnings**: Check logs for type coercion warnings during development
4. **Update Schemas**: Define schema types that match your baseline data format when practical

## Assessment Confidence Integration

The evaluation framework automatically integrates with the assessment feature to provide enhanced quality insights. When documents have been processed with confidence scoring on — `extraction.confidence.mode` set to `separate` (the default) or `integrated` rather than `off` — the evaluation reports include confidence scores alongside traditional accuracy metrics. See [Enable/Disable Confidence](configuration.md#enabledisable-confidence).

### Confidence Score Display

The evaluation framework automatically extracts confidence scores from the `explainability_info` section of assessment results and displays them in both JSON and Markdown evaluation reports:

- **Confidence**: Confidence score for extraction results being evaluated

A confidence that is not a number between 0 and 1 (for example `2.0`, `100` or `NaN`) is left out of the confidence calibration metrics, and the field is still evaluated normally. The assessment step reports a numeric value outside that range as an `assessment_confidence_out_of_range` processing issue; a value that is not a number at all is visible only in the evaluation log. See the [evaluation module README](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/evaluation/README.md#confidence-calibration-metrics) for details.

### Enhanced Evaluation Reports

When confidence data is available, evaluation reports include additional columns:

```
| Status | Attribute | Expected | Actual | Confidence | Score | Method | Reason |
| :----: | --------- | -------- | ------ | :---------------: | ----- | ------ | ------ |
| ✅ | invoice_number | INV-2024-001 | INV-2024-001 | 0.92 | 1.00 | EXACT | Exact match |
| ❌ | vendor_name | ABC Corp | XYZ Inc | 0.75 | 0.00 | EXACT | Values do not match |
```

### Quality Analysis Benefits

The combination of evaluation accuracy and confidence scores provides deeper insights:

2. **Extraction Quality Assessment**: Low confidence highlights extraction results requiring human verification
3. **Quality Prioritization**: Focus improvement efforts on attributes with both low confidence and low accuracy
4. **Pattern Identification**: Analyze relationships between confidence levels and evaluation outcomes

### Backward Compatibility

The confidence integration is fully backward compatible:
- Evaluation reports without assessment data show "N/A" in confidence columns
- All existing evaluation workflows continue to function unchanged
- No additional configuration required to enable confidence display

## Configuration

### Stack Deployment Parameters

Set the following parameter during stack deployment:

```yaml
EvaluationBaselineBucketName:
  Description: Existing bucket with baseline data, or leave empty to create new bucket
```

### Runtime Configuration

Control evaluation behavior through the configuration file (no stack redeployment needed):

```yaml
evaluation:
  enabled: true  # Set to false to disable evaluation processing
  llm_method:
    model: us.amazon.nova-2-lite-v1:0  # Model for the LLM comparison method
    temperature: "0.0"
    top_p: "0.0"         # 0 sends temperature instead of top_p
    top_k: "5"
    max_tokens: "10000"  # Output cap; empty = the model's maximum output
    system_prompt: >-
      You are an evaluator that helps determine if the predicted and expected values match ...
    task_prompt: >-
      I need to evaluate attribute extraction for a document of class: {DOCUMENT_CLASS} ...
```

These are the shipped values (the prompts are shortened here). The model, the
sampling settings, `max_tokens` and the prompts are sent with each comparison,
and the Bedrock client adapts them per model as it does for the other steps:
models that reject sampling parameters do not get `temperature`, `top_p` or
`top_k`.

`reasoning_effort` is sent with each comparison too, and only a model with an
effort control receives it (Claude Sonnet 4.6 and Sonnet 5, xAI Grok, OpenAI GPT-6
Astra and GPT-5.x, for example); other models ignore it.
It is not in the shipped file above, but every stored configuration holds its
default, `medium`, so an evaluation on such a model sends `medium` unless you set
another value under `llm_method`. A higher effort can cost more and take longer for
each comparison. The shipped model, Nova 2 Lite, has no effort control.

`semantic_method` sets the embedding model of every `SEMANTIC` field that does not
name its own `model_id` in `x-aws-idp-evaluation-method-config`. It is not in the
shipped file, and with nothing set each field keeps Stickler's default model. On the
Configuration page it is the *SEMANTIC method* block of the Evaluation section.
Set `model_id: LambdaHook` with a `model_lambda_hook_arn` to send the embedding
requests to a hook instead of Bedrock (see
[Embedding requests](lambda-hook-inference.md#embedding-requests)):

```yaml
evaluation:
  semantic_method:
    model_id: LambdaHook
    model_lambda_hook_arn: arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-my-embeddings
```

A prompt you leave out uses the shipped one; an empty
`system_prompt` or `task_prompt` is refused: every section whose class has an
`LLM` field is reported as a failed evaluation with a configuration error naming
the setting, and none of that section's fields are scored.

**Cost of LLM comparisons.** Each comparison the `LLM` method sends to Bedrock
is added to the document's metering under the `Evaluation` context, so it
appears in the document's cost and in the reporting `metering` table with
`context = 'Evaluation'`, beside the processing steps. A comparison is counted
even when the model's answer cannot be read, and an evaluation that fails still
reports the comparisons it made. Values that are equal after ignoring case and
whitespace are matched without a call and cost nothing. Comparisons made by an
attempt of the Evaluation step that is cut off (a Lambda timeout or crash) are
not reported: the workflow continues with the document as it was before that
attempt, so if a retry then succeeds, only the retry's comparisons appear.

**Cost of the Evaluation step's Lambda.** Like the OCR, classification,
extraction, assessment and summarization steps, the Evaluation step adds its own
Lambda invocation to the document's metering, as
`Evaluation/lambda/requests` and `Evaluation/lambda/duration` (GB-seconds). It does
so whether the document was evaluated, the evaluation reported errors, no baseline
was found, or evaluation was switched off. An attempt that is cut off, or that
raises an unexpected error, adds nothing. These keys are priced by the shipped
`lambda/requests` and `lambda/duration` entries.

**Benefits of Configuration-Based Control:**
- Enable/disable evaluation without stack redeployment
- Runtime control similar to summarization and assessment features
- Zero LLM costs when disabled (step executes but skips processing)
- Consistent feature control pattern across the solution

### Attribute-Specific Evaluation Methods

You can also configure evaluation methods for specific document classes and attributes through the solution's configuration. The framework supports three types of attributes with different evaluation approaches:

The accepted values of `x-aws-idp-evaluation-method` are `EXACT`,
`NUMERIC_EXACT`, `FUZZY`, `LEVENSHTEIN`, `SEMANTIC`, `DATE`, `LLM` and
`HUNGARIAN`.

> ⚠️ **The value is matched exactly, uppercase, and anything else selects
> automatic inference without saying so.** `exact` and `Exact` do not match
> `EXACT`, and a value that is not on the list at all — a typo, or a method name
> from some other tool — is not reported anywhere: not by the configuration
> models, not by `idp-cli config-validate`, and not in the Evaluation Lambda's
> log. The field simply falls through to the comparator the framework infers from
> its type and name, so the evaluation runs, produces scores, and uses a
> comparator you did not choose. Unlike an *incompatible* method (see
> [Method Compatibility Rules](#method-compatibility-rules)), which at least logs
> an `ERROR`, an unrecognised value leaves no trace at all. Use the
> configuration editor's dropdown, which can only emit the spellings above.

### Simple Attributes

Basic single-value extractions evaluated as individual fields:

```yaml
classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: invoice
    x-aws-idp-document-type: invoice
    type: object
    properties:
      invoice_number:
        type: string
        description: The unique identifier for the invoice
        x-aws-idp-evaluation-method: EXACT  # Use exact string matching
      invoice_date:
        type: string
        format: date
        description: The date the invoice was issued
        x-aws-idp-evaluation-method: DATE  # Format-insensitive date match
        # Optional DateComparator tuning:
        # x-aws-idp-evaluation-method-config:
        #   dayfirst: false      # false = US month-first; true = EU day-first
        #   range_mode: graded   # scoring policy for date ranges
      amount_due:
        type: string
        description: The total amount to be paid
        x-aws-idp-evaluation-method: NUMERIC_EXACT  # Use numeric comparison
      vendor_name:
        type: string
        description: Name of the vendor
        x-aws-idp-evaluation-method: FUZZY  # Use fuzzy matching
        x-aws-idp-evaluation-threshold: 0.8  # Minimum similarity threshold
```

### Group Attributes

Nested object structures where each sub-attribute is evaluated individually:

```yaml
classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: BankStatement
    x-aws-idp-document-type: "Bank Statement"
    type: object
    properties:
      Account Holder Address:
        type: object
        description: "Complete address information for the account holder"
        properties:
          Street Number:
            type: string
            description: "House or building number"
            x-aws-idp-evaluation-method: FUZZY
            x-aws-idp-evaluation-threshold: 0.9
          Street Name:
            type: string
            description: "Name of the street"
            x-aws-idp-evaluation-method: FUZZY
            x-aws-idp-evaluation-threshold: 0.8
          City:
            type: string
            description: "City name"
            x-aws-idp-evaluation-method: FUZZY
            x-aws-idp-evaluation-threshold: 0.9
          State:
            type: string
            description: "State abbreviation (e.g., CA, NY)"
            x-aws-idp-evaluation-method: EXACT
          ZIP Code:
            type: string
            description: "5 or 9 digit postal code"
            x-aws-idp-evaluation-method: EXACT
```

### List Attributes

Arrays of items where each item's attributes are evaluated individually across all list entries.

**Important**: Structured arrays (arrays of objects) use **HUNGARIAN matching** with a special `match-threshold` parameter that applies to the entire list, not individual fields.

You do not need to set `x-aws-idp-evaluation-method` on the array itself, and the
examples below do not. Hungarian matching is always what pairs the rows, so
`HUNGARIAN` there is accepted and changes nothing, and any other method there is
ignored: a method meant for scalar fields (`EXACT`, `FUZZY`, `LEVENSHTEIN`,
`SEMANTIC`, `NUMERIC_EXACT`, `DATE`) is logged at `ERROR` and removed, and `LLM` is
logged as a warning (see
[Do not use `LLM` on a field inside a list](#️-do-not-use-llm-on-a-field-inside-a-list)).
Set methods on the item fields.

```yaml
classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: BankStatement
    x-aws-idp-document-type: "Bank Statement"
    type: object
    properties:
      Transactions:
        type: array
        description: "List of all transactions in the statement period"
        x-aws-idp-list-item-description: "Individual transaction record"
        x-aws-idp-evaluation-match-threshold: 0.8  # Threshold for item matching
        items:
          type: object
          properties:
            Date:
              type: string
              description: "Transaction date (MM/DD/YYYY)"
              x-aws-idp-evaluation-method: FUZZY
              x-aws-idp-evaluation-threshold: 0.9
            Description:
              type: string
              description: "Transaction description or merchant name"
              x-aws-idp-evaluation-method: SEMANTIC
              x-aws-idp-evaluation-threshold: 0.7
            Amount:
              type: string
              description: "Transaction amount"
              x-aws-idp-evaluation-method: NUMERIC_EXACT
```

#### Lists of scalar values

A list of strings, numbers or booleans (`type: array` with scalar `items`) is
scored with **one** comparator, which is applied to each pair of elements; the
elements are then paired by Hungarian matching. Set the method, and any
threshold, weight or method config, on the array. The configuration editor
writes it there.

A method written on the `items` instead is accepted and means the same thing:
the evaluation moves each evaluation key from the items to the array. The
legacy-format conversion writes this shape for a list with a single item
attribute. When the array and its items both set the same key, the array's
value is used, and a different value on the items is ignored and logged as a
warning in the Evaluation Lambda's log. The exception is a method that is
invalid on the array, such as `HUNGARIAN`, which needs a list of objects. That
method is removed with an `ERROR` log line and the items' method is used.

```yaml
ENDORSEMENTS:
  type: array
  x-aws-idp-evaluation-method: EXACT   # compares each endorsement code exactly
  items:
    type: string
```

### Understanding Threshold vs Match-Threshold

The evaluation framework uses **two different threshold concepts** depending on the field type:

#### For Regular Fields (String, Number, Object):
Use `x-aws-idp-evaluation-threshold` to control how closely values must match:

```yaml
vendor_name:
  type: string
  x-aws-idp-evaluation-method: FUZZY
  x-aws-idp-evaluation-threshold: 0.85  # 85% similarity required
```

> **The 0.0–1.0 range is a convention, not a constraint.** Nothing validates the
> number: `50` and `-1` are both accepted by the configuration models, by
> `idp-cli config-validate`, and by the mapper, which passes the value straight
> through to the comparator as a float. A threshold written as a percentage —
> `50` where `0.5` was meant — is the realistic mistake, and its symptom is that
> *every* comparison for that field falls below the bar, so the field scores 0 on
> every document. That reads like an extraction failure rather than a
> configuration error, so check the threshold before investigating extraction.

#### For Structured Arrays (List[Object] with HUNGARIAN):
Use `x-aws-idp-evaluation-match-threshold` to control item pairing:

```yaml
CityTaxes:
  type: array
  x-aws-idp-evaluation-match-threshold: 0.8  # 80% match for optimal pairing
  items:
    type: object
    properties:
      city: 
        type: string
      tax_amount:
        type: number
```

**Why the distinction?**
- **Regular threshold**: Applied to individual field comparisons
- **Match threshold**: Applied to Hungarian algorithm's optimal item pairing logic

**Using the wrong threshold type is not caught when the config is saved**, and
the two directions fail differently:

- `x-aws-idp-evaluation-match-threshold` on a field that is *not* a structured
  array is accepted and then **silently dropped**. No log line is emitted, and
  the field's comparator runs at its own built-in threshold instead of yours.
- `x-aws-idp-evaluation-threshold` on a structured array raises an error **when
  the evaluation runs**, not when the configuration is saved, so the Evaluation
  step for that document fails rather than the config being rejected.

**UI Behavior**:
- When you select an array field with object items in the configuration UI
- And choose HUNGARIAN method
- The UI automatically shows "Match Threshold" instead of "Evaluation Threshold"
- The dropdown offers only the methods that suit the selected field type, so the
  editor cannot produce an incompatible method/field combination. A config
  written by hand, or submitted through the API or CLI, can — see
  [Method Compatibility Rules](#method-compatibility-rules) for what happens then.

### Method Compatibility Rules

Different evaluation methods work with different field types:

| Method | Compatible Types | Threshold |
|--------|-----------------|----------|
| EXACT | String, Number, Integer, Boolean | `evaluation-threshold` (optional) |
| NUMERIC_EXACT | Number, Integer, String | `evaluation-threshold` (optional; acts as a tolerance) |
| FUZZY | String | `evaluation-threshold` (optional) |
| LEVENSHTEIN | String | `evaluation-threshold` (optional) |
| SEMANTIC | String, Object | `evaluation-threshold` (optional) |
| DATE | String | `evaluation-threshold` (optional); tune with `evaluation-method-config` |
| LLM | String, Object. On a structured array it is ignored, with a warning, and on a field inside one it is downgraded to the field's type default unless `x-aws-idp-evaluation-allow-llm-in-list: true` is set | `evaluation-threshold` (optional) |
| HUNGARIAN | Array[Object] ONLY | `evaluation-match-threshold` (optional; defaults to 0.8) |

Every threshold above is optional. Omitting one is accepted and the comparator
falls back to its own default — it is not reported as a missing required value.

**Amounts in non-ASCII digits.** `NUMERIC_EXACT` reads amounts written in Arabic-Indic,
Persian, Devanagari and full-width digits, in their usual formats, when the field is
declared `"type": "string"`: `"١٬٢٥٠٫٠٠"` matches `"1,250.00"`. A field declared
`"type": "number"` is converted with `float()` first, which reads bare digits such as
`"١٢٥٠"` but not their separators, so `"١٬٢٥٠٫٠٠"` scores `0.0` there. Declare amount
fields `"type": "string"` for documents that write them in other scripts.

**How a mismatch is handled**:

- The **configuration editor** filters the method dropdown by the selected field
  type, so it will not let you pick HUNGARIAN for a non-array field, or another
  method for a structured array.
- A **config written by hand, or submitted through the API or the CLI, is
  accepted anyway.** The configuration models take it, and `idp-cli
  config-validate` reports it as valid.
- The incompatibility is detected only **when the evaluation runs**, and the
  finding is not fatal: the mismatch is written to the Evaluation Lambda's
  CloudWatch log at `ERROR` level, the method is removed from the field, and
  evaluation then **continues** and picks a comparator by inferring one from the
  field's type and name. So the document is scored, the scores are reported
  normally, and the comparator that produced them is not the one you configured.
  A single `ERROR` line in the Lambda log is the only signal.
- An **unrecognised** method value never reaches that check at all — see
  [Attribute-Specific Evaluation Methods](#attribute-specific-evaluation-methods)
  above for how the value itself is matched.

Because a mismatch degrades silently rather than failing, prefer the
configuration editor when choosing methods, and if you edit the schema directly,
check the Evaluation Lambda log for `ERROR` lines after the first document.

## Attribute Processing and Evaluation

The evaluation framework automatically processes nested structures by flattening them into individual evaluable fields:

### Group Attribute Processing

Group attributes are flattened using dot notation:
- `Account Holder Address.Street Number` (evaluated with FUZZY method)
- `Account Holder Address.City` (evaluated with FUZZY method)
- `Account Holder Address.State` (evaluated with EXACT method)

### List Attribute Processing

List attributes are processed by creating individual evaluations for each array item:
- `Transactions[0].Date` (evaluated with FUZZY method)
- `Transactions[0].Amount` (evaluated with NUMERIC_EXACT method)
- `Transactions[1].Date` (evaluated with FUZZY method)
- `Transactions[1].Amount` (evaluated with NUMERIC_EXACT method)
- And so on for each transaction in the list...

### Evaluation Reports for Nested Structures

The evaluation reports provide detailed breakdowns for all nested attributes:

**Group Attribute Results:**
```
| Status | Attribute | Expected | Actual | Confidence | Score | Method | Reason |
| :----: | --------- | -------- | ------ | :--------: | ----- | ------ | ------ |
| ✅ | Account Holder Address.Street Number | 123 | 123 | 0.95 | 1.00 | FUZZY | Exact match |
| ✅ | Account Holder Address.City | Seattle | Seattle | 0.88 | 1.00 | FUZZY | Exact match |
| ❌ | Account Holder Address.State | WA | Washington | 0.82 | 0.00 | EXACT | Values do not match exactly |
```

**List Attribute Results:**
```
| Status | Attribute | Expected | Actual | Confidence | Score | Method | Reason |
| :----: | --------- | -------- | ------ | :--------: | ----- | ------ | ------ |
| ✅ | Transactions[0].Date | 01/15/2024 | 01/15/2024 | 0.94 | 1.00 | FUZZY | Exact match |
| ✅ | Transactions[0].Amount | -25.00 | -25.00 | 0.92 | 1.00 | NUMERIC_EXACT | Exact numeric match |
| ✅ | Transactions[1].Description | Coffee Shop | Starbucks Coffee | 0.85 | 0.88 | SEMANTIC | Semantically similar |
```

### Evaluation Metrics for Complex Documents

For documents with nested structures, the evaluation framework provides comprehensive metrics at multiple levels:

1. **Overall Document Metrics**: Aggregate accuracy across all attributes (simple, group, and list)
2. **Section-Level Metrics**: Performance within each document section
3. **Attribute-Level Metrics**: Individual performance for each flattened attribute
4. **Group-Level Insights**: Summary statistics for related attributes within groups
5. **List-Level Analysis**: Pattern analysis across list items (e.g., transaction accuracy trends)

This multi-level analysis helps identify specific areas for improvement, such as:
- Consistent issues with certain group attributes (e.g., address parsing)
- Performance degradation with larger transaction lists
- Specific list item attributes that frequently fail evaluation

## Document Split Classification Metrics

In addition to extraction accuracy evaluation, the framework now includes document split classification metrics to assess how accurately documents are classified and split into sections. This provides a comprehensive evaluation of both **what** was extracted and **how** documents were classified and organized.

https://github.com/user-attachments/assets/289cc6a7-3d83-488b-a4b1-4b749858cd9e


### Overview

Document split classification metrics evaluate three key aspects:

1. **Page-Level Classification**: Accuracy of classifying individual pages
2. **Document Split Grouping**: Accuracy of grouping pages into sections
3. **Page Order Preservation**: Accuracy of maintaining correct page order within sections

These metrics are calculated by comparing the `document_class` and `split_document.page_indices` fields in each section's result JSON.

### Three Types of Accuracy

#### 1. Page Level Accuracy
**Purpose**: Measures how accurately individual pages are classified, regardless of how they're grouped into sections.

**Calculation**: For each page index across all sections, compare the expected `document_class` with the predicted `document_class`.

**Use Case**: Identify if pages are being assigned to the correct document types.

**Example**:
```
Expected: Page 0 → Invoice, Page 1 → Invoice, Page 2 → Receipt
Predicted: Page 0 → Invoice, Page 1 → Receipt, Page 2 → Receipt
Result: 2/3 pages correct = 66.7% accuracy
```

#### 2. Split Accuracy (Without Page Order)
**Purpose**: Measures whether pages are correctly grouped into sections with the right classification, regardless of page order.

**Calculation**: For each expected section, check if any predicted section has:
- The same set of page indices (as a set, order doesn't matter)
- The same `document_class`

Both conditions must be met for a section to be marked as correct.

**Use Case**: Verify that pages belonging together are kept together, even if their order might vary.

**Example**:
```
Expected Section A: Class=Invoice, Pages={0, 1, 2}
Predicted Section X: Class=Invoice, Pages={2, 0, 1}  ✅ Match (same set)

Expected Section B: Class=Receipt, Pages={3, 4}
Predicted Section Y: Class=Receipt, Pages={3, 4}  ✅ Match

Expected Section C: Class=Payslip, Pages={5}
Predicted Section Z: Class=Invoice, Pages={5}  ❌ No match (wrong class)

Result: 2/3 sections correct = 66.7% accuracy
```

#### 3. Split Accuracy (With Page Order)
**Purpose**: Most strict evaluation - measures correct grouping with exact page order preservation.

**Calculation**: Same as "Without Order" but the page indices list must match exactly (same pages, same order).

**Use Case**: Verify that multi-page sections maintain correct page sequence.

**Example**:
```
Expected Section A: Class=Invoice, Pages=[0, 1, 2]
Predicted Section X: Class=Invoice, Pages=[0, 1, 2]  ✅ Match (exact order)

Expected Section B: Class=Receipt, Pages=[3, 4]
Predicted Section Y: Class=Receipt, Pages=[4, 3]  ❌ No match (wrong order)

Result: 1/2 sections correct = 50% accuracy
```

### Seeing which pages were misclassified (Web UI)

The three accuracies above tell you *how much* classification went wrong. Where
a document has ground truth, the Web UI tells you *where* — annotated onto the
class values you are already looking at, rather than in a separate report you
have to cross-reference.

**Document Sections and Document Pages tables.** A section or page whose class
disagrees with ground truth carries a **Class mismatch** alert beside its
Class/Type value. Hovering it shows what ground truth expects, what this run
assigned, and the page range involved. Nothing is added to a row that matches,
and nothing at all is added for a document with no ground truth. The alert also
appears on the edit page's section editor, next to the section's class. A class is
corrected with **More Actions › Edit Page Grouping** on the document page.

A section's verdict is derived from **its pages**, not by pairing it with a
ground-truth section. When the split itself is wrong there is no single
counterpart section to compare against, but every page still has a ground-truth
class — so a section that merged two ground-truth sections reports *both*
classes it spans ("Section spans more than one ground-truth class") instead of
an unhelpful "no match". A section is flagged even when one of the classes it
spans equals its own, because in that case the boundary is what is wrong.

**The edit page's Visual Editor tab** (opened with **Edit Data** in a section row's **⋮**
menu, or **View Data** for a read-only role). The class comparison appears above the field list on any
document that has an evaluation baseline — the class this run
assigned, the class ground truth expects, and a match/mismatch verdict. Both
values are shown whether or not they agree.

It is **not** behind the **Show Evaluation** toggle. That toggle defaults to off
and only appears once the evaluation status resolves, so gating the class verdict
with it made the headline signal invisible in the place people go looking for it.
The baseline is loaded whenever one exists, so the single line costs nothing;
the toggle still controls the noisier per-field scores and reasons.

It reads the same `evaluation/results.json` the field-level comparison loads, and
falls back to the baseline file's own `document_class.type` for a document with
no page-level comparison. On a document with no baseline nothing is shown, since
there is no expected class to compare against.

Why this matters when reading scores: a misclassified page was extracted against
the **wrong schema**, so its low extraction score is a symptom, not the cause.
Fixing the classification first avoids tuning extraction prompts against a
document the pipeline was never reading as the right type. Both the hover and the
edit page's Visual Editor tab say so inline.

Page numbers shown are 1-based, matching the page viewer. (Internally
`page_indices` in `results.json` are 0-based — computed as
`page_id - min(page_id)` — so the UI converts them.) A page ground truth says
nothing about is left unannotated rather than flagged: an incomplete baseline is
not a misclassification.

### Report Structure

Document split metrics are integrated into the unified evaluation report:

```markdown
# Evaluation Report

## Summary
**Document Split Classification:**
- Page Level Accuracy: 🟢 85/100 pages [████████████████░░░░] 85%
- Split Accuracy (Without Order): 🟡 15/20 sections [███████████████░░░░░] 75%
- Split Accuracy (With Order): 🟠 12/20 sections [████████████░░░░░░░░] 60%

**Document Extraction:**
- Match Rate: 🟢 145/150 attributes matched [███████████████████░] 97%
- Precision: 0.97 | Recall: 0.95 | F1 Score: 🟢 0.96

## Overall Metrics

### Document Split Classification Metrics
| Metric | Value | Rating |
| page_level_accuracy | 0.8500 | 🟡 Good |
| split_accuracy_without_order | 0.7500 | 🟡 Good |
| split_accuracy_with_order | 0.6000 | 🟠 Fair |

### Document Extraction Metrics
| Metric | Value | Rating |
| precision | 0.9700 | 🟢 Excellent |
| recall | 0.9500 | 🟢 Excellent |
| f1_score | 0.9600 | 🟢 Excellent |
```

### Data Structure Requirements

For doc split metrics to be calculated, each section's result JSON must include:

```json
{
  "document_class": {
    "type": "Invoice"
  },
  "split_document": {
    "page_indices": [0, 1]
  },
  "inference_result": {
    // Extracted attributes
  }
}
```

- Page indices are **0-based** and **may be non-sequential**
- Missing or null fields are handled gracefully (treated as "Unknown" class or empty page list)

## Setup and Usage

### Step 1: Creating Baseline Data

Creating accurate baseline data is the foundation of the evaluation framework. There are two main approaches:

### Method 1: Use Existing Processing Results (Using Use As Evaluation Baseline)

1. Process documents through the GenAIIDP solution
2. Review the output in the web UI
3. Make any necessary corrections
4. For documents with satisfactory results, choose **Use As Evaluation Baseline** in the document page's **More Actions** menu
5. The system will asynchronously copy all processing results to the baseline bucket
6. The document status will update to indicate baseline availability:
   - BASELINE_COPYING: Copy operation in progress
   - BASELINE_AVAILABLE: Document successfully copied to baseline
   - BASELINE_ERROR: Error occurred during the copy operation

### Method 2: Create Baseline Data Manually

**Important:** Baselines must follow the correct directory structure:
- Create a directory named after your document (e.g., `invoice.pdf/`)
- Inside, create a `sections/1/` subdirectory
- Place your `result.json` file in `sections/1/`
- Upload the entire directory structure to the baseline bucket

**Best Practices for Creating Baseline Files:**

The easiest way to create accurate baseline files is to start with processed results:

1. **Option A: Use Processed Results as Template**
   - Process your document through the GenAIIDP solution first
   - Download the results from the OutputBucket
   - Locate the `sections/1/result.json` file in the output
   - Find the `inference_result` section within that file
   - Use this as your baseline template, making any necessary corrections
   - The `inference_result` contains the extracted attributes in the correct format

2. **Option B: Use the Solution UI**
   - Process your document through the GenAIIDP solution
   - In the Web UI, navigate to the processed document
   - Choose **Edit Data** in a section row's **⋮** menu to review the extracted results
   - Correct any errors directly in the UI
   - Export or copy the corrected data to create your baseline
   - This ensures your baseline matches the exact structure expected by the evaluation framework

**Manual Steps:**

1. Create the directory structure following the pattern: `<document-name>/sections/1/`
2. Create a `result.json` file with extracted attributes in the correct format (using one of the methods above)
3. Upload the complete directory structure to the baseline bucket

**Example structure to upload:**
```
invoice.pdf/
└── sections/
    └── 1/
        └── result.json
```

**Example result.json content:**
```json
{
  "inference_result": {
    "Invoice Number": "INV-2024-001",
    "Invoice Date": "2024-01-15",
    "Total Amount": "$1,250.00",
    "Vendor Name": "Acme Corp"
  }
}
```

### Understanding the Baseline Structure

All baselines must follow this directory structure in your S3 baseline bucket:

```
baseline-bucket/
├── document1.pdf/
│   └── sections/
│       └── 1/
│           └── result.json    # Baseline for document1.pdf
├── document2.pdf/
│   └── sections/
│       └── 1/
│           └── result.json    # Baseline for document2.pdf
└── subfolder/
    └── document3.pdf/
        └── sections/
            └── 1/
                └── result.json  # Baseline for subfolder/document3.pdf
```

**Key Structure Rules:**
- Directory name matches the document filename (e.g., `invoice.pdf/`)
- Contains a `sections/1/` subdirectory
- The `result.json` file contains the inference results in this format:

```json
{
  "inference_result": {
    "Invoice Number": "INV-2024-001",
    "Invoice Date": "2024-01-15",
    "Total Amount": "$1,250.00",
    "Vendor Name": "Acme Corp"
  }
}
```

### Step 2: Viewing Evaluation Reports

Once documents are processed with baselines:

1. In the Web UI, select a document from the Documents list
2. Choose **Reports › Evaluation Report** in the document page's action bar (it is
   disabled, with the reason, when the document has no evaluation report)
3. The report displays:
   - Section classification accuracy
   - Field-by-field comparison with visual indicators (✅/❌)
   - Analysis of differences with detailed reasons
   - Overall accuracy assessment with color-coded metrics (🟢 Excellent, 🟡 Good, 🟠 Fair, 🔴 Poor)
   - Progress bar visualizations for match rates
   - Comprehensive metrics and performance ratings
   - Confidence scores (if assessment is enabled)

## Best Practices

### Baseline Management
- **Start with high-quality baselines**: Use processed results from the UI and correct any errors before creating baselines
- **Maintain baseline consistency**: Ensure all baseline files follow the correct directory structure
- **Version your baselines**: Keep different baseline sets for different document versions or testing scenarios

### Evaluation Strategy

- **Enable auto-evaluation during testing/tuning phases**: Get immediate feedback on accuracy
- **Disable auto-evaluation in production**: Reduce costs by evaluating only when needed
- **Use evaluation reports to**:
  - Compare different processing patterns
  - Test effects of prompt changes
  - Monitor accuracy over time
  - Identify areas for improvement

### Configuration Best Practices

- **Choose appropriate evaluation methods**: Match methods to your data types (EXACT for IDs, FUZZY for names, SEMANTIC for descriptions)
- **Set realistic thresholds**: Start from the defaults (0.7 for `FUZZY`, and the per-type defaults in [Comparator Inference Rules](#comparator-inference-rules)) and raise a field's threshold only where a near-match should count as wrong; no measurement in this repository supports a stricter starting value such as 0.9
- **Configure confidence tracking**: Leave `extraction.confidence.mode` at `separate` or `integrated` (not `off`) to get confidence scores in evaluation reports

## Automatic Field Discovery

The evaluation framework automatically discovers and evaluates fields that exist in the data but are not defined in the configuration:

- Detects fields present in actual results, expected results, or both
- A field with no `x-aws-idp-evaluation-method` gets its comparator from Stickler's type and field-name inference (see [Comparator Inference Rules](#comparator-inference-rules)), never from the `LLM` method
- Clearly marks discovered fields in the report
- Handles cases where fields are missing from either actual or expected results

This capability is valuable when:
- The complete schema is not yet fully defined
- You're handling variations in extraction outputs
- Identifying potential new fields to add to your configuration
- Ensuring comprehensive evaluation coverage

## Semantic vs LLM Evaluation

The framework offers two approaches for semantic evaluation:

- **SEMANTIC Method**: Uses embedding-based comparison with Bedrock Titan embeddings
  - Faster and more cost-effective than LLM-based evaluation
  - Provides similarity scores without explanations
  - Great for high-volume comparisons where speed is important
  - Configurable threshold for matching sensitivity
  
- **LLM Method**: Uses Bedrock Claude or other LLM models
  - Provides detailed reasoning for why values match or don't match
  - Better at handling implicit/explicit information differences
  - More nuanced understanding of semantic equivalence
  - Ideal for cases where understanding the rationale is important

## Metrics and Monitoring

The evaluation function publishes no accuracy metrics to CloudWatch, and the stack
defines no accuracy alarms. (Its CloudWatch metrics are the Bedrock request and token
metrics every Bedrock call publishes, made by fields using the `LLM` method.) Each
document's evaluation outcome is recorded as its
`EvaluationStatus` (listed below), the evaluation Lambda's log goes to CloudWatch
Logs, and the accuracy figures are written to the reporting bucket and queried
through the ReportingDatabase (see
[Aggregate Evaluation Analytics and Reporting](#aggregate-evaluation-analytics-and-reporting)),
which is where accuracy over time is tracked.

The framework calculates the following detailed metrics for each document and section:

**Extraction Accuracy Metrics.** Counts are derived directly from Stickler's row-level `field_comparisons` — one count per drilldown row the UI displays — with item-level rejected/missing/extra rows weighted by their leaf count so a truncated 5-item list and a partially-wrong 5-item list contribute the same leaf-normalized units. This means:

- **Precision**: Accuracy of positive predictions — `TP / (TP + FP)` where `FP = FA + FD`
- **Recall**: Coverage of actual positive cases — `TP / (TP + FN)`
- **F1 Score**: Harmonic mean of precision and recall — `2·TP / (2·TP + FP + FN)`
- **Accuracy**: Overall correctness — `(TP + TN) / (TP + FP + FN + TN)`
- **False Alarm Rate (FAR)**: Rate of hallucinated fields among true-negatives — `FA / (FA + TN)` (Stickler's `fa` = false alarm, distinct from `fd` = false discovery)
- **False Discovery Rate (FDR)**: Rate of wrong-value fields among positive predictions — `FD / (FD + TP)`
- **Weighted Overall Score**: Field-importance-weighted aggregate score

The distinction between `fa` (predicted a value where none was expected) and `fd` (predicted a wrong value where one was expected) matters because they represent different failure modes and warrant different remediations — FAR isolates hallucinations, FDR isolates wrong extractions.

**Historical data note:** runs recorded on v0.6.3–v0.6.6 predate this counting semantics and may show inflated or deflated section metrics on list-heavy configs; re-run those evaluations after upgrading for accurate comparison. See [issue #625](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/625).

**Document Split Classification Metrics:**
- **Page Level Accuracy**: Classification accuracy for individual pages
- **Split Accuracy (Without Order)**: Correct page grouping regardless of order
- **Split Accuracy (With Order)**: Correct page grouping with exact order
- **Total Pages**: Total number of pages evaluated
- **Total Splits**: Total number of document sections/splits evaluated
- **Correctly Classified Pages**: Count of pages with correct classification
- **Correctly Split Sections**: Count of sections with correct page grouping

The evaluation also tracks different evaluation statuses:
- **RUNNING**: Evaluation is in progress
- **COMPLETED**: Evaluation finished successfully
- **FAILED**: Evaluation encountered errors
- **TIMED_OUT**: Evaluation could not finish within the evaluation Lambda's time limit
- **NO_BASELINE**: No baseline data available for comparison
- **DISABLED**: Evaluation is switched off (`evaluation.enabled: false`) in the configuration the document was processed with, so no comparison was attempted
- **BASELINE_COPYING**: Process of copying document to baseline is in progress
- **BASELINE_AVAILABLE**: Document is available in the baseline
- **BASELINE_ERROR**: Error occurred during the baseline copy operation

## Aggregate Evaluation Analytics and Reporting

The solution includes a comprehensive analytics system that stores evaluation metrics in a structured database for advanced reporting and trend analysis.

### ReportingDatabase Overview

The evaluation framework automatically saves detailed metrics to an AWS Glue database (available from CloudFormation stack outputs as `ReportingDatabase`) containing three main tables:

#### 1. document_evaluations
Stores document-level metrics including:

**Extraction Metrics:**
- Document ID, input key, evaluation date
- Overall accuracy, precision, recall, F1 score
- False alarm rate, false discovery rate
- Weighted overall score
- Execution time performance metrics

**Document Split Classification Metrics:**
- Page level accuracy (double)
- Split accuracy without order (double)
- Split accuracy with order (double)
- Total pages (int)
- Total splits (int)
- Correctly classified pages (int)
- Correctly split without order (int)
- Correctly split with order (int)

#### 2. section_evaluations  
Stores section-level metrics including:
- Document ID, section ID, section type
- Section-specific accuracy, precision, recall, F1 score
- Section classification performance
- Evaluation timestamps

#### 3. attribute_evaluations
Stores detailed attribute-level metrics including:
- Document ID, section context, attribute name
- Expected vs actual values, match results
- Individual attribute scores and evaluation methods
- Detailed reasoning for matches/mismatches

### Querying Evaluation Results

You have two primary ways to analyze evaluation data:

#### Option 1: Agent Analytics (Recommended for Most Users)

The **Agent Analytics** feature in the Web UI provides a natural language interface to query and analyze evaluation results without writing SQL:

- **Natural Language Queries**: Ask questions like "Show me documents with accuracy below 80%" or "What attributes have the lowest match rates?"
- **Automatic SQL Generation**: The AI agent automatically writes optimized Athena queries based on your questions
- **Interactive Visualizations**: Generate charts, graphs, and tables to visualize evaluation trends
- **No SQL Knowledge Required**: Ideal for business users and analysts

Access Agent Analytics through the Web UI's "Document Analytics" section. For detailed guidance, see [`docs/agent-analysis.md`](./agent-analysis.md).

#### Option 2: Direct Athena SQL Queries

For advanced users and automated workflows, you can query the evaluation tables directly with Amazon Athena.

All evaluation data is partitioned by date and document for efficient querying:

```sql
-- Example: Find documents with low accuracy in the last 7 days
SELECT document_id, accuracy, evaluation_date 
FROM "your-database-name".document_evaluations 
WHERE evaluation_date >= current_date - interval '7' day 
  AND accuracy < 0.8
ORDER BY accuracy ASC;

-- Example: Analyze attribute-level performance trends
SELECT attribute_name, 
       COUNT(*) as total_evaluations,
       AVG(CASE WHEN matched THEN 1.0 ELSE 0.0 END) as match_rate,
       AVG(score) as avg_score
FROM "your-database-name".attribute_evaluations 
WHERE evaluation_date >= current_date - interval '30' day
GROUP BY attribute_name
ORDER BY match_rate ASC;

-- Example: Section type performance analysis
SELECT section_type,
       COUNT(*) as total_sections,
       AVG(accuracy) as avg_accuracy,
       AVG(f1_score) as avg_f1_score
FROM "your-database-name".section_evaluations
GROUP BY section_type
ORDER BY avg_accuracy DESC;

-- Example: Query doc split classification performance
SELECT document_id,
       page_level_accuracy,
       split_accuracy_without_order,
       split_accuracy_with_order,
       total_pages,
       total_splits,
       evaluation_date
FROM "your-database-name".document_evaluations
WHERE page_level_accuracy < 0.9
ORDER BY page_level_accuracy ASC;

-- Example: Compare doc split vs extraction accuracy
SELECT 
  AVG(page_level_accuracy) as avg_page_classification_accuracy,
  AVG(split_accuracy_without_order) as avg_split_grouping_accuracy,
  AVG(precision) as avg_extraction_precision,
  AVG(recall) as avg_extraction_recall,
  AVG(f1_score) as avg_extraction_f1
FROM "your-database-name".document_evaluations
WHERE evaluation_date >= current_date - interval '7' day;

-- Example: Identify documents with page classification issues
SELECT document_id,
       total_pages,
       correctly_classified_pages,
       page_level_accuracy,
       ROUND((total_pages - correctly_classified_pages), 0) as misclassified_pages
FROM "your-database-name".document_evaluations
WHERE page_level_accuracy < 1.0
ORDER BY misclassified_pages DESC;

-- Example: Analyze split accuracy trends over time
SELECT 
  DATE_TRUNC('day', evaluation_date) as eval_day,
  COUNT(*) as documents_evaluated,
  AVG(split_accuracy_without_order) as avg_split_accuracy_unordered,
  AVG(split_accuracy_with_order) as avg_split_accuracy_ordered
FROM "your-database-name".document_evaluations
WHERE evaluation_date >= current_date - interval '30' day
GROUP BY DATE_TRUNC('day', evaluation_date)
ORDER BY eval_day DESC;
```

### Analytics Notebook

The solution includes a comprehensive Jupyter notebook (`notebooks/misc/evaluation_reporting_analytics.ipynb`) that provides:

- **Automated Data Loading**: Connects to Athena and automatically loads partitions for all evaluation tables
- **Table Testing**: Validates connectivity and shows content summaries for document, section, and attribute evaluation tables
- **Multi-level Analysis**: Document, section, and attribute-level performance insights with detailed breakdowns
- **Visual Analytics**: Rich charts and graphs showing accuracy trends, problem areas, and performance distributions
- **Problem Identification**: Automatically flags low-performing documents, sections, and attributes requiring attention
- **Trend Analysis**: Historical accuracy tracking showing improvement/regression patterns over time
- **Configurable Filters**: Dynamic filtering by date ranges, document name patterns, and accuracy thresholds
- **Method Comparison**: Analysis of different evaluation methods and their effectiveness
- **Processing Time Analysis**: Correlation between execution time and accuracy performance

#### Key Analytics Features:

1. **Comprehensive Dashboard**: Interactive summary report with health indicators and top issues
2. **Problem Detection Reports**: 
   - Documents with lowest accuracy scores
   - Section types with poor performance 
   - Attributes with low match rates and common failure reasons
3. **Accuracy Trend Analysis**: Track same documents over time to identify improvement/regression patterns
4. **Processing Performance**: Analyze correlation between processing time and accuracy
5. **Method Effectiveness**: Compare different evaluation methods' performance and coverage
6. **Export Capabilities**: Save analysis results to CSV files for further analysis or reporting

#### Using the Analytics Notebook:

1. **Configuration**: Set your ReportingDatabase name, AWS region, and S3 output location for Athena
2. **Filter Setup**: Configure date range, document name filters, and accuracy thresholds
3. **Automated Analysis**: Run partition loading, table testing, and comprehensive reporting
4. **Interactive Updates**: Use `update_filters()` function to dynamically change parameters and re-run analyses
5. **Visual Insights**: Review generated charts and visualizations for patterns and trends
6. **Export Results**: Optional CSV export for stakeholder reporting and further analysis

#### Sample Analytics Use Cases:

- **Quality Monitoring**: Weekly accuracy assessments across all document types
- **Performance Tuning**: Identify which attributes or sections need prompt improvements
- **Trend Tracking**: Monitor if recent changes improved or degraded accuracy
- **Method Optimization**: Compare evaluation methods to select the most effective approach
- **Problem Prioritization**: Focus improvement efforts on consistently problematic areas

### Data Retention and Partitioning

- Evaluation data is automatically partitioned by year/month/day/document for efficient querying
- Data retention follows the stack's `DataRetentionInDays` parameter
- Partitions are automatically loaded when using the analytics notebook
- Historical data enables long-term trend analysis and accuracy monitoring

### Best Practices for Analytics

1. **Regular Monitoring**: Use the analytics notebook weekly to identify accuracy trends
2. **Threshold Tuning**: Adjust accuracy thresholds based on your use case requirements
3. **Pattern Recognition**: Look for patterns in low-performing document types or sections
4. **Comparative Analysis**: Compare performance across different prompt configurations
5. **Automated Alerts**: No accuracy metric reaches CloudWatch, so an alert has to start from a scheduled query against the ReportingDatabase

## Evaluation Engine

Evaluation is powered entirely by the [Stickler](https://github.com/awslabs/stickler) library via `service.py`. (The pre-Stickler custom-comparator engine, formerly `service_legacy.py` / `comparator.py`, has been removed.)

All existing configurations are compatible through the `SticklerConfigMapper`, which translates IDP evaluation extensions to Stickler format transparently.

### What Changed

1. **Backend Engine**: Stickler for structured comparison instead of custom comparators
2. **Field Weighting**: New capability for business-critical fields (`x-aws-idp-evaluation-weight`)
3. **Dynamic Schema Generation**: Auto-generate schemas from baseline data when configuration is missing
4. **Type Coercion**: Automatic type conversion for baseline data compatibility
5. **Weighted Scores**: New `weighted_overall_score` metric in evaluation results
6. **Enhanced Error Handling**: Graceful degradation with zero-metric results for failed section evaluations

### What Stayed the Same

1. **API**: Same `evaluate_document()` and `evaluate_section()` methods
2. **Configuration Format**: Same JSON Schema with evaluation extensions
3. **Report Format**: Same Markdown and JSON outputs
4. **Evaluation Methods**: Same EXACT, FUZZY, NUMERIC_EXACT, SEMANTIC, LLM, HUNGARIAN
5. **Assessment Integration**: Same confidence score display in reports
6. **Analytics Database**: Same table structure and querying capabilities

### Migration Checklist

✅ **No Action Required** - Existing configurations work with Stickler service automatically

✅ **Optional Enhancements**:
- Add `x-aws-idp-evaluation-weight` to critical fields for business-aligned scoring
- Review auto-generated schema warnings in logs and create explicit configs
- Test type coercion with your baseline data format

✅ **Validation**:
- Run evaluation on sample documents to verify results
- Review evaluation reports for accuracy and completeness
- Check CloudWatch logs for any warnings or errors

### Stickler Version Information

The solution installs Stickler from PyPI (`stickler-eval==1.1.0`, pinned in
`lib/idp_common_pkg/pyproject.toml`). The resolved version is
exposed at runtime via
`idp_common.evaluation.stickler_version.STICKLER_VERSION` — derived from
`importlib.metadata.version("stickler-eval")` so environment drift and
pin/constant drift fail loudly instead of silently disagreeing.
- **Repository**: https://github.com/awslabs/stickler
- **PyPI**: https://pypi.org/project/stickler-eval/

## When a section fails to evaluate

A section that could not be evaluated at all — as distinct from one that was
[excluded](#excluded-sections-in-evaluation) or scored badly — is reported with
an **⚠️ EVALUATION FAILED** block naming the cause, and its metrics are zeroed.

Each failure carries a `failure_type` in the section's metrics, and the report's
remediation follows it:

| `failure_type` | Cause | What to do |
|---|---|---|
| `missing_schema_configuration` | The class is absent from the `evaluation` schema and no baseline data was available to infer one | Add the class to the config, or pass baseline data |
| `empty_nested_object` | A nested object in the schema has no properties | Give it at least one property, or remove it |
| `extraction_parsing_failed` | The model's extraction output was not parseable JSON | Check for truncation (`max_tokens`) or commentary around the JSON; re-extract |
| `baseline_data_validation_error` | The baseline values' types disagree with the schema | Fix the baseline, or widen the schema field type |
| `schema_configuration_error` | Any other schema/config error | Review the schema against the reported error |
| `unexpected_error` | Anything else | Read the reported error |

Two things worth knowing when reading such a block:

- **The zeros mean "not scored", not "scored zero".** They are placeholders for
  a section that was never evaluated, so they look alarming next to a healthy
  document-level score. They do still count against the document-level
  aggregates, which is why the block is prominent.
- A results file written before `failure_type` existed shows the failure reason
  with no "How to fix" list. That is deliberate: remediation for the wrong cause
  is worse than none.

## Excluded Sections in Evaluation

If a document class is marked with
`x-aws-idp-exclude-from-processing: true` (see
[Excluding Static Pages in the Classification docs](classification.md#excluding-static-pages-eg-instructions-legal-boilerplate)),
`EvaluationService.evaluate_document` treats matching sections
specially so they don't distort accuracy metrics.

### How excluded sections are handled

- Excluded sections are **filtered out of the section-pairing step** —
  they are never matched against baseline sections and therefore never
  contribute precision/recall/F1 noise.
- Each excluded section is captured in
  `DocumentEvaluationResult.excluded_sections` as a dict:

  ```python
  {
      "section_id": "1",
      "classification": "PassportApplicationInstructions",
      "page_ids": ["1", "2", "3", "4"],
      "exclusion_reason": "instructions",
  }
  ```

- The evaluation markdown report gets a dedicated **"Excluded Sections
  (Not Evaluated)"** table listing each skipped section so reviewers
  see exactly what was intentionally omitted. Nothing is dropped
  silently.
- Classification split metrics (`page_level_accuracy`,
  `split_accuracy_*`) still consider all sections — the exclusion
  only removes sections from the per-section attribute-accuracy
  comparison.

### Example markdown report snippet

```markdown
## Excluded Sections (Not Evaluated)

| Section ID | Classification                    | Pages         | Reason        |
|------------|-----------------------------------|---------------|---------------|
| 1          | PassportApplicationInstructions   | 1, 2, 3, 4    | instructions  |

## Overall Accuracy
(computed from the 1 remaining active section — excluded section
is not counted)
...
```

### Rationale

Excluded sections carry no extractable fields by definition, so pairing
them against (typically empty) baseline sections would either:

- Spuriously depress recall if baseline had omitted them (there's
  "nothing to find"), or
- Spuriously inflate recall if baseline included empty placeholders.

Filtering at the pairing step avoids both artefacts while the
annotation table preserves full auditability.

See the end-to-end demo at
`notebooks/usecase-specific-examples/ds11-passport-application/demo.ipynb`.

## A failed evaluation does not discard the document

Evaluation is a **measurement** step: by the time it runs, OCR, classification,
extraction, assessment and summarization have all succeeded and their output
objects are written. So an evaluation failure is caught and the document
continues to the normal end of the workflow with an honest
`EvaluationStatus` (`FAILED` or `TIMED_OUT`) rather than failing the execution
and throwing away that work.

Three things make that true:

- **A timeout is retried once, not eight times.** An evaluation Lambda timeout is
  *deterministic* — the document needs more time than the function has, so every
  retry burns another full timeout and fails identically. Under the
  transient-error retry policy (8 attempts at 2.5× backoff) one such document
  would hold a workflow-concurrency slot for **~5.2 hours** before failing.
  Genuinely transient faults (throttling, Lambda service errors) still get the
  full retry budget. This policy now applies to **every** Lambda task state in the
  workflow, not just evaluation — see
  [Step Functions Retry Configuration](./configuration.md).
- **Failures are recorded, not silently swallowed.** The caught error routes
  through a step that stamps the evaluation status, so a document whose
  evaluation timed out shows `TIMED_OUT` instead of sitting at `RUNNING`
  indefinitely.
- **A failure inside the failure recorder is survivable too.** If that
  status-stamping step itself fails, its error is captured under
  `$.RecordFailureError` and a `Pass` state rebuilds the `{ document: ... }`
  envelope the remaining states read. Discarding the state's output instead
  (`ResultPath: null`) left the bare document at `$`, so the next state's
  `$.document` could not resolve and raised `States.Runtime` — which no `Catch`
  intercepts, failing the execution and throwing away the fully processed
  document at the very last step.

A transient failure inside evaluation is retried rather than scored. When reading a
section's extraction result, the document, or the baseline from S3 is throttled,
answered with a 5xx or times out, and when an `LLM`-method judge call fails with a
throttle that outlasted the Bedrock client's retries, a bare HTTP 5xx or a read
timeout, the evaluation step fails with `TransientError` without recording a failed
evaluation, and the state machine retries it with its usual backoff
([Step Functions Retry Configuration](./configuration.md#step-functions-retry-configuration)).
So such a failure no longer appears as fields scored as misses or a judge score of
0.0. If the retries run out, the evaluation is recorded as `FAILED` and the document
keeps its results. A missing object or an unreadable file keeps its existing outcome,
and a judge error a retry cannot fix (a request Bedrock rejects, a reply that is not
JSON) still scores the field 0.0.

The Bedrock client's retries also stop inside the evaluation Lambda's timeout. A
judge call that starts late in the invocation under sustained throttling waits
less between attempts and fails with `TransientError` in time to be retried,
rather than running past the timeout and being recorded as `TIMED_OUT`.

If you see `TIMED_OUT`, the document's extraction results are intact — only its
score is missing. Re-run evaluation for that document after reducing the
comparison work (see the warning about `LLM` methods inside lists, above). In a
Test Studio run the document counts as a failed file, the same as `FAILED`, so
the run finishes `PARTIAL_COMPLETE` with metrics over the documents that were
scored.

## Troubleshooting Evaluation Issues

Common issues and resolutions:

1. **Missing Baseline Data**
   - Verify baseline files exist in the baseline bucket
   - Check that baseline filenames match the input document keys
   - Ensure baseline files are valid JSON

2. **Evaluation Failures**
   - Check Lambda function logs for error details
   - Verify that the evaluation model is available in your region
   - The evaluation Lambda already runs with Lambda's maximum timeout of 15 minutes, so a timeout cannot be fixed by raising it. Reduce the work instead; the usual cause is fields using the `LLM` method, each of which makes a model call

3. **Low Accuracy Scores**
   - Review document quality and OCR results
   - Examine prompt configurations for classification and extraction
   - Check for processing errors in the workflow execution

4. **Analytics Database Issues**
   - Ensure the ReportingDatabase is accessible from your AWS account
   - Check that evaluation results are being written to the reporting bucket
   - Verify Athena permissions for querying Glue tables
   - Use "MSCK REPAIR TABLE" in Athena to refresh partitions if needed

5. **Stickler Dependency Issues**
   - Ensure Stickler is installed: `pip install -e '.[evaluation]'`
   - Verify installation: `python -c "from stickler import StructuredModel; print('OK')"`
   - Check version: See `lib/idp_common_pkg/idp_common/evaluation/stickler_version.py`
   - Review Stickler documentation: https://github.com/awslabs/stickler

6. **Type Coercion Warnings**
   - Check Lambda logs for type coercion messages
   - Verify baseline data types match schema expectations
   - Update schema to match baseline format if needed
   - Test with representative documents before production

7. **Auto-Generated Schema Warnings**
   - Look for WARNING level logs about auto-generated schemas
   - Create explicit configuration for production document classes
   - Review generated schema structure in logs
   - Test explicit config before disabling auto-generation

8. **A test run completed with no accuracy figures**
   - Check whether `evaluation.enabled` is `false` in the configuration profile
     the run used. Its documents carry `EvaluationStatus=DISABLED`, the run
     completes, and its cost and timing are reported, but nothing was scored —
     turn evaluation on and run the test set again
   - Otherwise the test set had no published ground truth to score against,
     which the results page says instead