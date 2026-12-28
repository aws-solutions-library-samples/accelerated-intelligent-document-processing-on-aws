---
title: "JSON Schema Migration Guide"
description: "JSON Schema format guide and legacy migration details"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# JSON Schema Migration Guide

## Overview

Starting with version 0.3.21, the GenAI IDP solution uses **JSON Schema** format for document class definitions instead of the legacy custom format. This provides:

- ✅ **Industry standard** format with broad tooling support
- ✅ **Better validation** using standard JSON Schema validators
- ✅ **Improved documentation** through self-describing schemas
- ✅ **Backward compatibility** - automatic migration of legacy configurations


https://github.com/user-attachments/assets/ee817858-8285-4087-9b25-2c7c5bea65df


## Format Comparison

### Legacy Format (Pre-0.3.21)

```yaml
classes:
  - name: Payslip
    description: An employee wage statement
    attributes:
      - name: YTDNetPay
        description: Year-to-date net pay amount
        attributeType: simple
        evaluation_method: NUMERIC_EXACT
      
      - name: CompanyAddress
        description: Complete business address
        attributeType: group
        evaluation_method: LLM
        groupAttributes:
          - name: Street
            description: Street address
          - name: City
            description: City name
      
      - name: Deductions
        description: List of deductions
        attributeType: list
        listItemTemplate:
          itemDescription: A single deduction
          itemAttributes:
            - name: Type
              description: Deduction type
            - name: Amount
              description: Deduction amount
```

### JSON Schema Format (0.3.21+)

```yaml
classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: Payslip
    x-aws-idp-document-type: Payslip
    type: object
    description: An employee wage statement
    properties:
      YTDNetPay:
        type: string
        description: Year-to-date net pay amount
        x-aws-idp-evaluation-method: NUMERIC_EXACT
      
      CompanyAddress:
        type: object
        description: Complete business address
        x-aws-idp-evaluation-method: LLM
        properties:
          Street:
            type: string
            description: Street address
          City:
            type: string
            description: City name
      
      Deductions:
        type: array
        description: List of deductions
        x-aws-idp-list-item-description: A single deduction
        items:
          type: object
          properties:
            Type:
              type: string
              description: Deduction type
            Amount:
              type: string
              description: Deduction amount
```

## Migration Mapping

### Field Name Mapping

| Legacy Field | JSON Schema Field | Notes |
|-------------|-------------------|-------|
| `name` | `$id` and `x-aws-idp-document-type` | Document class name |
| `description` | `description` | Same field name |
| `attributes` | `properties` | List → Object |
| `attributeType: simple` | `type: string` | Simple values are strings |
| `attributeType: group` | `type: object` with `properties` | Nested object |
| `attributeType: list` | `type: array` with `items` | Array of items |
| `groupAttributes` | `properties` (nested) | Object properties |
| `listItemTemplate` | `items` | Array item schema |
| `itemAttributes` | `items.properties` | Properties of array items |
| `itemDescription` | `x-aws-idp-list-item-description` | AWS IDP extension |
| `evaluation_method` | `x-aws-idp-evaluation-method` | AWS IDP extension |
| `confidence_threshold` | `x-aws-idp-confidence-threshold` | AWS IDP extension |
| `prompt_override` | `x-aws-idp-prompt-override` | AWS IDP extension |

### Type Mapping

| Legacy Type | JSON Schema Type |
|------------|------------------|
| `attributeType: simple` | `type: string` |
| `attributeType: group` | `type: object` |
| `attributeType: list` | `type: array` |

## Automatic Migration

The solution automatically migrates legacy configurations to JSON Schema format:

### When Migration Happens

1. **Every read of a legacy configuration** - When a configuration whose `classes` (or `policy_classes`) are in the legacy format is loaded from DynamoDB, they are converted to JSON Schema in memory before anything uses them
2. **Persisted when the configuration is next saved** - The read does not write the converted form back; the stored item keeps the legacy format until the configuration is saved (for example from the configuration editor or with `idp-cli config-upload`), which writes JSON Schema
3. **No-op once converted** - A configuration already in JSON Schema format is read directly

### Migration Behavior

- ✅ **Non-destructive** - Legacy data is preserved during migration
- ✅ **Idempotent** - Won't re-migrate already migrated data
- ✅ **Transparent** - Happens automatically without user intervention
- ✅ **Logged** - Migration activity logged to CloudWatch

### Migration Logs

The conversion is logged by whichever Lambda function reads the configuration. The
web UI's configuration reads go through the configuration resolver in the API
resolvers nested stack, whose log group takes CloudFormation's generated name
(`<STACK>-APIRESOLVERSTACK-<ID>-ConfigurationResolverFunctionLogGroup-<ID>`, with no
leading `/`), so find it by prefix first:

```bash
aws logs describe-log-groups --region <REGION> \
  --log-group-name-prefix '<STACK>-APIRESOLVERSTACK-' \
  --query 'logGroups[].logGroupName' --output text | tr '\t' '\n' | grep ConfigurationResolver
aws logs tail <LOG_GROUP_NAME> --region <REGION> --follow
```

Look for, where `<TYPE>` is the stored configuration type (such as `Config`):
```
Migrating <TYPE> configuration to JSON Schema format
Migrating <TYPE> policy_classes to JSON Schema format
```

The first line is logged for legacy `classes`, the second for legacy
`policy_classes`.

## AWS IDP Extensions

JSON Schema is extended with custom AWS IDP fields:

### Document-Level Extensions

- `x-aws-idp-document-type` - Marks a schema as a document type (value is the document class name)
- `x-aws-idp-multi-instance` - `true` replaces the class's *effective* schema with a
  list of that class (`{"instances": [ … ]}`), so a section holding several
  instances (records) of the class extracts every one of them. Mutually exclusive with
  `x-aws-idp-instance-array`. ⚠️ Changes the shape of `inference_result`, so this
  class's evaluation baselines must be migrated — see
  [extraction-and-confidence.md](extraction-and-confidence.md).
- `x-aws-idp-instance-array` - For a class whose schema is *already* a list of
  records: names the top-level array-of-objects property holding one entry per
  record, so the section reports that array's length as its instance count. No
  schema change and no downstream impact.

### Attribute-Level Extensions

- `x-aws-idp-evaluation-method` - Evaluation method for attribute comparison
  - Accepted values: `EXACT`, `NUMERIC_EXACT`, `FUZZY`, `LEVENSHTEIN`, `SEMANTIC`, `DATE`, `LLM`, `HUNGARIAN`
  - ⚠️ Matched exactly and uppercase. `exact` is not `EXACT`, and any value not
    on this list is accepted and then **silently ignored** — the field falls back
    to a comparator inferred from its type and name, with nothing logged and
    nothing reported by `idp-cli config-validate`. See
    [evaluation.md](evaluation.md#attribute-specific-evaluation-methods).
- `x-aws-idp-evaluation-method-config` - Optional comparator config passed through to the underlying comparator (used by `DATE`: `dayfirst`, `tolerance`, `range_mode`). A `threshold` key here sets the field's match threshold for every method except `LLM` and `HUNGARIAN`, and must be a number from 0.0 to 1.0; `x-aws-idp-evaluation-threshold` takes precedence when both are set, except on `NUMERIC_EXACT`, where it is the numeric tolerance
- `x-aws-idp-evaluation-threshold` - Per-field match threshold, conventionally 0.0 to 1.0
- `x-aws-idp-evaluation-match-threshold` - Item-pairing threshold for `HUNGARIAN` on a structured array, conventionally 0.0 to 1.0
- `x-aws-idp-evaluation-clip-under-threshold` - When `true`, a field that scores below its threshold scores 0, and on a list of objects an item below its match threshold scores 0. On a list of objects it applies only when set to `true`
- `x-aws-idp-confidence-threshold` - Confidence threshold, conventionally 0.0 to 1.0
- `x-aws-idp-prompt-override` - Custom prompt for attribute extraction

> ⚠️ **The 0.0–1.0 range on all three thresholds above is a convention, not a
> constraint.** `50` and `-1` are both accepted by the configuration models and
> by `idp-cli config-validate`. Writing a threshold as a percentage — `50` where
> `0.5` was meant — makes every comparison for that field fall short, so the
> field scores 0 on every document, which looks like an extraction failure rather
> than a configuration error.

### List-Specific Extensions

- `x-aws-idp-list-item-description` - Description for array items
- `x-aws-idp-row-key` - On a top-level list of objects: the item field, or a list of
  item fields, that identifies one row (**Row key** in the schema editor). When
  Advanced extraction shards a section, rows that several shards each extracted for
  the same record are merged into one, field by field: the first value found wins
  and a different value is recorded as a conflict. Rows whose key is empty are never
  merged, and neither are rows one shard returned more than once with the same key. The configuration refuses a key naming a field the rows do not declare,
  a key on a list nested inside a row or on a class that is not a document type,
  which the merge would not read, and a key on a class that also sets
  `x-aws-idp-multi-instance`, whose lists the wrapper moves
  inside `instances`.
  Without it, rows that look repeated across shards are kept and reported as an
  `extraction_suspected_duplicate_rows` issue. See
  [extraction-and-confidence.md](extraction-and-confidence.md).
- `x-aws-idp-original-name` - Preserved original attribute name from legacy format

### Few-Shot Example Extensions

- `x-aws-idp-class-prompt` - Classification prompt for example
- `x-aws-idp-attributes-prompt` - Extraction prompt for example  
- `x-aws-idp-image-path` - Path to example image

## Creating New Configurations

### Using the Web UI (Recommended)

The web UI provides two ways to create/edit document schemas:

1. **Schema Builder** - Visual editor with drag-and-drop interface
   - Open the profile's page from **Configuration › View/Edit Configuration** → Document Schema tab
   - Click "Schema Builder" view
   - Click "Add Class" to choose between:
     - **Custom Class** — define your own class with custom fields
     - **Standard Class** — import from 35+ pre-built document types (Invoice, Receipt, W-2, Bank Statement, Payslip, Driver License, Passport, tax forms, insurance cards, certificates, and more) derived from AWS BDA standard blueprints. Imported classes are fully editable.
   - Add/edit document types and properties visually. A newly-created class shows an **Add first attribute** button; the **Add Attribute** dialog has an **Add another** option that saves the field and immediately starts a new one, so you can add several attributes without reopening the dialog.
   - **Show Preview** opens a **Diagram** tab (a visual entity-relationship map of the classes and their `$ref`/array references), alongside **JSON Schema** and **Statistics** tabs.
   - **Export** offers **Export all** (every document type) or **Export "&lt;class&gt;"** (the selected document type plus only the shared classes it references) as downloaded JSON. See the [Schema Builder Guide](web-ui.md#document-schema-builder).

2. **JSON View** - Direct JSON editing with validation
   - Open the profile's page from **Configuration › View/Edit Configuration** and choose **View › JSON View**
   - Edit the `classes` array directly
   - Validation happens in real-time

### Manual YAML Configuration

When creating configurations manually, use JSON Schema format:

```yaml
classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: MyDocument
    x-aws-idp-document-type: MyDocument
    type: object
    description: Document description here
    properties:
      FieldName:
        type: string
        description: Field description
        x-aws-idp-evaluation-method: EXACT
```

### Configuration Templates

Find JSON Schema templates in:
- `config_library/unified/` - the shipped configuration presets

## Validation Methods

`x-aws-idp-evaluation-method` accepts these eight values, and only in this exact
uppercase spelling:

### Standard Methods

- `EXACT` - Exact string equality
- `NUMERIC_EXACT` - Numeric comparison with a configurable tolerance (handles different number formats)
- `FUZZY` - Fuzzy string matching
- `LEVENSHTEIN` - String similarity by Levenshtein edit distance
- `SEMANTIC` - Semantic similarity using embeddings
- `DATE` - Format-insensitive date comparison, with year and range awareness. Tune it with `x-aws-idp-evaluation-method-config` (`dayfirst`, `tolerance`, `range_mode`)

### Advanced Methods

- `LLM` - LLM-based evaluation for complex/contextual comparisons
  - Useful for address blocks, multi-field groups
  - Higher cost but more flexible
  - Requires evaluation configuration with LLM model
- `HUNGARIAN` - Optimal item pairing for a structured array (an array of
  objects), scored through the item fields' own comparators. It is the only
  method for that field type, and the only one that uses
  `x-aws-idp-evaluation-match-threshold` rather than
  `x-aws-idp-evaluation-threshold`

For which field types each method suits, and for what happens when a method and
a field type do not match, see
[evaluation.md](evaluation.md#method-compatibility-rules).

## Best Practices

### 1. Use Descriptive Field Names

**Good:**
```yaml
properties:
  InvoiceDate:
    type: string
    description: Date when invoice was issued
```

**Avoid:**
```yaml
properties:
  Date:  # Too generic
    type: string
```

### 2. Leverage Standard JSON Schema Features

```yaml
properties:
  TotalAmount:
    type: string  # Store as string for exact extraction
    description: Total invoice amount including taxes
    x-aws-idp-evaluation-method: NUMERIC_EXACT
    
  Email:
    type: string
    format: email  # Standard JSON Schema format
    description: Customer email address
    
  Status:
    type: string
    enum: [PAID, PENDING, OVERDUE]  # Constrain values
    description: Payment status
```

### 3. Structure Complex Objects Properly

For nested data like addresses:

```yaml
properties:
  ShippingAddress:
    type: object
    description: Complete shipping address
    x-aws-idp-evaluation-method: LLM  # Use LLM for complex structures
    properties:
      Street:
        type: string
      City:
        type: string
      State:
        type: string
      ZipCode:
        type: string
```

### 4. Use Arrays for Repeating Data

For line items, deductions, etc.:

```yaml
properties:
  LineItems:
    type: array
    description: Invoice line items
    x-aws-idp-list-item-description: A single line item
    items:
      type: object
      properties:
        Description:
          type: string
        Quantity:
          type: string
        UnitPrice:
          type: string
        Total:
          type: string
          x-aws-idp-evaluation-method: NUMERIC_EXACT
```

## Troubleshooting

### UI Shows Legacy Format

**Symptoms:**
- UI displays `attributes` array instead of `properties` object
- The Configuration page's **Processing Settings** tab is blank

**Solution:**
1. Refresh browser cache (hard refresh: Ctrl+Shift+R or Cmd+Shift+R)
2. Check Lambda logs for migration errors
3. Verify Lambda has latest code with migration support

### Validation Errors for LLM Method

**Symptoms:**
- Error: "Invalid evaluation_method 'LLM'"

**Solution:**
- Ensure using version 0.3.21 or later
- Check `lib/idp_common_pkg/idp_common/config/schema_constants.py` includes `EVALUATION_METHOD_LLM`

### Migration Not Running

**Symptoms:**
- Legacy format still in DynamoDB after upgrade
- No migration logs in CloudWatch

**Solution:**
1. Verify Lambda has `requirements.txt` with `./lib/idp_common_pkg`
2. Check Lambda includes `ConfigurationManager` code
3. Trigger migration manually via UI configuration load

## Additional Resources

- [Configuration Best Practices](idp-configuration-best-practices.md)
- [Web UI Documentation](web-ui.md)
- [JSON Schema Specification](https://json-schema.org/draft/2020-12/schema)
- [Schema Builder Guide](web-ui.md#document-schema-builder)
