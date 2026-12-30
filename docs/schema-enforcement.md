---
title: "Schema Enforcement"
description: "Make the extraction reply match the document schema: Bedrock structured outputs or a forced tool call"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Schema Enforcement

By default, Simple extraction describes your document schema in the prompt and then
parses whatever the model returns. Two experimental settings, both off by default,
make the reply itself match the schema:

| Setting (as the editor labels it) | What it does |
|---|---|
| **Schema Enforcement: Structured Outputs** (`extraction.structured_output.enabled`) | Bedrock [structured outputs](https://docs.aws.amazon.com/bedrock/latest/userguide/structured-output.html): the reply is guaranteed to be valid JSON that matches the schema. Claude models only. |
| **Schema Enforcement: Forced Tool** (`extraction.forced_tool.enabled`) | The schema is sent as a tool the model must call. Best effort: the model can still answer in prose, which is then parsed as usual. See [Forced tool use](extraction-and-confidence.md#forced-tool-use-extractionforced_tool--experimental-off-by-default). |

Both are under **Configuration → Extraction**, shown when Extraction mode is Simple. Where structured outputs applies, it
replaces the forced tool for that request. Where it can't apply, the section runs
exactly as it would with structured outputs off.

Classification's packet calls have their own setting for the same two
mechanisms, `packet.schema_enforcement`, described in
[Schema enforcement for packet calls](classification.md#schema-enforcement-for-packet-calls).

## Should I turn it on?

Measure on your own documents first. Both settings constrain the *shape* of the
reply, not the accuracy of the values. On 75 real invoices, 3 runs each
([measurements](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/pull/1935#issuecomment-7422250444)):

- **Accuracy was the same** with the schema in the prompt, the forced tool and
  structured outputs, on Claude Haiku 5.5, Sonnet 5, Sonnet 5.5 and Opus 5.5.
- **Both kinds of enforcement lost line items on long invoices.** The model more
  often returned one row summarizing the whole table. With Claude Sonnet 5.5, list
  recall was 0.21 with the prompt and 0.13 with structured outputs. Adding this to
  the list's description brought it back to 0.22: "Return one entry for every row
  printed in the document, in document order. List every row, however many there
  are; never combine, total or summarize rows."
- **The forced tool returned the string `"null"`** for numbers the invoice didn't
  show. Structured outputs didn't.

## Supported models

| Extraction model | Structured outputs | Forced tool |
|---|---|---|
| Claude Haiku 4.5, Haiku 5.5, Sonnet 4.5, Sonnet 4.6, Sonnet 5, Opus 4.5, Opus 4.6, Opus 4.7, Opus 4.8, Opus 5 | ✅ | ✅ |
| Claude Sonnet 5.5, Opus 5.5, Sonnet 5.6, Opus 5.6 | ✅ | ❌ |
| Amazon Nova, xAI Grok, OpenAI GPT-6 Astra | ❌ | ✅ |
| OpenAI GPT-5.x, a custom Lambda hook | ❌ | ❌ |

A per-class model override is checked the same way.

## What to expect from structured outputs

- **It never fails a document.** A model it doesn't support, a schema too large for
  it, or a schema Bedrock rejects falls back, and the reason is recorded in the
  section's metadata. A request Bedrock refuses as too long, or over its images,
  is not a schema rejection: it is not sent again, and the section fails as it
  would with structured outputs off.
- **Large schemas fall back.** It allows up to 28 optional fields: the first 16 are
  sent as required but nullable, so a missing field comes back as `null`, and up
  to 12 more stay optional. Any union allowance left over makes required fields
  nullable too, still required, so they can come back `null`. Constraints it
  doesn't support, such as `minimum` or `maxLength`, are left out of the request,
  and schema validation still checks them afterwards.
- **A required field may still get a forced value.** Once the 16 nullable slots are
  used, a required field must be filled even when the document lacks it. Mark a
  field required only if every document has it.
- **An empty list may come back as rows of nulls.** On 2 of 75 invoices with no line
  items, it returned rows whose every cell was `null` instead of an empty list.
- **Exact-match precision was lower** in the first comparison: 48.6% against 53.9%
  for the prompt, on 75 invoices with Claude Sonnet 5, mostly in line-item cells.
- **The first document of a class is slower.** Bedrock compiles a schema the first
  time it sees it, which can add up to about 90 seconds. It reuses the result for
  24 hours.
- **Simple extraction only.** Advanced (agentic) extraction already uses a tool
  schema.

## Check what a section used

Each section's result records it:

```json
"metadata": {
  "structured_output": { "requested": true, "applied": true, "parsed": true, "stop_reason": "end_turn" }
}
```

A `skipped` or `rejected` entry in `structured_output` or `forced_tool` gives the
reason a setting didn't apply.

## Learn more

- [Amazon Bedrock: Get validated JSON results from models](https://docs.aws.amazon.com/bedrock/latest/userguide/structured-output.html)
- [Anthropic: Structured outputs](https://docs.claude.com/en/docs/build-with-claude/structured-outputs)
- [Extraction module README](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/extraction/README.md#structured-outputs-extractionstructured_output): implementation details
