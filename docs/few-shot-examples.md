---
title: "Few-Shot Examples in Pipeline Mode: Classification and Extraction"
description: "Implementing few-shot examples for improved accuracy"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Few-Shot Examples in Pipeline Mode: Classification and Extraction

## Overview

Pipeline mode supports few-shot example prompting, a feature that lets you provide concrete document examples with expected outputs, for both document classification and attribute extraction tasks. Examples are meant to make the model's output more accurate and consistent; the size of that effect has not been measured in this repository's benchmarks, so A/B test it on your own documents (see [Performance Considerations](#performance-considerations)).

Few-shot examples apply to **pipeline mode only** — the processing mode that runs
Amazon Textract or LLM-based OCR, then classification and extraction as separate
Bedrock inferences. They reach the model through the `{FEW_SHOT_EXAMPLES}`
placeholder in the classification and extraction prompts, and Blueprint mode runs
neither of those steps: Amazon Bedrock Data Automation performs classification
and extraction itself. Examples declared on a class are therefore ignored when
`use_aws_blueprints` selects Blueprint mode, with no error.

## What is Few-Shot Learning?

Few-shot learning enhances AI model performance by providing concrete examples alongside prompts. Instead of relying solely on text descriptions, the model can see actual document images paired with expected outputs, leading to better understanding of document patterns and more accurate results.

## Key Benefits

- **🎯 Accuracy**: Concrete examples can help a model recognise document patterns and expected formats
- **📏 Consistent Output**: Examples establish exact JSON structure and formatting standards
- **🚫 Fewer made-up values**: Examples showing the expected output can discourage invented classification or attribute values
- **🔧 Domain Adaptation**: Examples help models understand domain-specific terminology and conventions
- **💡 Better Edge Case Handling**: Visual examples clarify ambiguous cases that text descriptions might miss
- **💰 Cost with Caching**: Prompt caching can lower the cost of the examples when its prefix is read again within five minutes, as it can be when documents with the same configuration are processed close together, and on Claude models raises it when the prefix is written and not read again ([Prompt Caching with Few-Shot Examples](#prompt-caching-with-few-shot-examples))

## When to Use Few-Shot Examples

Consider using few-shot examples when:
- Your document types have subtle visual differences that are hard to describe in text
- You need consistent attribute extraction formats across documents
- You're working with domain-specific documents with specialized terminology
- Standard prompting doesn't achieve the accuracy you need
- You want to reduce the amount of prompt engineering required
- You process similar documents repeatedly and can benefit from prompt caching

## Configuration Structure

Few-shot examples are configured within document class definitions using JSON Schema format in your configuration:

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

- **`x-aws-idp-class-prompt`**: A brief description identifying this as an example of the document class (used for classification). Can include sample OCR text output to show the model what text content looks like for this class.
- **`name`**: A unique identifier for the example (for reference and debugging)
- **`x-aws-idp-attributes-prompt`**: The expected attribute extraction results in exact JSON format (used for extraction). Can include sample OCR text output to demonstrate the text from which attributes should be extracted.
- **`x-aws-idp-image-path`**: Path to example document image(s) - supports single files, local directories, or S3 prefixes (optional but recommended for better visual understanding)

> **The `x-aws-idp-*` names above are canonical; legacy camelCase is still read.**
> Earlier versions stored these three fields as `classPrompt`, `attributesPrompt`
> and `imagePath` — the container has always been `x-aws-idp-examples`, but the
> entry fields lagged behind. Both spellings behave identically wherever examples
> are consumed, so **no config needs changing**. What produces the canonical form:
> the UI's schema editor writes it (and drops the legacy alias from any example you
> edit), config migration converts it, and the shipped `config_library` presets use
> it. If an example somehow carries both, the `x-aws-idp-*` value wins.

> **Unreadable example images degrade to text-only.** If `x-aws-idp-image-path`
> cannot be read (bucket in another account/partition, object deleted, missing
> `s3:GetObject`), or names a location examples are not read from (see
> [Where example images may be read from](#where-example-images-may-be-read-from)), a warning is logged and the example is used **without** its
> image rather than failing the document. Check the Extraction/Classification
> function logs for `using example '<name>' without images` if examples look like
> they are having less effect than expected.

### Example Processing Rules

**Important**: Examples are only processed if they contain the required prompt field for the specific task:

- **For Classification**: Examples are only included if they have a non-empty `x-aws-idp-class-prompt` field
  - Examples with only `x-aws-idp-attributes-prompt` or `x-aws-idp-image-path` (but no `x-aws-idp-class-prompt`) are automatically skipped
  - Images from `x-aws-idp-image-path` are still included if the example has a valid `x-aws-idp-class-prompt`

- **For Extraction**: Examples are only included if they have a non-empty `x-aws-idp-attributes-prompt` field
  - Examples with only `x-aws-idp-class-prompt` or `x-aws-idp-image-path` (but no `x-aws-idp-attributes-prompt`) are automatically skipped
  - Images from `x-aws-idp-image-path` are still included if the example has a valid `x-aws-idp-attributes-prompt`

This ensures that examples are only used when they have the appropriate content for their respective tasks, maintaining consistency and preventing irrelevant examples from being included in the prompts.

**Example Configurations**:

```yaml
# Valid for both classification and extraction
- x-aws-idp-class-prompt: "This is an example of the class 'Invoice'"
  x-aws-idp-attributes-prompt: |
    expected attributes are:
        "InvoiceNumber": "INV-001"
  x-aws-idp-image-path: "invoice1.jpg"

# Valid only for classification (skipped during extraction)
- x-aws-idp-class-prompt: "This is an example of the class 'Invoice'"
  # No x-aws-idp-attributes-prompt - will be skipped during extraction
  x-aws-idp-image-path: "invoice2.jpg"

# Valid only for extraction (skipped during classification)
- x-aws-idp-attributes-prompt: |
    expected attributes are:
        "InvoiceNumber": "INV-002"
  # No x-aws-idp-class-prompt - will be skipped during classification
  x-aws-idp-image-path: "invoice3.jpg"

# Invalid for both (will be skipped entirely)
- name: "InvalidExample"
  # No x-aws-idp-class-prompt or x-aws-idp-attributes-prompt - will be skipped for both tasks
  x-aws-idp-image-path: "invoice4.jpg"
```

#### Enhanced Image Path Support

The `x-aws-idp-image-path` field supports multiple formats for maximum flexibility:

**Single Image File (Original functionality)**:
```yaml
x-aws-idp-image-path: "config_library/unified/rvl-cdip-with-few-shot-examples/example-images/letter1.jpg"
```

**Local Directory with Multiple Images (New)**:
```yaml
x-aws-idp-image-path: "config_library/unified/rvl-cdip-with-few-shot-examples/example-images/"
```

**S3 Prefix with Multiple Images (New)**:
```yaml
x-aws-idp-image-path: "s3://my-config-bucket/few-shot-examples/letter/"
```

**Direct S3 Image URI**:
```yaml
x-aws-idp-image-path: "s3://my-config-bucket/few-shot-examples/letter/example1.jpg"
```

When pointing to a directory or S3 prefix, the system automatically:
- Discovers all image files with supported extensions (`.jpg`, `.jpeg`, `.png`, `.gif`, `.bmp`, `.tiff`, `.tif`, `.webp`)
- Sorts them alphabetically by filename for consistent ordering
- Includes each image as a separate content item in the few-shot examples
- Gracefully handles individual image loading failures without breaking the entire process

#### Environment Variables for Path Resolution

The system uses these environment variables for resolving relative paths:

- **`CONFIGURATION_BUCKET`**: S3 bucket name for configuration files
  - Used when `x-aws-idp-image-path` doesn't start with `s3://`
  - The path is treated as a key within this bucket

- **`ROOT_DIR`**: Root directory for local file resolution
  - Used when `CONFIGURATION_BUCKET` is not set
  - The path is treated as relative to this directory

#### Where example images may be read from

Example images are configuration, so they are read only from where configuration
lives. Every path is checked before anything is listed or read:

- In a deployed stack, an `s3://` path must name the stack's **Configuration
  bucket**. A path in any other bucket, such as the Input or Output bucket, is
  refused. Inside a Lambda function with no `CONFIGURATION_BUCKET` set, every
  `s3://` path is refused.
- A key or folder must be a plain relative path: not empty, with no `..` or empty
  segment and no leading `/`. So `s3://<configuration bucket>/` (the whole bucket)
  is refused, and so is a relative path such as `../examples/a.jpg`.
- With `ROOT_DIR` (a local run), the resolved path must stay inside `ROOT_DIR`; an
  absolute path or one that climbs out of it is refused.
- In a local run with no `CONFIGURATION_BUCKET`, outside Lambda, an `s3://` path in
  any bucket is read with your own credentials, as before.

A refused path is handled like an unreadable one: a warning is logged and the
example is used without its image. To use images kept elsewhere, copy them into
the Configuration bucket and point the example there.

### Multimodal vs Text-Only Examples

Few-shot examples support both multimodal and text-only approaches:

**Multimodal Examples (Recommended)**:
- Include both `x-aws-idp-image-path` and text descriptions in prompts
- Provide visual context alongside text explanations
- Help models understand document layout and formatting
- Most effective for complex document types

**Text-Only Examples**:
- Include sample document text (OCR output) within `x-aws-idp-class-prompt` or `x-aws-idp-attributes-prompt`
- Useful when images are not available or for privacy-sensitive scenarios
- Can demonstrate text patterns and content structure
- Can still help where no images are available

**Example with OCR Text Content**:
```yaml
examples:
  - x-aws-idp-class-prompt: |
      This is an example of the class 'invoice'. 
      
      Example document text:
      INVOICE
      Invoice #: INV-2024-001
      Date: January 15, 2024
      Bill To: ACME Corp
      Total Amount: $1,250.00
      Due Date: February 15, 2024
    name: "Invoice1"
    x-aws-idp-attributes-prompt: |
      For the above invoice text, expected attributes are:
          "invoice_number": "INV-2024-001",
          "invoice_date": "January 15, 2024",
          "vendor_name": "Your Company Name",
          "customer_name": "ACME Corp", 
          "total_amount": "$1,250.00",
          "due_date": "February 15, 2024"
    # x-aws-idp-image-path is optional - can be omitted for text-only examples
    x-aws-idp-image-path: "config_library/unified/your_config/example-images/invoice1.pdf"
```

## How Few-Shot Examples Work

Pipeline mode uses few-shot examples differently for classification and extraction tasks:

### Classification Process

When classifying documents:
- **Example Scope**: Uses examples from ALL document classes
- **Purpose**: Help the model distinguish between different document types
- **Content**: Uses `x-aws-idp-class-prompt` field from examples (with optional images)
- **Benefit**: Model sees visual and/or textual examples of each class to make better classification decisions
- **Filtering**: Only examples with non-empty `x-aws-idp-class-prompt` fields are included

⚠️ **Which classification prompt carries the examples depends on
`classification.strategy`.** Every prompt example on this page edits
`classification.combined.page.task_prompt`, which is the right place under
`strategy: combined` (*Split and classify together (one call)* in the configuration
editor) — the default — with `combined.granularity: page`. With
`combined.granularity: packet` the call reads `classification.combined.packet.task_prompt`
instead; the shipped one carries the placeholder too.
Under `strategy: split_then_classify`:

- `{FEW_SHOT_EXAMPLES}` belongs in
  `classification.split_then_classify.section_classification.llm.task_prompt`, the call
  that assigns the class. The shipped prompt there carries the placeholder, so
  defining examples is enough.
- The **splitting** prompts
  (`classification.split_then_classify.splitting.llm.page.task_prompt` and
  `…llm.packet.task_prompt`) deliberately carry no class vocabulary and no
  examples — they carry `{BOUNDARY_HINTS}` instead. Withholding the class list
  and the examples from the splitting call is where split-then-classify's prefix
  saving comes from, so adding `{FEW_SHOT_EXAMPLES}` to a splitting prompt spends
  exactly the tokens the strategy exists to avoid, on a call that is only being
  asked where sections start.
- Editing `combined.page.task_prompt` under `split_then_classify` changes nothing and
  raises no error, because that block is not read.
- With `section_classification.method: embeddings` and `references: examples`, the
  examples' **images** (`x-aws-idp-examples` entries with an `x-aws-idp-image-path`)
  are the class references the embeddings compare against, not prompt text. A class
  with no loadable example image has no reference and is never chosen by the
  embeddings; its sections are labelled correctly only when they fall below a
  threshold and reach the LLM. See
  [Classification](classification.md#section-classification-by-embeddings).

### Extraction Process

When extracting attributes from documents:
- **Example Scope**: Uses examples ONLY from the class of the section being processed
- **Purpose**: Show the expected attribute extraction format and values
- **Content**: Uses `x-aws-idp-attributes-prompt` field from examples (with optional images)
- **Benefit**: Model sees concrete examples of what the extraction output should look like
- **Filtering**: Only examples with non-empty `x-aws-idp-attributes-prompt` fields are included

| Aspect | Classification | Extraction |
|--------|---------------|------------|
| **Example Scope** | ALL classes | Specific class only |
| **Prompt Field** | `x-aws-idp-class-prompt` | `x-aws-idp-attributes-prompt` |
| **Purpose** | Distinguish document types | Show extraction format |
| **Content** | Document type descriptions + optional OCR text | Expected JSON attribute values + optional OCR text |
| **Images** | Optional but recommended | Optional but recommended |
| **Filtering** | Requires non-empty `x-aws-idp-class-prompt` | Requires non-empty `x-aws-idp-attributes-prompt` |

## Setting Up Few-Shot Examples

### Step 1: Prepare Example Documents

1. **Select Representative Documents**: Choose 1-3 clear, representative examples for each document class
2. **Gather Content**: Collect both document images and/or sample OCR text output
3. **Cover Variations**: Include examples that demonstrate different formats or edge cases within each class

### Step 2: Create Example Images (Optional)

If using images, store your example document images in an accessible location:

```
config_library/unified/your_config/example-images/
├── letter1.jpg
├── letter2.png
├── email1.jpg
└── invoice1.pdf
```

For multiple images per example, you can organize them in directories:

```
config_library/unified/your_config/example-images/
├── letters/
│   ├── 001_formal_letter.jpg
│   ├── 002_informal_letter.png
│   └── 003_business_letter.jpg
├── invoices/
│   ├── invoice_simple.jpg
│   ├── invoice_complex.png
│   └── invoice_international.jpg
└── emails/
    ├── email_formal.jpg
    └── email_casual.png
```

### Step 3: Define Examples in Configuration

Add examples to each document class in your configuration file using JSON Schema format. You can use images, text, or both:

```yaml
classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: Invoice
    x-aws-idp-document-type: Invoice
    type: object
    description: "A commercial document requesting payment..."
    properties:
      InvoiceNumber:
        type: string
        description: "The unique invoice identifier..."
      TotalAmount:
        type: string
        description: "The total amount due..."
    x-aws-idp-examples:
      # Example with both image and OCR text content
      - x-aws-idp-class-prompt: |
          This is an example of the class 'Invoice'. 
          
          Sample invoice text content:
          ACME CORPORATION
          INVOICE #INV-2024-001
          Date: 01/15/2024
          Bill To: Tech Solutions Inc
          Amount Due: $1,250.00
        name: "Invoice1"
        x-aws-idp-attributes-prompt: |
          For an invoice like the above, expected attributes are:
              "InvoiceNumber": "INV-2024-001",
              "InvoiceDate": "01/15/2024",
              "VendorName": "ACME Corporation",
              "TotalAmount": "$1,250.00",
              "DueDate": "02/15/2024"
        x-aws-idp-image-path: "config_library/unified/your_config/example-images/invoice1.pdf"
      
      # Example with multiple images from directory
      - x-aws-idp-class-prompt: "These are examples of the class 'Invoice' showing different formats"
        name: "InvoiceVariations"
        x-aws-idp-attributes-prompt: |
          For invoices like these examples, expected attributes format:
              "InvoiceNumber": "string",
              "InvoiceDate": "MM/DD/YYYY",
              "VendorName": "string",
              "TotalAmount": "$X.XX",
              "DueDate": "MM/DD/YYYY or null"
        x-aws-idp-image-path: "config_library/unified/your_config/example-images/invoices/"
      
      # Example with text only (no image)
      - x-aws-idp-class-prompt: |
          This is another example of the class 'Invoice'.
          
          Text from a different invoice format:
          Invoice Number: 2024-0234
          Billing Date: March 10, 2024
          Customer: Small Business LLC
          Total: $875.50
        name: "Invoice2"
        x-aws-idp-attributes-prompt: |
          For this invoice format, expected attributes are:
              "InvoiceNumber": "2024-0234",
              "InvoiceDate": "March 10, 2024",
              "VendorName": "Service Provider Inc",
              "TotalAmount": "$875.50",
              "DueDate": null
        # No x-aws-idp-image-path - text-only example
```

### Step 4: Update Task Prompts with Cache Points

> **The shipped prompts already include `{FEW_SHOT_EXAMPLES}`.** The default
> classification `task_prompt` and all three default extraction prompt variants
> (`task_prompt`, `task_prompt_extraction_with_confidence`,
> `task_prompt_extraction_with_confidence_topk`) carry the placeholder ahead of
> `<<CACHEPOINT>>`, so defining examples on a class is enough for both services to
> use them — no prompt edit required. It is a no-op for classes with no examples
> (and for a service whose prompt field on those examples is empty). What *does*
> still need the placeholder added by hand: any config that replaces a shipped
> `task_prompt` with its own copy. A custom prompt without the placeholder silently
> ignores every example.

Ensure your classification and extraction task prompts include the `{FEW_SHOT_EXAMPLES}` placeholder and use `<<CACHEPOINT>>` for optimal performance. You can also use the `{DOCUMENT_IMAGE}` placeholder for precise image positioning:

**Standard Few-Shot Configuration:**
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

**Enhanced Configuration with Image Placement:**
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
    
        Now examine this new document:
        {DOCUMENT_IMAGE}
    
        Document text:
        {DOCUMENT_TEXT}
    
        Classification:

extraction:
  task_prompt: |
    Extract the following attributes from this {DOCUMENT_CLASS} document:
    
    {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
    
    <few_shot_examples>
    {FEW_SHOT_EXAMPLES}
    </few_shot_examples>
    
    <<CACHEPOINT>>
    
    Analyze this document:
    {DOCUMENT_IMAGE}
    
    Text content:
    {DOCUMENT_TEXT}
    
    Extract as JSON:
```

**Important**: The `<<CACHEPOINT>>` delimiter separates the static portion of your prompt (classes, few-shot examples) from the dynamic portion (document content). This lets Bedrock cache the static portion. On Claude models a cached prefix that is read again within five minutes is billed at a tenth of the input price (a twentieth on Claude Sonnet 5.5, Opus 5.5, Sonnet 5.6 and Opus 5.6), but a prefix below the model's minimum is never cached, and a prefix that is written and not read again costs about 25% more than an uncached one ([prompt caching study](./benchmarking/studies/prompt-caching.md)).

### Step 5: Configure Path Resolution (If Using Images)

If using images, set up environment variables for image path resolution:

**For Local Development:**
```bash
export ROOT_DIR=/path/to/your/project/root
```

**For S3 Deployment:**
```bash
export CONFIGURATION_BUCKET=your-config-bucket-name
```

## Prompt Caching with Few-Shot Examples

Prompt caching can lower the cost of the static part of a prompt that carries few-shot examples. Whether it does depends on the conditions below.

### How Prompt Caching Works

The `<<CACHEPOINT>>` delimiter splits your prompt into two parts:
- **Static portion** (before CACHEPOINT): Class definitions, few-shot examples, instructions
- **Dynamic portion** (after CACHEPOINT): The specific document being processed

The static portion is cached by Bedrock and reused across multiple document processing requests, while only the dynamic portion varies per document.

### Cost Benefits

Few-shot examples make the static portion of the prompt larger, and the static portion is the only part caching can discount. How much of the bill that is depends on its size relative to the document text and images after the cache point: on the `ocr-benchmark` corpus the prefix was about 1,000–2,900 of roughly 7,800 input tokens per document ([prompt caching study §6](./benchmarking/studies/prompt-caching.md#6-end-to-end-effect-on-cost)).

```yaml
# Example prompt structure for cost optimization
task_prompt: |
  You are a document classification expert.
  
  Classes: {CLASS_NAMES_AND_DESCRIPTIONS}
  
  Few-shot examples: {FEW_SHOT_EXAMPLES}
  [This section can be 1000+ tokens with multiple examples]
  
  <<CACHEPOINT>>
  
  Document to classify: {DOCUMENT_TEXT}
  [Only this section varies per document]
```

**Without caching**: Pay full token cost (static + dynamic) for every document
**With caching**: Pay the static portion once at a write premium (1.25× its input price on Claude models), then the cache-read price for it on documents that follow within five minutes, plus full cost for the dynamic portion. On Claude models a prefix that is written and not read again inside those five minutes is billed at about 25% more than it would be without caching; how much that adds to a document depends on the prefix's share of its input tokens ([prompt caching study §3](./benchmarking/studies/prompt-caching.md#3-the-cache-write-premium-on-a-document-processed-once))

**Below the minimum, nothing is cached**: Anthropic publishes a per-model minimum cacheable prefix (1,024 tokens for Claude Sonnet 5 and Sonnet 4.6, 4,096 for Claude Haiku 4.5). A shorter prefix is billed entirely at the full input price, and no error or warning is raised ([prompt caching study §1](./benchmarking/studies/prompt-caching.md#1-the-minimum-cacheable-prefix))

### Latency and output

Caching changes how the static portion is billed; it does not change the prompt the model receives. No benchmark in this repository has measured its effect on latency, so measure that on your own workload if it matters.

### Cache Optimization Tips

1. **Group similar documents**: Process documents of the same class together to maximize cache hits
2. **Stable configurations**: Avoid changing class definitions or examples frequently during processing batches
3. **Strategic placement**: Put all static content (examples, instructions) before the CACHEPOINT
4. **Monitor cache effectiveness**: Check `cacheReadInputTokens` in the run's token usage. A class whose prefix is below the model's minimum shows 0 on every request

## Best Practices

### Creating Quality Examples

1. **Use Clear, Representative Documents**
   - Choose documents that clearly represent each class
   - Include realistic OCR text samples that show typical content
   - For images: Ensure text is legible and images are high quality
   - Include typical variations within each document type

2. **Include Required Prompt Fields**
   ```yaml
   # Good - includes both x-aws-idp-class-prompt and x-aws-idp-attributes-prompt for full functionality
   - x-aws-idp-class-prompt: "This is an example of the class 'invoice'"
     x-aws-idp-attributes-prompt: |
       expected attributes are:
           "invoice_number": "INV-001",
           "total_amount": "$1,250.00"
     x-aws-idp-image-path: "invoice1.jpg"
   
   # Limited - only works for classification (extraction will skip this example)
   - x-aws-idp-class-prompt: "This is an example of the class 'invoice'"
     # Missing x-aws-idp-attributes-prompt - skipped during extraction
     x-aws-idp-image-path: "invoice2.jpg"
   ```

3. **Provide Complete Attribute Sets**
   ```yaml
   # Good - shows all attributes with realistic values
   x-aws-idp-attributes-prompt: |
     For the sample invoice text above, expected attributes are:
         "sender_name": "John Smith",
         "sender_address": "123 Main St, City, State 12345",
         "recipient_name": "Jane Doe",
         "date": "03/15/2024",
         "subject": "Business Proposal",
         "cc": null,
         "attachments": null
   
   # Avoid - incomplete attribute sets
   x-aws-idp-attributes-prompt: |
     expected attributes are:
         "sender_name": "John Smith"
         # Missing other important attributes
   ```

4. **Handle Null Values Explicitly**
   ```yaml
   x-aws-idp-attributes-prompt: |
     expected attributes are:
         "invoice_number": "INV-2024-001",
         "po_number": null,  # Explicitly show when fields are not present
         "discount": null,
         "tax_amount": "$125.00"
   ```

5. **Maintain Consistent Formatting**
   - Use consistent JSON structure across all examples
   - Follow the same date formats, currency formats, etc.
   - Ensure field names match your attribute definitions exactly

6. **Organize Multiple Images Effectively**
   When using directories or S3 prefixes with multiple images:

   ```yaml
   # Good: Use descriptive, ordered filenames
   x-aws-idp-image-path: "examples/letters/"
   # Contents: 001_formal_letter.jpg, 002_informal_letter.png, 003_business_letter.jpg

   # Good: Group related examples together
   x-aws-idp-image-path: "s3://config-bucket/examples/invoices/"
   # Contents: invoice_simple.jpg, invoice_complex.png, invoice_international.jpg
   ```

### Optimal Example Quantities

- **1-3 examples per class**: More examples aren't always better; focus on quality
- **Diverse coverage**: Include examples that cover different variations within each class
- **Balanced representation**: Provide examples for your most important document classes
- **Multiple images per example**: When using directories, 3-5 images per example typically provides good coverage

### Image vs Text-Only Considerations

**When to Use Images**:
- Complex layouts where visual structure matters
- Documents with tables, forms, or specific formatting
- When you have high-quality, clear document images available
- Privacy and security allow image sharing

**When to Use Text-Only**:
- Privacy-sensitive environments where images cannot be shared
- When working primarily with text content
- Simple document layouts where visual structure is less important
- When image quality is poor or unavailable

### Image Management (If Using Images)

- **File formats**: JPG, PNG, and PDF are supported
- **Resolution**: Use high-resolution images (300 DPI or higher recommended)
- **File size**: Balance quality with reasonable file sizes for processing efficiency
- **Naming**: Use descriptive names that make examples easy to identify
- **Organization**: Use directories to group related images for multi-image examples

### Cache-Friendly Prompt Design

- **Static content first**: Place all class definitions, examples, and instructions before CACHEPOINT
- **Dynamic content last**: Only document-specific content should come after CACHEPOINT
- **Consistent structure**: Keep the same prompt structure across processing sessions
- **Avoid frequent changes**: Don't modify examples or instructions during active processing

## Testing Your Configuration

To check that a configuration's examples load, including their images, build the
example content the classification and extraction prompts receive. This makes no
model call. The builders are the functions both services use, and the snippet runs
as written from the repository root against the `rvl-cdip-with-few-shot-examples`
preset; substitute your own configuration file and class:

```python
# Run from the repository root.
import os

import yaml

from idp_common.config.models import IDPConfig
from idp_common.utils.few_shot_example_builder import (
    build_few_shot_examples_content,
    build_few_shot_extraction_examples_content,
)

# A local x-aws-idp-image-path is resolved against ROOT_DIR (in a deployed stack,
# against the configuration bucket instead).
os.environ["ROOT_DIR"] = os.getcwd()

with open("config_library/unified/rvl-cdip-with-few-shot-examples/config.yaml") as f:
    config = IDPConfig.model_validate(yaml.safe_load(f))

# Classification: the examples of every class
examples = build_few_shot_examples_content(config)
print(f"Loaded {len(examples)} example items for classification")

# Extraction: the examples of one class (here "letter")
letter = next(c for c in config.classes if c.get("$id") == "letter")
examples = build_few_shot_extraction_examples_content(letter)
print(f"Loaded {len(examples)} example items for 'letter' class extraction")
```

An example whose image cannot be found is logged as a warning and contributes its
text only, so compare the number of image items with the images you expect.

## Performance Considerations

### Benefits
- **Accuracy**: Well-crafted examples can improve accuracy. No benchmark in this repository has measured by how much, so compare with and without examples on your own documents
- **Reduced Prompt Engineering**: Less time spent fine-tuning text descriptions
- **Consistent Outputs**: Examples establish clear formatting standards
- **Better Edge Case Handling**: Visual and textual examples help with ambiguous documents
- **Cost Efficiency with Caching**: Prompt caching bills a cached prefix (examples included) at a tenth of the input price on most Claude models (a twentieth on Claude Sonnet 5.5, Opus 5.5, Sonnet 5.6 and Opus 5.6) when it is read again within five minutes. A prefix below the model's minimum is never cached, and a cached prefix that is not read again is billed at about 25% more than uncached ([prompt caching study](./benchmarking/studies/prompt-caching.md))

### Trade-offs
- **Increased Initial Token Usage**: Examples add to prompt length, increasing initial processing costs
- **Processing Time**: Loading and including example images takes additional time (text-only examples are faster)
- **Storage Requirements**: Example images need to be stored and accessible (not applicable for text-only)
- **Configuration Complexity**: More configuration setup required

### Cost Optimization Strategies

1. **Use prompt caching when documents arrive together**: Include `<<CACHEPOINT>>` in prompts that carry few-shot examples when documents with the same configuration are processed within five minutes of each other. On Claude models a prefix that is written and not read again within five minutes pays the write premium for nothing
2. **Strategic example selection**: Focus on document classes where accuracy improvements justify the cost
3. **Consider text-only examples**: When images aren't essential, text-only examples reduce processing time
4. **Optimize image sizes**: If using images, use the smallest size that maintains clarity
5. **Batch processing**: Process similar documents together to maximize cache hits
6. **Monitor costs**: Track token usage and cache effectiveness to optimize ROI
7. **A/B test**: Compare accuracy and costs with and without examples

### Cache Performance Monitoring

Monitor these metrics to ensure optimal cache usage:
- **Cache hit rate**: Percentage of requests using cached content
- **Cost reduction**: Compare costs with and without caching
- **Processing latency**: not measured with and without caching in this repository; compare on your own workload
- **Token usage patterns**: Distribution of static vs. dynamic tokens

## Troubleshooting

### Common Issues

**Examples Not Loading**
- Verify `{FEW_SHOT_EXAMPLES}` placeholder exists in task prompts. The shipped
  extraction and classification prompts include it; a **custom** `task_prompt`
  must add it explicitly, and exactly once (the placeholder
  is ignored if it appears more than once).
- Check that examples are defined for the document classes being processed
- Ensure examples have the required prompt fields (`x-aws-idp-class-prompt` /
  `classPrompt` for classification, `x-aws-idp-attributes-prompt` /
  `attributesPrompt` for extraction)
- For image examples: Ensure image paths are correct and files exist. An
  unreadable path logs `using example '<name>' without images` and the example is
  still sent as text.

**Examples Being Skipped**
- Verify that examples have non-empty `x-aws-idp-class-prompt` field for classification tasks
- Verify that examples have non-empty `x-aws-idp-attributes-prompt` field for extraction tasks
- Check that the prompt field contains actual content, not just whitespace
- Review the example processing rules described in this documentation

**Images Not Found (If Using Images)**
- Set `ROOT_DIR` environment variable for local development
- Set `CONFIGURATION_BUCKET` for S3 deployment scenarios
- Verify image file paths in configuration match actual file locations
- For directories: Ensure the directory contains image files with supported extensions
- For S3 prefixes: Verify S3 bucket and prefix paths are correct
- Consider using text-only examples if image access is problematic

**Caching Not Working**
- Ensure `<<CACHEPOINT>>` is properly placed in task prompts
- Verify static content is before CACHEPOINT and dynamic content is after
- Check that you're using supported Bedrock models with caching enabled
- Check that the prefix before CACHEPOINT is longer than the model's minimum cacheable prefix; a shorter one is never cached and raises no error

**High Costs Despite Caching**
- Compare `cacheReadInputTokens` with `cacheWriteInputTokens`: on Claude models a write that is not read again within five minutes costs more than no caching
- Ensure you're not changing static content frequently
- Check that CACHEPOINT placement is optimal

**Inconsistent Results**
- Review example quality and ensure they're representative
- Check that `x-aws-idp-attributes-prompt` format matches expected output exactly
- Ensure examples cover the range of variations in your documents
- For text examples: Verify OCR text samples are realistic and accurate

**Poor Performance**
- Add more diverse examples for problematic document classes
- Improve example quality and accuracy
- Ensure examples demonstrate proper null value handling
- Consider mixing text and image examples for better coverage

## Example Configurations

### Complete Working Example with Caching

See `config_library/unified/rvl-cdip-with-few-shot-examples/` for a complete working configuration that demonstrates:
- Letter classification and extraction with 2 examples
- Email classification and extraction with 1 example
- Bank statement classification and extraction with 1 example whose images are a directory of pages
- Proper image path configuration
- Task prompts with few-shot placeholder integration and optimal CACHEPOINT placement

### Multi-Image Example Configuration

For using multiple images per example with JSON Schema format:

```yaml
classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: Letter
    x-aws-idp-document-type: Letter
    type: object
    description: "A formal written correspondence"
    properties:
      SenderName:
        type: string
        description: "The name of the person who wrote the letter"
      RecipientName:
        type: string
        description: "The name of the person receiving the letter"
    x-aws-idp-examples:
      # Single image example
      - x-aws-idp-class-prompt: "This is an example of the class 'Letter'"
        name: "Letter1"
        x-aws-idp-attributes-prompt: |
          expected attributes are:
              "SenderName": "John Smith",
              "RecipientName": "Jane Doe"
        x-aws-idp-image-path: "config_library/unified/your_config/example-images/letter1.jpg"
      
      # Multiple images from directory
      - x-aws-idp-class-prompt: "These are various examples of the class 'Letter'"
        name: "LetterVariations"
        x-aws-idp-attributes-prompt: |
          For letters like these examples, the expected format is:
              "SenderName": "string",
              "RecipientName": "string"
        x-aws-idp-image-path: "config_library/unified/your_config/example-images/letters/"
      
      # Multiple images from S3 prefix
      - x-aws-idp-class-prompt: "Additional letter examples from S3"
        name: "LetterS3Examples"
        x-aws-idp-attributes-prompt: |
          For these letter types, extract:
              "SenderName": "actual sender name",
              "RecipientName": "actual recipient name"
        x-aws-idp-image-path: "s3://my-config-bucket/examples/letters/"
```

### Text-Only Example Configuration

For environments where images cannot be used, using JSON Schema format:

```yaml
classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: Invoice
    x-aws-idp-document-type: Invoice
    type: object
    description: "A commercial document requesting payment"
    properties:
      InvoiceNumber:
        type: string
        description: "The unique invoice identifier"
      TotalAmount:
        type: string
        description: "The total amount due"
    x-aws-idp-examples:
      - x-aws-idp-class-prompt: |
          This is an example of the class 'Invoice'.
          
          Example invoice text:
          INVOICE
          Invoice No: INV-2024-001
          Date: January 15, 2024
          Bill To: Customer Name
          Amount: $1,250.00
        name: "Invoice1"
        x-aws-idp-attributes-prompt: |
          For the above invoice text, expected attributes are:
              "InvoiceNumber": "INV-2024-001",
              "InvoiceDate": "January 15, 2024",
              "VendorName": "Your Company",
              "TotalAmount": "$1,250.00"
        # No x-aws-idp-image-path - text-only example

classification:
  combined:
    page:
      task_prompt: |
        Classify this document: {CLASS_NAMES_AND_DESCRIPTIONS}
        Examples: {FEW_SHOT_EXAMPLES}
        <<CACHEPOINT>>
        Document: {DOCUMENT_TEXT}

extraction:
  task_prompt: |
    Extract: {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
    Examples: {FEW_SHOT_EXAMPLES}
    <<CACHEPOINT>>
    Document: {DOCUMENT_TEXT}
```

### Production-Ready Configuration

For production use with optimal caching:

```yaml
classification:
  combined:
    page:
      task_prompt: |
        You are a document classification expert. Classify the document into exactly one category.
    
        Available Categories:
        {CLASS_NAMES_AND_DESCRIPTIONS}
    
        Study these examples of each category:
        {FEW_SHOT_EXAMPLES}
    
        Instructions:
        - Analyze the document layout, content, and formatting
        - Return only the category name, no explanation
        - Consider both visual structure and text content shown in examples
    
        <<CACHEPOINT>>
    
        Document to classify:
        {DOCUMENT_TEXT}

extraction:
  task_prompt: |
    You are a document extraction expert. Extract specific attributes from this {DOCUMENT_CLASS} document.
    
    Required Attributes:
    {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
    
    Follow these examples for the expected format:
    {FEW_SHOT_EXAMPLES}
    
    Rules:
    - Return valid JSON only
    - Use null for missing values
    - Match the exact format shown in examples
    - Extract from the document text, don't invent values
    
    <<CACHEPOINT>>
    
    Document content:
    {DOCUMENT_TEXT}
```

## Future Capabilities

The few-shot examples feature continues to evolve with planned enhancements:

- **Dynamic Example Selection**: Automatically choose the most relevant examples based on document similarity
- **Quality Assessment**: Automated evaluation of example quality and recommendations for improvement
- **Confidence Integration**: Use few-shot examples to improve confidence scoring
- **Additional Formats**: Support for more example formats and metadata
- **Enhanced Caching**: More sophisticated caching strategies for different use cases
- **Hybrid Examples**: Better integration of text and image content within examples
- **Enhanced Multi-Image Support**: Advanced algorithms for optimal image selection from directories

Few-shot examples give pipeline mode concrete examples of each class, and prompt caching can lower the cost of carrying them when documents with the same configuration are processed close together. The flexibility to use images, text, or both, combined with support for multiple images per example, provides comprehensive options for different security, privacy, and performance requirements.