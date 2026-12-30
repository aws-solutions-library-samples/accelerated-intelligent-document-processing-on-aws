---
title: "IDP Configuration Best Practices Guide"
description: "Guidelines for effective configuration design"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# IDP Configuration Best Practices Guide

## What to expect

Each point below is stated in full in the section it links to.

- **Many configuration mistakes are silent.** A key that does not exist, such as
  `assessment.enabled_for_classes`, has no effect and produces no warning, and
  `idp-cli config-validate` reports the config as valid
  ([Common Configuration Pitfalls and Solutions](#common-configuration-pitfalls-and-solutions)).
  A misspelled `ocr.backend` is accepted when the config is saved and fails each
  document instead ([Bedrock OCR Configuration](#bedrock-ocr-configuration)). In a
  classification call's `image` block, `dpi` and `preprocessing` validate and do
  nothing ([Image dimensions default to the original resolution](#image-dimensions-default-to-the-original-resolution)).
- **Only the active classification strategy's block is read.** Under
  `split_then_classify`, `combined.granularity` is not read at all
  ([Strategy comes first, then granularity](#strategy-comes-first-then-granularity)).
- **Confidence `integrated` does not save money; `"off"` does.** In Simple mode
  `integrated` cost the same as `separate`, and in Advanced mode it cost more. There
  is no per-class switch for confidence
  ([Common Configuration Pitfalls and Solutions](#common-configuration-pitfalls-and-solutions)).
- **Bedrock OCR is the one backend measured to get values wrong.** On the v0.6.16
  benchmark it returned every row but perturbed fixed-width identifiers such as
  account numbers, so do not use it where identifiers or amounts matter
  ([When to Configure Bedrock OCR](#when-to-configure-bedrock-ocr)).
- **Images are sent at the resolution OCR produced unless you set dimensions,** and
  above 20 image blocks in a single Bedrock request every image in it is downscaled
  to 2,000 px ([Image Processing Configuration](#image-processing-configuration),
  [Multi-Page Document Handling](#multi-page-document-handling)).
- **Large lists need Advanced (agentic) extraction; forms do not.** In the v0.6.16
  benchmark it was the only mode that returned every row with every row
  confidence-scored at 1,200 rows and above, while on real-world forms Simple mode was
  as accurate at less than half the cost
  ([Best Practices for Confidence Configuration](#best-practices-for-confidence-configuration)).

### Decisions to make

- **Classification strategy, then granularity**: the strategy decides which block
  every other classification setting goes in
  ([Strategy comes first, then granularity](#strategy-comes-first-then-granularity),
  [Granularity Comparison](#granularity-comparison)).
- **OCR backend**: Textract, Bedrock, BDA, Textract Insights or none
  ([Bedrock OCR Configuration](#bedrock-ocr-configuration),
  [When to Configure Bedrock OCR](#when-to-configure-bedrock-ocr)).
- **Simple or Advanced extraction, and the confidence mode**
  ([Confidence modes](#confidence-modes),
  [Best Practices for Confidence Configuration](#best-practices-for-confidence-configuration)).
- **Image dimensions**: original resolution or a fixed size
  ([Best Practices for Image Processing](#best-practices-for-image-processing)).
- **Whether to add few-shot examples**
  ([Few-Shot Prompting Mastery](#few-shot-prompting-mastery)).
- **How each field is evaluated**: see
  [Evaluation and Analytics](#evaluation-and-analytics), which links to the
  [Evaluation Framework](./evaluation.md) page where evaluation is documented.

## Table of Contents

### Part I: IDP Prompting Best Practices
- [Introduction](#introduction)
- [Class and Attribute Definitions](#class-and-attribute-definitions)
- [Classification Prompt Customization](#classification-prompt-customization)
- [Extraction Prompt Customization](#extraction-prompt-customization)
- [Assessment and Evaluation Prompts](#assessment-and-evaluation-prompts)
- [Summarization Prompts](#summarization-prompts)
- [Few-Shot Prompting Mastery](#few-shot-prompting-mastery)
- [Cache Checkpoint Strategy](#cache-checkpoint-strategy)
- [LLM Inference Parameters](#llm-inference-parameters)
- [Token Efficiency and Cost Optimization](#token-efficiency-and-cost-optimization)

### Part II: IDP Configuration Best Practices
- [Configuration Architecture Overview](#configuration-architecture-overview)
- [Advanced Image Processing](#advanced-image-processing)
- [Confidence (Assessment) and Quality Assurance](#confidence-assessment-and-quality-assurance)
- [Evaluation and Analytics](#evaluation-and-analytics)
- [Advanced Configuration Management](#advanced-configuration-management)
- [Testing and Validation](#testing-and-validation)

### Shared Resources
- [Common Patterns and Examples](#common-patterns-and-examples)

---

# Part I: IDP Prompting Best Practices

## Introduction

This guide provides comprehensive best practices for customizing both prompts and configurations in the GenAI IDP accelerator system. Effective prompting and proper configuration are critical for accurate document classification, extraction, and assessment across diverse document types and use cases.

### Key Prompt Components

The IDP accelerator configuration system manages five primary prompt types:

1. **Classification Prompts**: Categorize documents into predefined classes
2. **Extraction Prompts**: Extract structured data based on attribute definitions
3. **Assessment Prompts**: Evaluate extraction confidence and quality
4. **Evaluation Prompts**: Compare extracted data against ground truth
5. **Summarization Prompts**: Generate comprehensive document summaries

### Prompting Philosophy

Effective IDP prompting follows these core principles:
- **Specificity over Generality**: Detailed descriptions outperform generic ones
- **Evidence-Based Processing**: Always require document-based evidence
- **Structured Output**: Enforce consistent JSON/YAML formatting
- **Cost Optimization**: Strategic cache checkpoint placement
- **Multi-Modal Integration**: Leverage both visual and textual information

## Class and Attribute Definitions

### Class Definition Best Practices

Document classes serve as the foundation for both classification and extraction. Well-defined classes improve accuracy across all processing stages.

#### Clear, Distinctive Descriptions

**Good Example (from lending-package-sample):**
```yaml
classes:
  - name: Payslip
    description: >-
      An employee wage statement showing earnings, deductions, taxes, and net pay for a specific pay period, 
      typically issued by employers to document compensation details including gross pay, various tax withholdings, 
      and year-to-date totals.
```

**Why it works:**
- Specific purpose and context
- Key identifying features mentioned
- Typical use case described

**Poor Example:**
```yaml
classes:
  - name: Document
    description: A paper with text on it
```

#### Visual and Structural Characteristics

Include visual elements that help distinguish document types:

```yaml
classes:
  - name: Bank-checks
    description: >-
      A written financial instrument directing a bank to pay a specific amount of money from 
      the account holder's account to a designated payee, containing payment details, account 
      information, and verification elements.
```

### Attribute Definition Best Practices

Attributes define the structured data to extract from documents. Comprehensive attribute definitions are crucial for accurate extraction.

#### Specific Field Descriptions with Location Hints

**Good Example:**
```yaml
properties:
  YTDNetPay:
    type: string
    description: >-
      Year-to-date net pay amount representing cumulative take-home earnings after all deductions 
      from the beginning of the year to the current pay period.
    x-aws-idp-evaluation-method: NUMERIC_EXACT
```

**Enhanced Example with Location Hints:**
```yaml
properties:
  invoice_number:
    type: string
    description: >-
      The unique identifier for this invoice, typically labeled as 'Invoice #', 'Invoice Number', 
      or similar. Usually found in the upper portion of the document, often in a prominent box or header.
```

#### Attribute Types and Their Use Cases

**Simple Attributes** - Single value fields:
```yaml
properties:
  PayDate:
    type: string
    description: >-
      The actual date when the employee was paid, representing when the compensation was issued 
      or deposited.
    x-aws-idp-evaluation-method: EXACT
```

**Group Attributes** - Nested structured data:
```yaml
properties:
  CompanyAddress:
    type: object
    description: >-
      The complete business address of the employing company, including street address, 
      city, state, and postal code information.
    x-aws-idp-evaluation-method: LLM
    properties:
      State:
        type: string
        description: The state or province portion of the company's business address.
        x-aws-idp-evaluation-method: EXACT
      ZipCode:
        type: string
        description: The postal code portion of the company's business address.
        x-aws-idp-evaluation-method: EXACT
      City:
        type: string
        description: The city portion of the company's business address.
        x-aws-idp-evaluation-method: EXACT
```

**List Attributes** - Arrays of structured items:
```yaml
properties:
  FederalTaxes:
    type: array
    description: >-
      List of federal tax withholdings showing different types of federal taxes deducted, 
      with both current period and year-to-date amounts.
    x-aws-idp-evaluation-method: LLM
    x-aws-idp-list-item-description: Each item represents a specific federal tax withholding category
    items:
      type: object
      properties:
        YTD:
          type: string
          description: Year-to-date amount for this federal tax item.
          x-aws-idp-evaluation-method: NUMERIC_EXACT
        Period:
          type: string
          description: Current period amount for this federal tax item.
          x-aws-idp-evaluation-method: NUMERIC_EXACT
        ItemDescription:
          type: string
          description: Description of the specific federal tax type or category.
          x-aws-idp-evaluation-method: EXACT
```

#### Evaluation Methods Integration

Choose appropriate evaluation methods based on data type. The accepted values of
`x-aws-idp-evaluation-method`, what each one compares and its default threshold are
listed once, in
[Supported Methods and Their Characteristics](./evaluation.md#supported-methods-and-their-characteristics),
and how to set a method and threshold per field is in
[Attribute-Specific Evaluation Methods](./evaluation.md#attribute-specific-evaluation-methods).

### Negative Prompting Techniques

Negative prompting is a powerful technique for improving classification and extraction accuracy when dealing with similar document types or closely related attributes. By explicitly stating what a document class or attribute is NOT, you help the model make more precise distinctions.

#### When to Use Negative Prompting

Use negative prompting in these scenarios:
- **Similar Document Types**: When documents share visual or textual similarities but serve different purposes
- **Confusing Attributes**: When multiple attributes might appear in similar locations or formats
- **Common Misclassifications**: When evaluation shows consistent confusion between specific classes
- **Domain-Specific Distinctions**: When industry knowledge is required to differentiate between options

#### Negative Prompting for Document Classes

**Example 1: Invoice vs Purchase Order**
```yaml
classes:
  - name: Invoice
    description: >-
      A billing document requesting payment for goods/services already delivered. 
      Contains terms like "Amount Due", "Payment Terms", "Invoice Number", "Remit Payment To".
      This is NOT a Purchase Order, which requests goods/services to be delivered
      and typically contains "PO Number", "Requested Delivery Date", "Ship To" address, "Please Supply".
  
  - name: Purchase-Order
    description: >-
      A request to purchase goods/services with specified quantities and delivery requirements.
      Contains "PO Number", "Ship To", "Requested Delivery Date", "Please Supply", "Order Date".
      This is NOT an Invoice, which bills for completed deliveries and contains "Amount Due", 
      "Payment Due Date", "Remit Payment To".
```

**Example 2: Medical Test Results vs Test Request Form**
```yaml
classes:
  - name: Test-Results
    description: >-
      Laboratory results showing completed test values, measurements, and diagnostic findings.
      Contains actual test values, reference ranges, "Results", "Normal/Abnormal", measurement units.
      This is NOT a Test Request Form, which orders tests to be performed
      and contains "Requested Tests", "Order Date", empty checkboxes for test selection.
  
  - name: Test-Request-Form
    description: >-
      Medical form used to order laboratory tests or diagnostic procedures.
      Contains "Requested Tests", "Order Date", checkboxes for test selection, "Physician Orders".
      This is NOT Test Results, which show completed values and measurements
      and contain actual numeric results, reference ranges, "Results" sections.
```

**Example 3: Clinical Notes vs Letter of Medical Necessity**
```yaml
classes:
  - name: Clinical-Notes
    description: >-
      Physician's documentation of patient encounter, symptoms, examination, and treatment notes.
      Free-form narrative format, progress notes, SOAP format, medical terminology.
      This is NOT a Letter of Medical Necessity, which follows formal business letter format
      with addresses, salutation ("Dear"), structured justification paragraphs, and formal closing.
  
  - name: Letter-of-Medical-Necessity
    description: >-
      Formal business letter justifying medical treatment or equipment coverage.
      Follows standard letter format with sender/recipient addresses, "Dear" salutation, 
      structured justification paragraphs, formal closing ("Sincerely").
      This is NOT Clinical Notes, which use free-form medical documentation
      and contain progress notes, SOAP format, examination findings.
```

#### Negative Prompting for Attribute Definitions

**Example 1: Employee Address vs Company Address**
```yaml
properties:
  employee_address:
    type: string
    description: >-
      The residential address of the employee receiving the payslip or benefits.
      Usually found in the "Employee Information", "Pay To", or recipient section, often indented or in a box.
      This is NOT the company address, which appears in the header/letterhead area
      and represents the employer's business location with company logos or "From" labels.
  
  company_address:
    type: string
    description: >-
      The business address of the employing company or organization.
      Typically found in the header, letterhead, or "From" section with company branding.
      This is NOT the employee address, which appears in the employee details section
      and represents the recipient's personal residence, often in a "Pay To" or "Mail To" area.
```

**Example 2: Bill To vs Ship To Address**
```yaml
properties:
  bill_to_address:
    type: string
    description: >-
      The billing address where the invoice should be sent for payment processing.
      Usually labeled "Bill To", "Billing Address", "Invoice To", or "Accounts Payable".
      This is NOT the shipping address where goods are physically delivered,
      which is labeled "Ship To", "Delivery Address", or "Service Location".

  ship_to_address:
    type: string
    description: >-
      The delivery address where goods/services are provided or shipped.
      Usually labeled "Ship To", "Delivery Address", "Service Location", or "Deliver To".
      This is NOT the billing address where invoices are sent for payment,
      which is labeled "Bill To", "Billing Address", or "Accounts Payable".
```

**Example 3: Patient Name vs Physician Name**
```yaml
properties:
  patient_name:
    type: string
    description: >-
      The full name of the patient receiving medical care, testing, or treatment.
      Usually found in patient information sections, labeled "Patient", "Patient Name", or in demographic areas.
      This is NOT the physician name, which appears in provider sections
      and may be preceded by "Dr.", "MD", found in signature areas, or labeled "Physician", "Provider".

  physician_name:
    type: string
    description: >-
      The name of the medical doctor or healthcare provider.
      Usually found in provider sections, preceded by "Dr.", "MD", or in signature areas.
      May be labeled "Physician", "Provider", "Attending", or "Ordering Physician".
      This is NOT the patient name, which appears in patient demographic sections
      and is labeled "Patient", "Patient Name", or in the main subject area of the document.
```

#### Best Practices for Negative Prompting

1. **Be Specific About Locations**
   ```yaml
   # Good - specific location hints
   description: >-
     Invoice total amount, typically in the bottom right corner or final summary section.
     This is NOT the subtotal, which appears above the tax calculations.
   
   # Poor - vague location
   description: >-
     The total amount. Not the subtotal.
   ```

2. **Use Visual and Contextual Clues**
   ```yaml
   # Good - visual and contextual cues
   description: >-
     Employee signature area, usually a handwritten signature or "Employee Signature" line.
     This is NOT the supervisor signature, which appears in approval sections
     and may be labeled "Supervisor", "Manager", or "Approved By".
   ```

3. **Highlight Key Differentiating Terms**
   ```yaml
   # Good - key terms highlighted
   description: >-
     Purchase order number for ordering goods, labeled "PO #", "Order Number", or "Purchase Order".
     This is NOT an invoice number, which relates to billing and contains terms like
     "Invoice #", "Bill Number", or appears on documents requesting payment.
   ```

4. **Balance Positive and Negative Information**
   ```yaml
   # Good - balanced approach
   description: >-
     Current period gross pay showing earnings for this specific pay cycle.
     Found in the current pay section, often in the left column of pay stubs.
     This is NOT year-to-date gross pay, which shows cumulative earnings
     and appears in YTD columns or annual summary sections.
   ```

5. **Address Common Confusion Points**
   ```yaml
   # Good - addresses known confusion
   description: >-
     Federal tax withholding for the current pay period.
     This is NOT state tax withholding, which is listed separately and may have different rates.
     This is also NOT year-to-date federal tax, which shows cumulative withholdings.
   ```

#### Implementation Guidelines

- **Start with Problem Areas**: Implement negative prompting first for classes or attributes with known accuracy issues
- **Monitor Performance**: Track whether negative prompting improves or degrades performance for specific cases  
- **Keep It Concise**: Negative descriptions should be clear but not overly lengthy
- **Test Iteratively**: Add negative prompting incrementally and measure impact on accuracy
- **Document Decisions**: Keep track of why specific negative prompts were added for future reference

## Classification Prompt Customization

### Packet granularity (`combined.granularity: packet`)

This approach analyzes an entire packet in one call to identify its section boundaries.
Its prompts live at `classification.combined.packet.system_prompt` and
`classification.combined.packet.task_prompt`. No preset in `config_library/unified/`
sets packet granularity; set `classification.combined.granularity: packet` to use it.
See [Classification](./classification.md#packet-granularity-one-call-per-packet).

#### Key Components

**System Prompt Design:**
```yaml
classification:
  combined:
    packet:
      system_prompt: >-
        You are a document classification expert who can analyze and classify multiple documents
        and their page boundaries within a document package from various domains. Your task is to
        determine the document type based on its content and structure, using the provided document
        type definitions. Your output must be valid JSON according to the requested format.
```

**Task Prompt Structure:**
```yaml
classification:
  combined:
    packet:
      task_prompt: >-
        <task-description>
        You are a document classification system. Your task is to analyze a document package
        containing multiple pages and identify distinct document segments, classifying each
        segment according to the predefined document types provided below.
        </task-description>

        <document-types>
        {CLASS_NAMES_AND_DESCRIPTIONS}
        </document-types>

        <document-boundary-rules>
        Rules for determining document boundaries:
        - Content continuity: Pages with continuing paragraphs, numbered sections, or ongoing narratives belong to the same document
        - Visual consistency: Similar layouts, headers, footers, and styling indicate pages belong together
        - Logical structure: Documents typically have clear beginning, middle, and end sections
        - New document indicators: Title pages, cover sheets, or significantly different subject matter signal a new document
        - Repeated table column headings do NOT start a new document; they are printed on every page of a long table
        - Two copies of the same form filed back to back are TWO documents
        </document-boundary-rules>

        <output-format>
        Report page numbers exactly as they are labelled in the packet below, where the first page shown is page 1.
        {
          "segments": [
            {
              "ordinal_start_page": "<first page of this document>",
              "ordinal_end_page": "<last page of this document>",
              "type": "exact_document_type_from_list",
              "reason": "the boundary and classification evidence for this range"
            }
          ]
        }
        </output-format>

        <<CACHEPOINT>>

        <document-text>
        {DOCUMENT_TEXT}
        </document-text>

        <document-images>
        {DOCUMENT_IMAGE}
        </document-images>
```

**Key Features:**
- Structured XML-like tags for organization
- Clear boundary detection rules
- Cache checkpoint placement for optimization
- An `<output-format>` asking for the `segments` array the packet parser reads —
  `ordinal_start_page`, `ordinal_end_page` and `type` are the keys it needs, and
  a packet prompt that asks for a single class instead cannot be parsed
- Both `{DOCUMENT_TEXT}` and `{DOCUMENT_IMAGE}`. An unset
  `combined.llm.modality.images` is inferred from this prompt, so omitting the
  image placeholder makes the call text-only without saying so

### Page granularity (`combined.granularity: page`, the default)

This approach classifies individual pages using both visual and textual information.
Its prompts live at `classification.combined.page.system_prompt` and
`classification.combined.page.task_prompt`. It is the default, so presets that carry
no classification block of their own, such as `lending-package-sample` and `rvl-cdip`,
run this way.

#### Key Components

**System Prompt Design:**
```yaml
classification:
  combined:
    page:
      system_prompt: >-
        You are a multimodal document classification expert that analyzes business documents using
        both visual layout and textual content. Your task is to classify single-page documents into
        predefined categories based on their structural patterns, visual features, and text content.
        Your output must be valid JSON according to the requested format.
```

**Task Prompt with Image Integration:**
```yaml
classification:
  combined:
    page:
      task_prompt: >-
        <task-description>
        Analyze the provided document using both its visual layout and textual content to determine
        its document type, and whether this page begins a new document or continues the previous one.
        </task-description>

        <document-types>
        {CLASS_NAMES_AND_DESCRIPTIONS}
        </document-types>

        <classification-instructions>
        Follow these steps to classify the document:
        1. Examine the visual layout: headers, logos, formatting, structure, and visual organization
        2. Analyze the textual content: key phrases, terminology, purpose, and information type
        3. Identify distinctive features that match the document type descriptions
        4. Decide the document_boundary: "start" only if this page carries the document's opening
           identity block (title or form name, issuer, addressee, date or period, reference numbers),
           or pagination indicating a first page; otherwise "continue"
        5. Consider both visual and textual evidence together to determine the best match
        6. CRITICAL: Only use document types explicitly listed in the <document-types> section
        </classification-instructions>

        <output-format>
        {
          "classification_reason": "the visual and textual evidence for this class and this boundary verdict",
          "class": "exact_document_type_from_list",
          "document_boundary": "start or continue"
        }
        </output-format>

        <<CACHEPOINT>>

        <document-ocr-data>
        {DOCUMENT_TEXT}
        </document-ocr-data>

        <document-image>
        {DOCUMENT_IMAGE}
        </document-image>
```

**Key Features:**
- Multi-modal analysis (visual + textual)
- Step-by-step classification process
- Image placement control with `{DOCUMENT_IMAGE}` — and both placeholders
  present, since an unset `combined.llm.modality` flag is inferred from this
  prompt
- Strict constraint on using only defined document types
- An `<output-format>` asking for `document_boundary` as well as `class`. That
  verdict is what `classification.document_shape.sectionSplitting: llm_determined`
  — the default — groups pages into sections with, so a page prompt that returns
  only a class leaves every page looking like the start of a new section

## Extraction Prompt Customization

### System Prompt Design

The system prompt establishes the overall behavior and constraints for extraction:

```yaml
system_prompt: >-
  You are a document assistant. Respond only with JSON. Never make up data, only provide 
  data found in the document being provided.
```

**Key Principles:**
- Clear output format specification
- Prohibition against data fabrication
- Emphasis on document-based evidence

### Task Prompt Structure

**Comprehensive Example (from lending-package-sample):**
```yaml
task_prompt: >-
  <background>
  You are an expert in document analysis and information extraction. 
  You can understand and extract key information from documents classified as type {DOCUMENT_CLASS}.
  </background>

  <task>
  Your task is to take the unstructured text provided and convert it into a well-organized 
  table format using JSON. Identify the main entities, attributes, or categories mentioned 
  in the attributes list below and use them as keys in the JSON object. 
  Then, extract the relevant information from the text and populate the corresponding values 
  in the JSON object.
  </task>

  <extraction-guidelines>
  Guidelines:
      1. Ensure that the data is accurately represented and properly formatted within the JSON structure
      2. Include double quotes around all keys and values
      3. Do not make up data - only extract information explicitly found in the document
      4. Do not use /n for new lines, use a space instead
      5. If a field is not found or if unsure, return null
      6. All dates should be in MM/DD/YYYY format
      7. Do not perform calculations or summations unless totals are explicitly given
      8. If an alias is not found in the document, return null
      9. Guidelines for checkboxes:
         9.A. CAREFULLY examine each checkbox, radio button, and selection field:
            - Look for marks like ✓, ✗, x, filled circles (●), darkened areas, or handwritten checks indicating selection
            - For checkboxes and multi-select fields, ONLY INCLUDE options that show clear visual evidence of selection
            - DO NOT list options that have no visible selection mark
      10. Think step by step first and then answer.
  </extraction-guidelines>

  <attributes>
  {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
  </attributes>

  <<CACHEPOINT>>

  <document-text>
  {DOCUMENT_TEXT}
  </document-text>

  <document_image>
  {DOCUMENT_IMAGE}
  </document_image>
```

### Handling Different Data Types

**Checkboxes and Forms:**
```yaml
9.B. For ambiguous or overlapping tick marks:
   - If a mark overlaps between two or more checkboxes, determine which option contains the majority of the mark
   - Consider a checkbox selected if the mark is primarily inside the check box or over the option text
   - When a mark touches multiple options, analyze which option was most likely intended based on position and density
   - Carefully analyze visual cues and contextual hints. Think from a human perspective, anticipate natural tendencies, and apply thoughtful reasoning
```

**Date Formatting:**
```yaml
6. All dates should be in MM/DD/YYYY format
```

**Numeric Data:**
```yaml
7. Do not perform calculations or summations unless totals are explicitly given
```

### Image Placement Strategy

**Visual-First Approach:**
```yaml
task_prompt: |
  First, examine the document layout and visual structure:
  {DOCUMENT_IMAGE}
  
  Now analyze the extracted text:
  {DOCUMENT_TEXT}
  
  Extract the requested fields as JSON:
```

**Verification Approach:**
```yaml
task_prompt: |
  Document text (may contain OCR errors):
  {DOCUMENT_TEXT}
  
  Use this image to verify and correct any unclear information:
  {DOCUMENT_IMAGE}
  
  Extracted data (JSON format):
```

## Assessment and Evaluation Prompts

### Assessment Prompt Design

Confidence-assessment prompts evaluate the confidence of extraction results.
They live under `extraction.confidence`:

```yaml
extraction:
  confidence:
    system_prompt: >-
      You are a document analysis assessment expert. Your task is to evaluate the
      confidence of extraction results by analyzing the source document evidence.
      Respond only with JSON containing confidence scores for each extracted attribute.

    task_prompt: >-
      <background>
      You are an expert document analysis assessment system. Your task is to evaluate
      the confidence of extraction results for a document of class {DOCUMENT_CLASS}.
      </background>

      <task>
      Analyze the extraction results against the source document and provide confidence
      assessments for each extracted attribute. Consider factors such as:
      1. Text clarity and OCR quality in the source regions
      2. Alignment between extracted values and document content
      3. Presence of clear evidence supporting the extraction
      4. Potential ambiguity or uncertainty in the source material
      5. Completeness and accuracy of the extracted information
      </task>

      <assessment-guidelines>
      For each attribute, provide:
      A confidence score between 0.0 and 1.0 where:
         - 1.0 = Very high confidence, clear and unambiguous evidence
         - 0.8-0.9 = High confidence, strong evidence with minor uncertainty
         - 0.6-0.7 = Medium confidence, reasonable evidence but some ambiguity
         - 0.4-0.5 = Low confidence, weak or unclear evidence
         - 0.0-0.3 = Very low confidence, little to no supporting evidence
      </assessment-guidelines>

      <<CACHEPOINT>>

      <document-image>
      {DOCUMENT_IMAGE}
      </document-image>

      <extraction-results>
      {EXTRACTION_RESULTS}
      </extraction-results>
```

> A top-level `assessment:` block is the pre-v0.6 spelling. Its recognised keys
> — `system_prompt`, `task_prompt`, `model` and the rest — are relocated to
> `extraction.confidence` (and `default_confidence_threshold` to
> `hitl.confidence_threshold`) when the config is loaded, so an older config
> still works. Keys it does **not** recognise are discarded with no warning, so
> write new configs with the nesting above. See
> [extraction-and-confidence.md](extraction-and-confidence.md).

### Evaluation Prompt Design

Evaluation prompts compare extracted values against ground truth:

```yaml
evaluation:
  llm_method:
    system_prompt: >-
      You are an evaluator that helps determine if the predicted and expected values match 
      for document attribute extraction. You will consider the context and meaning rather 
      than just exact string matching.
    
    task_prompt: >-
      I need to evaluate attribute extraction for a document of class: {DOCUMENT_CLASS}.

      For the attribute named "{ATTRIBUTE_NAME}" described as "{ATTRIBUTE_DESCRIPTION}":
      - Expected value: {EXPECTED_VALUE}
      - Actual value: {ACTUAL_VALUE}

      Do these values match in meaning, taking into account formatting differences, word order, 
      abbreviations, and semantic equivalence?

      Provide your assessment as a JSON with three fields:
      - "match": boolean (true if they match, false if not)
      - "score": number between 0 and 1 representing the confidence/similarity score
      - "reason": brief explanation of your decision

      Respond ONLY with the JSON and nothing else.
```

The model and sampling settings these prompts are sent with, and what an omitted
or empty prompt does, are in
[Runtime Configuration](./evaluation.md#runtime-configuration).

## Summarization Prompts

### Structured Summarization

```yaml
summarization:
  system_prompt: >-
    You are a document summarization expert who can analyze and summarize documents from 
    various domains including medical, financial, legal, and general business documents. 
    Your task is to create a summary that captures the key information, main points, and 
    important details from the document. Your output must be in valid JSON format.
  
  task_prompt: >-
    <document-text>
    {DOCUMENT_TEXT}
    </document-text>

    Analyze the provided document (<document-text>) and create a comprehensive summary.

    CRITICAL INSTRUCTION: You MUST return your response as valid JSON with the EXACT structure 
    shown at the end of these instructions.

    Create a summary that captures the essential information from the document. Your summary should:
    1. Extract key information, main points, and important details
    2. Maintain the original document's organizational structure where appropriate
    3. Preserve important facts, figures, dates, and entities
    4. Reduce the length while retaining all critical information
    5. Use markdown formatting for better readability (headings, lists, emphasis, etc.)
    6. Cite all relevant facts from the source document using inline citations
    7. Format citations as markdown links that reference the full citation list
    8. Include a "References" section with exact text from the source document

    Output Format:
    You MUST return ONLY valid JSON with the following structure:
    ```json
    {
      "summary": "A comprehensive summary in markdown format with inline citations linked to a references section at the bottom"
    }
    ```
```

## Few-Shot Prompting Mastery

### What is Few-Shot Learning?

Few-shot learning enhances AI model performance by providing concrete examples alongside prompts. Instead of relying solely on text descriptions, the model can see actual document images paired with expected outputs, leading to better understanding of document patterns and more accurate results.

### Key Benefits

- **🎯 Accuracy**: Concrete examples can help a model recognise document patterns and expected formats. The size of the effect has not been measured in this repository's benchmarks, so A/B test it on your own documents
- **📏 Consistent Output**: Examples establish exact JSON structure and formatting standards
- **🚫 Fewer made-up values**: Examples showing the expected output can discourage invented classification or attribute values
- **🔧 Domain Adaptation**: Examples help models understand domain-specific terminology and conventions
- **💡 Better Edge Case Handling**: Visual examples clarify ambiguous cases that text descriptions might miss
- **💰 Cost Effectiveness with Caching**: Examples placed before `<<CACHEPOINT>>` are billed at the cache-read price when the prefix is read again within five minutes; see Cost Benefits below for when caching costs more instead

### Configuration Structure

Few-shot examples are configured within document class definitions using JSON Schema format:

```yaml
classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: Letter
    x-aws-idp-document-type: Letter
    type: object
    description: "A formal written correspondence..."
    properties:
      SenderName:
        type: string
        description: "The name of the person who wrote the letter..."
      SenderAddress:
        type: string
        description: "The physical address of the sender..."
    x-aws-idp-examples:
      - x-aws-idp-class-prompt: "This is an example of the class 'Letter'"
        name: "Letter1"
        x-aws-idp-attributes-prompt: |
          expected attributes are:
              "SenderName": "Will E. Clark",
              "SenderAddress": "206 Maple Street P.O. Box 1056 Murray Kentucky 42071-1056",
              "RecipientName": "The Honorable Wendell H. Ford",
              "Date": "10/31/1995",
              "Subject": null
        x-aws-idp-image-path: "config_library/unified/rvl-cdip-with-few-shot-examples/example-images/letter1.jpg"
      - x-aws-idp-class-prompt: "This is an example of the class 'Letter'"
        name: "Letter2"
        x-aws-idp-attributes-prompt: |
          expected attributes are:
              "SenderName": "William H. W. Anderson",
              "SenderAddress": "P O. BOX 12046 CAMERON VILLAGE STATION RALEIGH N. c 27605",
              "RecipientName": "Mr. Addison Y. Yeaman",
              "Date": "10/14/1970",
              "Subject": "Invitation to the Twelfth Annual Meeting of the TGIC"
        x-aws-idp-image-path: "config_library/unified/rvl-cdip-with-few-shot-examples/example-images/letter2.png"
```

### Example Fields Explained

Each example includes four key components:

- **`x-aws-idp-class-prompt`**: A brief description identifying this as an example of the document class (used for classification)
- **`name`**: A unique identifier for the example (for reference and debugging)
- **`x-aws-idp-attributes-prompt`**: The expected attribute extraction results in exact JSON format (used for extraction)
- **`x-aws-idp-image-path`**: Path to example document image(s) - supports single files, local directories, or S3 prefixes

### Example Processing Rules

**Important**: Examples are only processed if they contain the required prompt field for the specific task:

- **For Classification**: Examples are only included if they have a non-empty `x-aws-idp-class-prompt` field
- **For Extraction**: Examples are only included if they have a non-empty `x-aws-idp-attributes-prompt` field

### Enhanced Image Path Support

The `x-aws-idp-image-path` field supports multiple formats:

**Single Image File:**
```yaml
x-aws-idp-image-path: "config_library/unified/rvl-cdip-with-few-shot-examples/example-images/letter1.jpg"
```

**Local Directory with Multiple Images:**
```yaml
x-aws-idp-image-path: "config_library/unified/rvl-cdip-with-few-shot-examples/example-images/"
```

**S3 Prefix with Multiple Images:**
```yaml
x-aws-idp-image-path: "s3://my-config-bucket/few-shot-examples/letter/"
```

**Direct S3 Image URI:**
```yaml
x-aws-idp-image-path: "s3://my-config-bucket/few-shot-examples/letter/example1.jpg"
```

### Integration with Template Prompts

Few-shot examples are automatically integrated using the `{FEW_SHOT_EXAMPLES}` placeholder:

**Classification with Few-Shot Examples:**
```yaml
classification:
  combined:
    page:
      task_prompt: |
        Classify this document into exactly one of these categories:
        {CLASS_NAMES_AND_DESCRIPTIONS}
    
        <few_shot_examples>
        {FEW_SHOT_EXAMPLES}
        </few_shot_examples>
    
        <<CACHEPOINT>>
    
        <document_content>
        {DOCUMENT_TEXT}
        </document_content>
```

**Extraction with Few-Shot Examples:**
```yaml
extraction:
  task_prompt: |
    Extract the following attributes from this {DOCUMENT_CLASS} document:
    {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
    
    <few_shot_examples>
    {FEW_SHOT_EXAMPLES}
    </few_shot_examples>
    
    <<CACHEPOINT>>
    
    Document content:
    {DOCUMENT_TEXT}
```

### Best Practices for Few-Shot Examples

1. **Use Clear, Representative Documents**
   - Choose documents that clearly represent each class
   - Include realistic content that shows typical variations
   - Ensure examples have the required prompt fields

2. **Provide Complete Attribute Sets**
   ```yaml
   # Good - shows all attributes with realistic values
   x-aws-idp-attributes-prompt: |
     For the sample document above, expected attributes are:
         "sender_name": "John Smith",
         "sender_address": "123 Main St, City, State 12345",
         "recipient_name": "Jane Doe",
         "date": "03/15/2024",
         "subject": "Business Proposal",
         "cc": null,
         "attachments": null
   ```

3. **Handle Null Values Explicitly**
   ```yaml
   x-aws-idp-attributes-prompt: |
     expected attributes are:
         "invoice_number": "INV-2024-001",
         "po_number": null,  # Explicitly show when fields are not present
         "discount": null,
         "tax_amount": "$125.00"
   ```

4. **Leverage Prompt Caching**
   - Always include `<<CACHEPOINT>>` to separate static examples from dynamic content
   - Place all examples before the cache point so they are part of the cached prefix

## Cache Checkpoint Strategy

### Optimal Placement

Cache checkpoints should separate static content from dynamic content:

**Static Content (Cacheable):**
- System instructions
- Class definitions
- Few-shot examples
- Attribute descriptions
- Processing guidelines

**Dynamic Content (Not Cacheable):**
- Document text
- Document images
- Specific extraction results

### Example Implementation

```yaml
task_prompt: >-
  <background>
  You are an expert in business document analysis and information extraction.
  </background>
  
  <class-definitions>
  {CLASS_NAMES_AND_DESCRIPTIONS}
  </class-definitions>
  
  <extraction-guidelines>
  [Static guidelines that don't change per document]
  </extraction-guidelines>
  
  <<CACHEPOINT>>
  
  <document-text>
  {DOCUMENT_TEXT}
  </document-text>
  
  <document-image>
  {DOCUMENT_IMAGE}
  </document-image>
```

### Cost Benefits

For models supporting cache checkpoints:
- **Initial Request**: Full token cost, plus a write premium on the cached prefix (1.25× its input price on Claude models)
- **Subsequent Requests**: Cache read cost (a tenth of the input price on most Claude models, a twentieth on Claude Sonnet 5.5, Opus 5.5, Sonnet 5.6 and Opus 5.6) + new content cost
- **What it saves depends on the workload, and it can cost more.** Only the prefix
  before `<<CACHEPOINT>>` is cached, and on the `ocr-benchmark` documents that was
  about 1,000–2,900 of about 7,800 input tokens per request. A prefix shorter than the
  model's minimum (1,024 tokens on Claude Sonnet 5) is never cached and raises no
  error, and a prefix that is written but not read again within the five-minute
  cache lifetime is billed at **about 25% more** than with no cache point (1.25× on
  the cached prefix only, so a smaller share of the whole request)
  ([prompt caching study](./benchmarking/studies/prompt-caching.md)). No end-to-end
  saving for repeated processing has been measured here.

## LLM Inference Parameters

⚠️ **The snippets in this section show values, not paths.** Each parameter lives
inside the model block of the call that uses it, and classification has three of
them: `classification.combined.llm`,
`classification.split_then_classify.splitting.llm` and
`classification.split_then_classify.section_classification.llm`. There is no
`classification.temperature`. Writing one anyway is not an error — it is a
pre-0.9 flat key, so it is converted on read and **copied into all three call
blocks**, which means a flat parameter silently retunes the two calls you were
not thinking about. Write the nested path of the call you mean. The same holds
for `top_p`, `top_k`, `max_tokens`, `reasoning_effort`, `image` and `modality`.
The classification calls ship `temperature: 0.0`, `top_p: 0.0` and `top_k: 5`.

### Temperature Settings

**Classification (Deterministic):**
```yaml
temperature: 0.0  # Consistent classification results
```

**Extraction (Deterministic):**
```yaml
temperature: 0.0  # Consistent data extraction
```

**Assessment (Deterministic):**
```yaml
temperature: 0.0  # Consistent confidence scoring
```

**Summarization (Slightly Creative):**
```yaml
temperature: 0.0  # Still deterministic for consistent summaries
```

### Top-p and Top-k Configuration

**Balanced Configuration** (what classification ships):
```yaml
top_p: 0.0    # Take the most likely token
top_k: 5      # Consider top 5 candidates
```

**Narrower alternative** (not shipped, and not measured to be more accurate):
```yaml
top_p: 0.05   # More focused selection
top_k: 3      # Fewer candidates
```

The only top-k measurement in this repository found no effect: on Nova Lite
Advanced extraction, `topK: 1` and the full greedy triple left the invalid
tool-use failure rate unchanged
([greedy-decoding study](./benchmarking/studies/greedy-decoding-tool-use.md)).
The accelerator omits the sampling parameters for Claude 4.7 and later, xAI Grok and
OpenAI GPT-6 Astra, so a configured `top_k` is silently ignored on those models.
Which of them were measured rejecting `top_k`, and which are stripped without a
recorded `top_k` measurement, is set out in the study's routing table. A/B test any
change on your own documents.

### Max Tokens Sizing

`max_tokens` is a cap on model output. Leave it empty and the service uses the
selected model's maximum output limit, resolved at request time from the model
limits list (editable in the web UI under **View / Edit Model Limits**), which
avoids silent truncation when you switch to a model with a larger output limit.
A positive value caps output *below* the model maximum, which bounds cost and
latency on a task with short responses.

The cap also decides how much of your tokens-per-minute quota a request holds
while it runs: Amazon Bedrock deducts the request's input tokens plus its
`max_tokens` when the request starts and returns the unused part when it
finishes ([How tokens are counted in Amazon Bedrock](https://docs.aws.amazon.com/bedrock/latest/userguide/quotas-token-burndown.html)).
A model with a large output limit therefore runs fewer requests at once within
the same quota if its calls ask for the maximum.

For that reason the steps whose replies are short ship with `max_tokens: 10000`:
all three classification calls (`classification.combined.llm`,
`classification.split_then_classify.splitting.llm` and
`classification.split_then_classify.section_classification.llm`), Bedrock OCR
(`ocr.max_tokens`) and LLM evaluation (`evaluation.llm_method.max_tokens`). Their
shipped model, Amazon Nova 2 Lite, allows 64,000 output tokens, so with the field
empty each of those calls would hold 64,000 tokens of quota beyond its input.
Every other step that has the knob ships it empty.

Two things follow from where the value lives:

- An empty value was not stored in a profile while empty was the shipped
  default, so a profile saved before the cap shipped resolves to 10000 like the
  `default` profile. A revision saved then does store the empty value, so the
  stack update that ships the cap records a new revision of `default`, of each
  stack-managed profile and of each custom profile whose configuration is its
  current revision, and new documents run 10000
  ([A save that changes nothing records nothing](./configuration-profiles.md#a-save-that-changes-nothing-records-nothing)).
  A document or test run pinned to an earlier revision reads that revision as it
  was saved, with `max_tokens` empty, so it requests the model's maximum (64,000
  for Nova 2 Lite). A value you clear now is stored and kept.
- The cap stays when you change the step's model. If you choose a model for one
  of these steps that needs longer replies (Bedrock OCR of very dense pages, for
  example), raise the value or clear it.

```yaml
# Empty: request the model's full output budget
max_tokens: ""

# Or set an explicit cap (must not exceed the model's limit)
max_tokens: 4096
```

Extraction and the confidence pass have no `max_tokens` knob at all — they
request the model's maximum output so long lists and large documents are never
truncated (the one exception: a confidence call on Amazon Nova Lite/Micro requests
a budget sized to its rows, because that model was measured looping to its cap —
see the self-healing note in the extraction-and-confidence guide).

## Token Efficiency and Cost Optimization

### JSON vs YAML Output Support

The IDP services support both JSON and YAML output formats from LLM responses, with automatic format detection and parsing.

#### Automatic Format Detection

The system automatically detects whether the LLM response is in JSON or YAML format:

```yaml
# JSON response (traditional)
extraction:
  task_prompt: |
    Extract the following fields and respond with JSON:
    {
      "invoice_number": "extracted value",
      "total_amount": "extracted value"
    }

# YAML response (more token-efficient)
extraction:
  task_prompt: |
    Extract the following fields and respond with YAML:
    invoice_number: extracted value
    total_amount: extracted value
```

#### Token Efficiency Benefits

YAML usually needs fewer tokens than the equivalent JSON, though the saving has
not been measured here and depends on the shape of your data:

- No quotes required around keys
- More compact syntax for nested structures
- Natural support for multiline content
- Cleaner representation of complex extracted data

#### Example Prompt Configurations

**JSON-focused extraction prompt:**
```yaml
extraction:
  system_prompt: |
    You are a document assistant. Respond only with JSON. Never make up data, only provide data found in the document being provided.
  task_prompt: |
    Extract the following fields from this {DOCUMENT_CLASS} document and return a JSON object:
    {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
    Document text: {DOCUMENT_TEXT}
    JSON response:
```

**YAML-focused extraction prompt (more efficient):**
```yaml
extraction:
  system_prompt: |
    You are a document assistant. Respond only with YAML. Never make up data, only provide data found in the document being provided.
  task_prompt: |
    Extract the following fields from this {DOCUMENT_CLASS} document and return YAML:
    {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
    Document text: {DOCUMENT_TEXT}
    YAML response:
```

#### Token Efficiency Example

For a typical invoice extraction with 10 fields:

**JSON format (traditional):**
```json
{"invoice_number": "INV-2024-001", "invoice_date": "2024-03-15", "vendor_name": "ACME Corp", "total_amount": "1,234.56", "tax_amount": "123.45", "subtotal": "1,111.11", "due_date": "2024-04-15", "payment_terms": "Net 30", "customer_name": "John Smith", "customer_address": "456 Oak Ave, City, State 67890"}
```

**YAML format (more efficient):**
```yaml
invoice_number: INV-2024-001
invoice_date: 2024-03-15
vendor_name: ACME Corp
total_amount: 1,234.56
tax_amount: 123.45
subtotal: 1,111.11
due_date: 2024-04-15
payment_terms: Net 30
customer_name: John Smith
customer_address: 456 Oak Ave, City, State 67890
```

The YAML version carries the same information with less punctuation, so it usually needs fewer tokens.

### OCR Confidence Data Integration

The assessment feature implements several cost optimization techniques:

1. **Text Confidence Data**: Uses condensed OCR confidence information instead of full raw OCR results, which is smaller
2. **Conditional Image Processing**: Images only processed when `{DOCUMENT_IMAGE}` placeholder is present
3. **Efficient Prompting**: Optimized prompt templates minimize token usage while maintaining accuracy

---

# Part II: IDP Configuration Best Practices

## Configuration Architecture Overview

### Strategy comes first, then granularity

Pipeline-mode classification makes a different *set* of model calls depending on
`classification.strategy`, and only then a different *number* of them depending
on granularity. Decide the strategy first, because it decides which block every
other classification setting has to go in:

| `classification.strategy` | Configuration editor label | What it does |
|---|---|---|
| `combined` (default) | **Split and classify together (one call)** | One call per page, or per packet, returns the section boundaries and the classes together |
| `split_then_classify` | **Split first, then classify each section** | A splitting call that is sent no class vocabulary, then one call per detected section to classify that section |

The stored value is `combined` or `split_then_classify`. *Split and classify together
(one call)* and *Split first, then classify each section* are the labels the
configuration editor's form view shows; in its YAML or JSON view, and in a file you
upload, write the stored value — the form labels are not accepted as values.
[Classification](./classification.md#choosing-granularity-modality-and-strategy)
has the full comparison and the cost argument.

**Granularity is then read from the chosen strategy's own block.** Under
`combined` it is `classification.combined.granularity`; under `split_then_classify` it
is `classification.split_then_classify.splitting.llm.granularity`, and
`combined.granularity` is not read at all. The same applies to the page and
packet settings underneath each — `contextPagesCount`, `window_pages`,
`overlap_pages` and the prompts exist in both blocks, and only the active
strategy's copy is read.

### Granularity Comparison

| Aspect | Packet granularity | Page granularity (default) |
|--------|------------------------|---------------------------|
| **Primary Use Case** | Packets whose section boundaries need the whole packet in view | Single-section documents and packets alike (the default) |
| **Input Data** | OCR text + page images (subject to `combined.llm.modality`) | OCR text + page image (subject to `combined.llm.modality`) |
| **Processing Method** | One call per packet (or window of `window_pages` pages) returning segments | One call per page returning a class and a start/continue boundary marker |
| **Example Config** | None shipped; set `combined.granularity: packet` | `lending-package-sample`, `rvl-cdip` |
| **Configuration Complexity** | Higher (boundary rules) | Lower (direct classification) |
| **Output Format** | Segmented page ranges | Per-page class and boundary marker |

The paths in that table are the `combined` ones. Under `split_then_classify`, read
`classification.split_then_classify.splitting.llm.…` for each of them — that is the
call that reads pages — and note that the class no longer comes from it: the
splitting call returns page ranges only, and
`classification.split_then_classify.section_classification` classifies each range.

### Configuration Structure

Each configuration contains these essential components:

```yaml
# Core Processing Configuration
ocr: [OCR method and parameters]
classes: [Document type definitions]
classification: [Classification prompts and parameters]
extraction: [Extraction prompts and parameters, including confidence assessment under extraction.confidence]
hitl: [Review Routing settings: the switch that holds documents for review, and the confidence threshold]
evaluation: [Evaluation prompts and parameters]
summarization: [Summarization prompts and parameters]
pricing: [Cost calculation parameters]
```

## Advanced Image Processing

### {DOCUMENT_IMAGE} Placeholder Control

The extraction and classification services support precise control over where document images are positioned within prompts using the `{DOCUMENT_IMAGE}` placeholder.

#### How {DOCUMENT_IMAGE} Works

**Without Placeholder (Text Only):**
```yaml
task_prompt: |
  Extract the following fields from this {DOCUMENT_CLASS} document:
  {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
  
  Document text:
  {DOCUMENT_TEXT}
  
  Respond with valid JSON.
```
No page image is sent with a prompt that has no `{DOCUMENT_IMAGE}`. That holds for
each step that reads the prompt:

- **Extraction** sends the text alone. In agentic mode the page images are not
  attached either, and the agent is given no `view_image` tool.
- **The confidence pass** (`extraction.confidence.task_prompt`) sends the text
  alone. Removing the placeholder is the documented way to make it text-only.
  This applies to the LLM method only: `extraction.confidence.method:
  decision_model` sends no task prompt, and its own `decision_model.input` setting
  decides what it receives.
- **Classification** infers each call's `modality.images` from its task prompt, so
  the call sends the text alone. Setting that call's `modality.images: true` is the
  exception: it appends a wrapped placeholder to the end of the prompt, so the
  images are sent after everything else in it.

**With Placeholder (Controlled Placement):**
```yaml
task_prompt: |
  Extract the following fields from this {DOCUMENT_CLASS} document:
  {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
  
  Examine this document image:
  {DOCUMENT_IMAGE}
  
  Text content:
  {DOCUMENT_TEXT}
  
  Respond with valid JSON containing the extracted values.
```
Images are inserted exactly where `{DOCUMENT_IMAGE}` appears in the prompt. Use it
once: extraction, classification and the confidence pass all refuse a prompt that
contains it more than once, with `found N occurrences, but exactly 1 is required`.

#### Usage Examples

**Visual-First Processing:**
```yaml
task_prompt: |
  You are extracting data from a {DOCUMENT_CLASS}. Here are the fields to find:
  {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
  
  First, examine the document layout and visual structure:
  {DOCUMENT_IMAGE}
  
  Now analyze the extracted text:
  {DOCUMENT_TEXT}
  
  Extract the requested fields as JSON:
```

**Image for Context and Verification:**
```yaml
task_prompt: |
  Extract these fields from a {DOCUMENT_CLASS}:
  {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
  
  Document text (may contain OCR errors):
  {DOCUMENT_TEXT}
  
  Use this image to verify and correct any unclear information:
  {DOCUMENT_IMAGE}
  
  Extracted data (JSON format):
```

### Image Processing Configuration

The services support configurable image dimensions for optimal performance:

#### Image dimensions default to the original resolution

An empty string, or an absent dimension, sends the image at the resolution OCR
produced, which is what gives the best processing accuracy. That is the shipped
setting:

```yaml
classification:
  combined:
    llm:
      model: us.amazon.nova-2-lite-v1:0
      # Image processing settings - preserves original resolution
      image:
        target_width: ""     # Empty string = no resizing (recommended)
        target_height: ""    # Empty string = no resizing (recommended)
```

Under `strategy: split_then_classify` the equivalent blocks are
`classification.split_then_classify.splitting.llm.image` and
`classification.split_then_classify.section_classification.llm.image`; the `combined`
block above is not read. A classification call's `image` block honours only
`target_width` and `target_height` — `dpi` and `preprocessing` validate there and
do nothing, because they are OCR-stage settings and belong under `ocr.image`.

#### Custom Image Dimensions

Configure specific dimensions when performance optimization is needed:

```yaml
# For high-accuracy processing with controlled dimensions
classification:
  combined:
    llm:
      image:
        target_width: "1200"   # Resize to 1200 pixels wide
        target_height: "1600"  # Resize to 1600 pixels tall

# For fast processing with lower resolution
classification:
  combined:
    llm:
      image:
        target_width: "600"    # Smaller for faster processing
        target_height: "800"   # Maintains reasonable quality
```

#### Image Resizing Features

- **Original Resolution Preservation**: Empty strings preserve full document resolution for maximum accuracy
- **Aspect Ratio Preservation**: Images are resized proportionally without distortion when dimensions are specified
- **Smart Scaling**: Only downsizes images when necessary (scale factor < 1.0)
- **High-Quality Resampling**: Better visual quality after resizing
- **Performance Optimization**: Configurable dimensions allow balancing accuracy vs. speed

### Multi-Page Document Handling

For documents with multiple pages, the system provides comprehensive image support:

- **Automatic Pagination**: Images are processed in page order
- **No cap on page count**: there is no limit on how many pages a document may
  have. There is, however, a consequence to how many images one *request*
  carries: above 20 image blocks in a single Bedrock request every image in it is
  downscaled to 2,000 px. That is why `classification.combined.packet.window_pages`
  ships at 20 — raising it buys fewer calls at the price of resolution on all of
  them. Separately, a single image fails outright above 3.75 MiB stored or
  8,000 px on a side
- **Info Logging**: System logs image counts for monitoring purposes
- **Comprehensive Processing**: Documents of any length are fully processed

### Best Practices for Image Processing

1. **Use Empty Strings for High Accuracy**: For critical document processing, use empty strings to preserve original resolution
2. **Consider Document Types**: Complex layouts benefit from higher resolution, simple text documents may work well with smaller dimensions
3. **Test Performance Impact**: Higher resolution images provide better accuracy but consume more resources
4. **Monitor Processing Time**: Balance processing accuracy with processing speed based on your requirements
5. **Strategic Image Placement**: Position images where they provide maximum context for the specific task

## Confidence (Assessment) and Quality Assurance

### Overview

As of **config format 0.6**, per-field **confidence** and **geometry** are **outputs of
extraction**, configured under `extraction.confidence.*` and
`extraction.geometry.*` (there is no top-level `assessment.{model, geometry_mode,
...}` block anymore). Confidence assessment analyzes extraction outputs against
source documents to provide confidence scores and explanations for each extracted
attribute. See [Extraction & Confidence](./extraction-and-confidence.md) for the
full reference.

### Key Configuration Features

- **Multimodal Analysis**: Combines text analysis with document images for comprehensive confidence assessment
- **Per-Attribute Scoring**: Provides individual confidence scores and explanations for each extracted attribute
- **Token-Optimized Processing**: Uses condensed text confidence data, which is smaller than the full OCR results
- **UI Integration**: Seamlessly displays confidence results in the web interface with explainability information
- **Confidence Threshold Support**: Configurable global and per-attribute confidence thresholds with color-coded visual indicators
- **Runtime Control**: Enabled/disabled via configuration (`extraction.confidence.enabled` / `mode`), no stack redeployment required
- **Large-list batching**: Long list fields (hundreds of rows) are scored in sequential batches so every row is covered

### Confidence modes

`extraction.confidence.mode` controls *where* per-field confidence is produced:

- **`separate`** *(default)* — on the Simple (non-agentic) path, confidence runs
  as the standalone Assessment step; on the Advanced (agentic) path, it runs
  inside each extraction shard and the standalone step auto-skips.
- **`integrated`** — a single extraction inference returns values **and** inline
  confidence together (works on **both** the simple and agentic paths); the
  service splits the envelope, enriches with thresholds, and emits
  `explainability_info`, so the standalone Assessment step auto-skips.
- **`off`** — no confidence scoring (equivalent to `enabled: false`); zero LLM cost.

```yaml
extraction:
  confidence:
    enabled: true             # false disables confidence entirely (zero LLM cost)
    mode: separate            # off | separate (default) | integrated
    model: "us.amazon.nova-lite-v1:0"
    temperature: 0
    list_batch_size: 25       # rows per assessment batch for large lists
    image:
      target_width: ""        # Empty string = no resizing (recommended)
      target_height: ""       # Empty string = no resizing (recommended)
```

### Large lists (`list_batch_size`)

For complex documents with large lists (bank statements with hundreds of
transactions, line-item tables, brokerage holdings), the standalone Assessment
step **batches large lists automatically**: it slices the largest list field into
`extraction.confidence.list_batch_size` chunks (default **25**), assesses each
chunk sequentially with the shared scalars/context, then reconciles the results
so **every** list cell gets its own confidence and bounding box. A bounded
missing-row retry re-scores any rows the model dropped, so coverage reaches 100%.
`list_batch_size` is a ceiling, not the batch size itself. The batch actually used
is the smallest of three numbers: `list_batch_size`, the number of rows that fit the
confidence model's output cap (derived from the list's column count and whether the
geometry mode adds a bounding box per cell), and, for Nova Lite and Nova Micro, a
measured ceiling of 12 rows. Lower `list_batch_size` if a model still struggles to
enumerate a full chunk. Raising it reduces the number of inference calls only when the
derived size is larger than the setting, which needs a confidence model with a large
output cap and a narrow list; where the derived size is already smaller, as it is on
Nova Lite, raising it changes nothing.

> **Granular assessment is retired.** The former "granular assessment" service
> (parallel thread-pool fan-out with DynamoDB caching, formerly configured under
> `assessment.granular` / `extraction.confidence.granular`) has been **retired and
> deleted**. Large-list batching is its full replacement, and `list_batch_size` is
> the one knob. Any leftover `granular.*` keys still validate but are ignored — no
> config edit required. See
> [Granular Assessment Retirement](./migration-granular-retirement.md).

### UI Integration Configuration

Confidence results automatically appear in the web interface with color-coded displays:

- 🟢 **Green**: Confidence meets or exceeds threshold (high confidence)
- 🔴 **Red**: Confidence falls below threshold (requires review)
- ⚫ **Black**: Confidence available but no threshold for comparison

### Best Practices for Confidence Configuration

1. **Turn Confidence Off Where You Do Not Need It**: `mode: "off"` turns confidence off for every document processed with the configuration profile; there is no per-class switch. To score only some document types, process the others under a separate profile (see the confidence pitfall under [Common Configuration Pitfalls and Solutions](#common-configuration-pitfalls-and-solutions))
2. **Use Advanced (agentic) for Large Lists**: For sections that can hold more than about 400 list rows, and for very large documents, use agentic extraction — it shards both extraction and confidence assessment, and in the v0.6.16 benchmark it was the only mode that returned every row with every row confidence-scored at 1,200 rows and above (at the study's control extraction model). With Textract `TABLES` or BDA OCR it was also the cheaper mode on statements of 100 rows or more. On real-world forms Simple mode was as accurate at less than half the cost, so do not switch for forms ([config-guidance §2c](./benchmarking/config-guidance.md#2c-real-corpus-accuracy-realkie-fcc-verified-omniai-ocr-benchmark), [§3](./benchmarking/config-guidance.md#3-scaling-limits-by-document-size))
3. **Lower `list_batch_size` for Large Lists** if a chunk under-enumerates. It is a ceiling on a derived size, so raising it cuts the inference count only when the derived size is larger (see [Large lists](#large-lists-list_batch_size))
4. **Configure Appropriate Image Dimensions**: Use original resolution for maximum accuracy
5. **Monitor Resource Usage**: Track processing time and costs when using confidence features

## Evaluation and Analytics

Evaluation is documented in one place, the [Evaluation Framework](./evaluation.md)
page. Its configuration is covered there as follows:

- **The baseline bucket and the `evaluation.enabled` switch**:
  [Stack Deployment Parameters](./evaluation.md#stack-deployment-parameters) and
  [Runtime Configuration](./evaluation.md#runtime-configuration).
- **Evaluation methods and thresholds per field**:
  [Attribute-Specific Evaluation Methods](./evaluation.md#attribute-specific-evaluation-methods),
  [Supported Methods and Their Characteristics](./evaluation.md#supported-methods-and-their-characteristics)
  and [Understanding Threshold vs Match-Threshold](./evaluation.md#understanding-threshold-vs-match-threshold).
- **The baseline bucket's layout**:
  [Understanding the Baseline Structure](./evaluation.md#understanding-the-baseline-structure).
- **The ReportingDatabase tables and data retention**:
  [Aggregate Evaluation Analytics and Reporting](./evaluation.md#aggregate-evaluation-analytics-and-reporting)
  and [Data Retention and Partitioning](./evaluation.md#data-retention-and-partitioning).
- **Best practices**: [Baseline Management](./evaluation.md#baseline-management),
  [Evaluation Strategy](./evaluation.md#evaluation-strategy) and
  [Configuration Best Practices](./evaluation.md#configuration-best-practices).

## Advanced Configuration Management

### Bedrock OCR Configuration

Pipeline mode supports Amazon Bedrock LLMs (Claude, Nova) as an alternative OCR backend alongside Amazon Textract:

```yaml
ocr:
  backend: "bedrock"  # Options: "textract", "bedrock", "bda", "textract-insights", "none"
  model_id: "us.anthropic.claude-sonnet-4-6"
  max_tokens: "10000"  # output cap per page call; empty = the model's maximum
  system_prompt: "You are an expert OCR system. Extract all text from the provided image accurately, preserving layout where possible."
  task_prompt: "Extract all text from this document image. Preserve the layout, including paragraphs, tables, and formatting."
  
  # Image processing configuration for OCR
  image:
    target_width: ""     # Empty string = no resizing (recommended)
    target_height: ""    # Empty string = no resizing (recommended)
    preprocessing: true  # Enable adaptive binarization
```

`ocr.backend` takes one of five values:

| Value | Behaviour |
|---|---|
| `textract` | Amazon Textract (the default) |
| `bedrock` | LLM-based OCR through the model in `ocr.model_id`, as configured above |
| `bda` | Amazon Bedrock Data Automation. On the table-heavy statements of the v0.6.16 benchmark it tied Textract `TABLES` and `LAYOUT` on accuracy (every row and every value right) and cost the same as `TABLES` in both extraction modes; in Advanced mode both cost well under half of `LAYOUT` ([config-guidance §2a](./benchmarking/config-guidance.md#2a-ocr-backend-extraction-mode-and-confidence-mode), [§4](./benchmarking/config-guidance.md#4-cost-and-its-run-to-run-variation-5-repeats-of-one-400-row-document)) |
| `textract-insights` | Amazon Textract Insights standard output: Markdown with tables and layout, and every line and word with its confidence and bounding box. Available in fewer Regions; see [Amazon Textract Insights as an OCR backend](./textract-insights.md#as-an-ocr-backend-in-pipeline-mode) |
| `none` | No text extraction; page images only |

> ⚠️ **The value is not validated when the config is saved.** A misspelled
> backend is accepted by the configuration models and by `idp-cli
> config-validate`, and is refused only when the OCR service starts up for a
> document, which fails that document rather than the configuration. Check the
> spelling against the table above.

#### Supported Vision-Capable Models

The authoritative list is the **Model** dropdown under OCR in the configuration
editor, which is generated from the `ocr.model_id` enum in
`patterns/unified/template.yaml`. It spans the `us.`, `eu.` and `global.`
Claude and Nova families plus `qwen.qwen3-vl-235b-a22b`, Grok and the OpenAI
models, and includes the `:priority` and `:flex` Nova tiers. It is not
reproduced here, because a copy of a picklist goes stale silently — which is
what had happened to the list this paragraph replaced.

Commonly used choices:

- `us.amazon.nova-2-lite-v1:0` — the default `ocr.model_id` (used only when the
  backend is `bedrock`), and the one the v0.6.16 benchmark measured (below)
- `us.amazon.nova-lite-v1:0`, `us.amazon.nova-pro-v1:0` — Amazon Nova
- `us.anthropic.claude-haiku-4-5-20251001-v1:0`, `us.anthropic.claude-sonnet-4-6` —
  Anthropic Claude
- `qwen.qwen3-vl-235b-a22b` — Qwen vision-language model

No benchmark in this repository compares OCR models with one another, so this list
says nothing about which is more accurate on a given kind of document. Compare
candidates on a sample of your own documents, and compare their per-token prices in
`config_library/pricing.yaml`.

Select `LambdaHook` instead of a model to route OCR to your own Lambda function.

#### When to Configure Bedrock OCR

> ⚠️ **Bedrock OCR is the one backend measured to get values wrong.** On the v0.6.16
> benchmark (typed synthetic bank statements, the default OCR model Amazon Nova 2
> Lite) it returned every row, but at cell accuracy **0.9956** where Textract
> `TABLES`, Textract `LAYOUT` and BDA were all at 1.000, it got the document's
> account number and statement period right 10 times in 14 where every other
> configuration got 13 or 14, and it perturbed fixed-width identifiers such as
> account numbers. It was also the cheapest Simple-mode backend: $0.3465 per
> document against $0.5592 for Textract `TABLES`. Its OCR phase cost about $0.004
> per page against `TABLES`' $0.015 on the v0.6.14 benchmark (the OCR phase of
> `benchmarks/results/v0.6.14/core/summary.json`). Do not use it where identifiers
> or amounts matter ([config-guidance §2a, finding 4](./benchmarking/config-guidance.md#2a-ocr-backend-extraction-mode-and-confidence-mode)).
> Handwritten and low-quality documents were not measured, so the list below is
> not a measured result.

Configure Bedrock OCR for:
- **Complex layouts** or mixed content types
- **Handwritten or low-quality documents** where Textract struggles (not measured;
  test on your own documents)
- **Domain-specific documents** requiring contextual understanding
- **Unified processing** across the entire pipeline
- **Experimental or specialized use cases** requiring prompt customization

### Configuration Presets

The configuration presets are the directories under `config_library/unified/`.
The `ConfigurationPreset` stack parameter takes a directory name, though it offers
only some of them: its `AllowedValues` in `template.yaml` list which, and any other
preset can be loaded as a custom configuration instead. List that directory for the
current set; most presets carry a `README.md` saying what they are
for. Few-shot examples, for instance, are demonstrated by
`rvl-cdip-with-few-shot-examples`.

### Dynamic Configuration Updates

Configuration management features:

- **Web UI Configuration**: Update configurations through the web interface without stack redeployment
- **Configuration Library**: Organized preset configurations for different document types
- **Runtime Updates**: Changes take effect immediately without code deployment
- **Revision History**: Every save of a configuration profile cuts a numbered [revision](./configuration-profiles.md#revision-history) you can compare and restore

### Best Practices for Configuration Management

1. **Use Configuration Library**: Leverage pre-built configurations for common use cases
2. **Test Configuration Changes**: Thoroughly validate changes before production deployment
3. **Monitor Performance**: Track metrics after configuration updates
4. **Use Revision History for Rollback**: Restore an earlier revision of a profile rather than keeping a separately named copy per iteration
5. **Environment-Specific Configs**: Use separate configuration profiles for development and production
6. **OCR Backend Selection**: Choose appropriate OCR backend based on document types and requirements

## Testing and Validation

### Configuration Testing Strategy

1. **Start with Basic Configurations**
   - Simple, clear settings
   - Minimal complexity
   - Test with sample documents

2. **Add Complexity Gradually**
   - Include advanced image processing
   - Add assessment configurations
   - Handle edge cases

3. **Incorporate Advanced Features**
   - Add few-shot examples
   - Tune confidence (`list_batch_size` for large lists; consider Advanced agentic extraction)
   - Test multi-modal understanding

4. **Optimize for Performance**
   - Configure image dimensions
   - Set appropriate inference parameters
   - Balance accuracy vs cost

### Performance Monitoring Configuration

**Key Metrics to Configure:**
- Classification accuracy thresholds
- Extraction completeness targets
- Confidence score distributions
- Token usage limits
- Processing latency thresholds

**Validation Configuration:**
- Test with representative document sets
- Configure baseline comparison thresholds
- Set up failure pattern monitoring
- Configure iteration feedback loops

### Common Configuration Pitfalls and Solutions

**Pitfall: Incorrect Image Dimensions**
```yaml
# Poor - fixed small dimensions
image:
  target_width: "300"
  target_height: "400"

# Better - preserve original resolution
image:
  target_width: ""
  target_height: ""
```

**Pitfall: Missing OCR Configuration**
```yaml
# Poor - no OCR backend specified
ocr:
  # Missing backend configuration

# Better - explicit OCR backend
ocr:
  backend: "textract"  # or "bedrock", "bda", "textract-insights" or "none"; see Bedrock OCR Configuration
```

**Pitfall: Paying for confidence scoring you do not need**

Confidence assessment costs a model call per section, so on a high-volume
workload you may not want it. **There is no per-class switch.** The control is
`extraction.confidence.mode`, and it applies to every document processed with the
configuration profile:

```yaml
extraction:
  confidence:
    mode: separate     # default — a distinct inference scores every field
```

```yaml
extraction:
  confidence:
    mode: integrated   # the extraction inference emits confidence in one pass,
                       # which saves the second model call
```

```yaml
extraction:
  confidence:
    mode: "off"        # no confidence scoring at all, and no extra model call
                       # quote it — bare `off` is YAML's boolean false and is rejected
```

`integrated` does not save money: in Simple mode it cost the same as `separate`,
and in Advanced mode it cost more — about 11% more at the shipped default on a
100-row statement, and 8.6× at the benchmark's control model over seven statements
([config-guidance §2a, §2.1](./benchmarking/config-guidance.md#2a-ocr-backend-extraction-mode-and-confidence-mode)).
`"off"` is the setting that saves money, when you do not need confidence. Unlike most of the settings on this page,
`mode` *is* validated: a value other than `off`, `separate` or `integrated` is
rejected when the config is saved. If you only need confidence on *some*
document types, process them under a separate
[configuration profile](./configuration.md#configuration-profiles), selected when
the documents are uploaded, rather than trying to express it in one configuration.

> ⚠️ **A key that does not exist is not reported.** There is no
> `assessment.enabled_for_classes`, and writing one has no effect and produces no
> warning: the pre-v0.6 top-level `assessment:` block is discarded on load apart
> from the keys that have a current home, so an unrecognised key inside it leaves
> nothing for the unknown-key check to see. `idp-cli config-validate` reports
> such a config as valid, nothing appears in CloudWatch, and confidence
> assessment stays on for every class. Set `extraction.confidence.mode` instead.

---

# Shared Resources

## Common Patterns and Examples

### Standard Document Classes

**Financial Documents:**
```yaml
classes:
  - name: Payslip
    description: "Employee wage statement with earnings, deductions, and tax information"
  - name: Bank-Statement
    description: "Periodic account activity summary with transactions and balances"
  - name: W2
    description: "Annual tax document with wage and withholding information"
```

**Identification Documents:**
```yaml
classes:
  - name: US-drivers-licenses
    description: "Government-issued driving authorization with personal details and restrictions"
  - name: Bank-checks
    description: "Financial instrument for directing payment from bank account"
```

**Business Documents:**
```yaml
classes:
  - name: Homeowners-Insurance-Application
    description: "Application for property insurance with coverage details and applicant information"
```

### Attribute Patterns

**Simple Attributes:**
```yaml
properties:
  date_field:
    type: string
    description: "Specific date with clear location hint and format requirement"
    x-aws-idp-evaluation-method: EXACT
```

**Complex Nested Structures:**
```yaml
properties:
  address_group:
    type: object
    properties:
      street:
        type: string
      city:
        type: string
      state:
        type: string
      zip_code:
        type: string
```

**Dynamic Lists:**
```yaml
properties:
  transaction_list:
    type: array
    items:
      type: object
      properties:
        date:
          type: string
        amount:
          type: string
        description:
          type: string
```

### Prompt Templates

**Classification Template** (combined strategy, page granularity — under
`strategy: split_then_classify` the equivalents are
`classification.split_then_classify.splitting.llm.page.*` for the splitting call and
`classification.split_then_classify.section_classification.llm.*` for section
classification):
```yaml
classification:
  combined:
    page:
      system_prompt: "Classification expert with domain knowledge"
      task_prompt: >-
        <instructions>Clear classification steps, including when a page is a document's first page</instructions>
        <document-types>{CLASS_NAMES_AND_DESCRIPTIONS}</document-types>
        <output-format>{"class": "...", "document_boundary": "start or continue"}</output-format>
        <<CACHEPOINT>>
        <document-content>{DOCUMENT_TEXT}</document-content>
        <document-image>{DOCUMENT_IMAGE}</document-image>
```

**Extraction Template:**
```yaml
system_prompt: "Extraction expert with JSON output requirement"
task_prompt: >-
  <guidelines>Detailed extraction rules</guidelines>
  <attributes>{ATTRIBUTE_NAMES_AND_DESCRIPTIONS}</attributes>
  <<CACHEPOINT>>
  <document-data>{DOCUMENT_TEXT}</document-data>
```

### Configuration Templates

**Basic Configuration Template:**
```yaml
# Core Processing Configuration
ocr:
  backend: "textract"
  image:
    target_width: ""
    target_height: ""

classes: [Document type definitions]
classification: [Classification configuration]
extraction: [Extraction configuration]
pricing: [Cost calculation parameters]
```

**Advanced Configuration Template:**
```yaml
# Advanced Processing Configuration
ocr:
  backend: "bedrock"
  model_id: "us.amazon.nova-pro-v1:0"
  image:
    target_width: ""
    target_height: ""
    preprocessing: true

classes: [Document type definitions with examples]
classification: [Classification configuration with few-shot]
extraction: [Extraction configuration with few-shot, and confidence assessment under extraction.confidence]
hitl: [Review Routing settings]
evaluation: [Evaluation configuration]
summarization: [Summarization configuration]
pricing: [Cost calculation parameters]
```

This comprehensive guide provides the foundation for effective IDP prompt engineering and configuration management, covering all major components and best practices for optimal document processing results.