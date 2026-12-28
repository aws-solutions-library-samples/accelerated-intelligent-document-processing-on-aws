---
title: "EU Region Model Support and Mapping"
description: "Model availability in EU regions"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# EU Region Model Support and Mapping

## Overview

The GenAI-IDP accelerator supports deployment in EU regions with automatic model mapping between US and EU model endpoints. This document outlines the available models, mapping behavior, and fallback mechanisms.

## Complete Model Mappings

The following table shows all US to EU model mappings currently configured in the system:

| US Model | EU Model | Notes |
|----------|----------|-------|
| `us.amazon.nova-lite-v1:0` | `eu.amazon.nova-lite-v1:0` | Direct mapping |
| `us.amazon.nova-pro-v1:0` | `eu.amazon.nova-pro-v1:0` | Direct mapping |
| `us.amazon.nova-premier-v1:0` | `eu.anthropic.claude-sonnet-4-6` | **Fallback mapping.** Nova Premier reached end of life on 2026-09-14 and cannot be selected any more; the row remains so that a configuration stored before its removal is rewritten onto a working model when the stack is deployed in an EU region |
| `us.amazon.nova-2-lite-v1:0` | `eu.amazon.nova-2-lite-v1:0` | Direct mapping |
| `us.cohere.embed-v4:0` | `eu.cohere.embed-v4:0` | Direct mapping. The multi-document discovery embedding default (`discovery.multi_document.embedding_model_id`). Both produce 1024-dimension vectors |
| `us.anthropic.claude-3-haiku-20240307-v1:0` | `eu.anthropic.claude-haiku-4-5-20251001-v1:0` | **Fallback mapping.** Claude 3 Haiku is end-of-life in both regions, so the row exists to move a configuration stored before its removal onto the current Haiku-class model |
| `us.anthropic.claude-haiku-4-5-20251001-v1:0` | `eu.anthropic.claude-haiku-4-5-20251001-v1:0` | Direct mapping |
| `us.anthropic.claude-haiku-5-5` | `eu.anthropic.claude-haiku-5-5` | Direct mapping. No `:1m` pair, because 1M is this model's default context window rather than an opt-in |
| `us.anthropic.claude-3-5-sonnet-20241022-v2:0` | `eu.anthropic.claude-sonnet-4-6` | **Fallback mapping.** Claude 3.5 Sonnet is end-of-life; the EU twin was no better than the US original |
| `us.anthropic.claude-3-7-sonnet-20250219-v1:0` | `eu.anthropic.claude-sonnet-4-6` | **Fallback mapping.** Claude 3.7 Sonnet is end-of-life; same reason |
| `us.anthropic.claude-sonnet-4-20250514-v1:0` | `eu.anthropic.claude-sonnet-4-6` | **Fallback mapping.** Claude Sonnet 4 reached end of life on 2026-10-14 in both regions, so its EU twin is no better than the US original; the row remains so that a configuration stored before its removal is rewritten onto a working model |
| `us.anthropic.claude-sonnet-4-5-20250929-v1:0` | `eu.anthropic.claude-sonnet-4-5-20250929-v1:0` | Direct mapping. An AWS Health notice puts this model in legacy from 2026-10-08 with end of life on 2027-04-08; it is still invocable, so the row stays |
| `us.anthropic.claude-sonnet-4-6` | `eu.anthropic.claude-sonnet-4-6` | Direct mapping |
| `us.anthropic.claude-sonnet-4-6:1m` | `eu.anthropic.claude-sonnet-4-6:1m` | Direct mapping |
| `us.anthropic.claude-sonnet-5` | `eu.anthropic.claude-sonnet-5` | Direct mapping |
| `us.anthropic.claude-sonnet-5:1m` | `eu.anthropic.claude-sonnet-5:1m` | Direct mapping |
| `us.anthropic.claude-sonnet-5-5` | `eu.anthropic.claude-sonnet-5-5` | Direct mapping. No `:1m` pair, because 1M is this model's default context window rather than an opt-in |
| `us.anthropic.claude-opus-4-20250514-v1:0` | `eu.anthropic.claude-opus-4-5-20251101-v1:0` | **Fallback mapping.** Claude Opus 4 is end-of-life, so this row is reachable only by a configuration stored before its removal. Opus 4.5 keeps it on an Opus rather than demoting it to a Sonnet |
| `us.anthropic.claude-opus-4-1-20250805-v1:0` | `eu.anthropic.claude-opus-4-5-20251101-v1:0` | **Fallback mapping.** Claude Opus 4.1 is legacy (end of life 2027-01-08) and has no EU profile |
| `us.anthropic.claude-opus-4-5-20251101-v1:0` | `eu.anthropic.claude-opus-4-5-20251101-v1:0` | Direct mapping |
| `us.anthropic.claude-opus-4-6-v1` | `eu.anthropic.claude-opus-4-6-v1` | Direct mapping |
| `us.anthropic.claude-opus-4-6-v1:1m` | `eu.anthropic.claude-opus-4-6-v1:1m` | Direct mapping |
| `us.anthropic.claude-opus-4-7` | `eu.anthropic.claude-opus-4-7` | Direct mapping |
| `us.anthropic.claude-opus-4-7:1m` | `eu.anthropic.claude-opus-4-7:1m` | Direct mapping |
| `us.anthropic.claude-opus-4-8` | `eu.anthropic.claude-opus-4-8` | Direct mapping |
| `us.anthropic.claude-opus-4-8:1m` | `eu.anthropic.claude-opus-4-8:1m` | Direct mapping |
| `us.anthropic.claude-opus-5` | `eu.anthropic.claude-opus-5` | Direct mapping |
| `us.anthropic.claude-opus-5:1m` | `eu.anthropic.claude-opus-5:1m` | Direct mapping |
| `us.anthropic.claude-opus-5-5` | `eu.anthropic.claude-opus-5-5` | Direct mapping |
| `us.anthropic.claude-opus-5-5:1m` | `eu.anthropic.claude-opus-5-5:1m` | Direct mapping |
| `us.meta.llama4-maverick-17b-instruct-v1:0` | `eu.anthropic.claude-sonnet-4-6` | **Fallback mapping** |
| `us.meta.llama4-scout-17b-instruct-v1:0` | `eu.anthropic.claude-sonnet-4-6` | **Fallback mapping** |

### Mapping Types

- **Direct Mapping**: US model has exact EU equivalent
- **Fallback Mapping**: US model not available in EU, mapped to best available EU alternative

### Claude Sonnet 5.6 and Opus 5.6: global profile only

Claude Sonnet 5.6 and Claude Opus 5.6 have no EU geo profile. `eu.anthropic.claude-sonnet-5-6`
and `eu.anthropic.claude-opus-5-6` are rejected as invalid model identifiers, and
`list-inference-profiles` in eu-central-1, eu-west-1, eu-west-2, eu-west-3 and
eu-north-1 returns only their `global.` profiles (checked 2026-12-21). So an EU
deployment is offered `global.anthropic.claude-sonnet-5-6` and
`global.anthropic.claude-opus-5-6`, which route requests to any commercial Region,
and the `us.` ids are removed from its dropdowns. Neither model has a row in the
table above. There is no EU twin to map to, and a row onto the `global.` id would
silently move a stored choice onto a profile that sends requests outside the EU, so
a stored `us.` id for either model is left as it is for you to change. If data must
stay in the EU, these two models are not an option.

Opus 5.6 also requires the account's Bedrock data-retention mode to be set (see the
model card). In the test account, Opus 5.6 calls from eu-central-1 were refused
while that Region's mode was `inherit`, and the same calls from US Regions with
the mode set succeeded. Check `aws bedrock get-account-data-retention --region
<region>` before choosing it.

### US-Only Models (not offered in EU deployments)

The OpenAI frontier models are served via the `bedrock-mantle` endpoint and are
only available in US (and us-gov) regions — there is no EU availability and no
cross-region/geo inference. Rather than mapping them to a Claude fallback, the
`UpdateConfiguration` Lambda **removes** them from the model dropdowns when the
stack is deployed in an EU region, so they are never offered where they cannot
be called.

| Model | Availability |
|-------|--------------|
| `openai.gpt-5.4` | `us-east-1`, `us-east-2`, `us-west-2`, `us-gov-west-1` |
| `openai.gpt-5.5` | `us-east-1`, `us-east-2` |
| `openai.gpt-5.6-sol` | `us-east-1`, `us-east-2` |
| `openai.gpt-5.6-terra` | `us-east-1`, `us-east-2`, `us-west-2` |
| `openai.gpt-5.6-luna` | `us-east-1`, `us-east-2`, `us-west-2` |

See [OpenAI GPT-5.x model support](#openai-gpt-5x-models-bedrock-mantle) below.

### xAI Grok in EU regions

Grok 4.6 has **no `eu.` inference profile**. It is reachable in EU regions only
through the **global** cross-region profile:

| Model | EU availability |
|-------|-----------------|
| `us.xai.grok-4.6` | **None** — `us.`-prefixed IDs return *"The provided model identifier is invalid"* in `eu-west-1` / `eu-central-1` (verified live) |
| `global.xai.grok-4.6` | ✅ All EU regions (also APAC, Canada, and more) |

No special-case filtering was needed: the existing region filter already drops
`us.`-prefixed IDs outside US regions and keeps `global.`-prefixed ones
everywhere, so EU deployments see exactly `global.xai.grok-4.6` in the model
dropdowns. The global profile is also the cheaper of the two
($2.00/$6.00 vs $2.20/$6.60 per 1M). See [xAI Grok Models](grok-models.md).

### OpenAI GPT-6 Astra in EU regions

GPT-6 Astra is the **only OpenAI model usable in EU deployments**. Like Grok it has
no `eu.` inference profile, and is reachable in EU regions through the **global**
cross-region profile:

| Model | EU availability |
|-------|-----------------|
| `us.openai.gpt-6-astra` | **None** — the US geo profile covers `us-east-1`, `us-east-2`, `us-west-1`, `us-west-2`, `ca-central-1` only |
| `global.openai.gpt-6-astra` | ✅ All EU regions (`eu-west-1/2/3`, `eu-central-1`, `eu-north-1`) — also APAC, Canada, and South America |

No special-case filtering was needed here either: the region filter drops
`us.`-prefixed IDs outside US regions and keeps `global.`-prefixed ones, so EU
deployments see exactly `global.openai.gpt-6-astra`. Verified live against
`global.openai.gpt-6-astra` in `eu-west-1`. The global profile is also the cheaper
of the two ($10/$50 vs $11/$55 per 1M). Note this is deliberately **not** added to
the `US_ONLY_MODELS` set in `update_configuration` — that set is for the bare-ID
`bedrock-mantle` GPT-5.x models, and listing Astra there would wrongly hide it from
EU stacks. See [OpenAI Models](openai-models.md#gpt-6-astra-converse).

### Available EU Models

Based on the mappings above, the following EU models are supported:

#### Amazon Nova Models
- `eu.amazon.nova-2-lite-v1:0`
- `eu.amazon.nova-lite-v1:0`
- `eu.amazon.nova-pro-v1:0`

#### Cohere Embedding Models
- `eu.cohere.embed-v4:0` — multi-document discovery embeddings. Checked live on
  2026-10-30 in `eu-central-1`, `eu-west-1`, `eu-west-2`, `eu-west-3` and
  `eu-north-1` by calling `BedrockClient.generate_embedding` with a page image,
  which returned 1024-dimension embeddings in each; `us.cohere.embed-v4:0` was
  rejected as an invalid model identifier in `eu-central-1`. Verify your own
  Region with `aws bedrock list-inference-profiles --region <region>`

#### Anthropic Claude Models
- `eu.anthropic.claude-haiku-4-5-20251001-v1:0`
- `eu.anthropic.claude-haiku-5-5`
- `eu.anthropic.claude-sonnet-4-5-20250929-v1:0` (legacy; end of life 2027-04-08)
- `eu.anthropic.claude-sonnet-4-6`
- `eu.anthropic.claude-sonnet-4-6:1m`
- `eu.anthropic.claude-sonnet-5`
- `eu.anthropic.claude-sonnet-5:1m`
- `eu.anthropic.claude-sonnet-5-5`
- `eu.anthropic.claude-opus-4-5-20251101-v1:0`
- `eu.anthropic.claude-opus-4-6-v1`
- `eu.anthropic.claude-opus-4-6-v1:1m`
- `eu.anthropic.claude-opus-4-7`
- `eu.anthropic.claude-opus-4-7:1m`
- `eu.anthropic.claude-opus-4-8`
- `eu.anthropic.claude-opus-4-8:1m`
- `eu.anthropic.claude-opus-5`
- `eu.anthropic.claude-opus-5:1m`
- `eu.anthropic.claude-opus-5-5`
- `eu.anthropic.claude-opus-5-5:1m`

## Model Mapping Behavior

### Automatic Region Detection
The system automatically detects the deployment region and applies appropriate model mappings:

- **EU Regions**: Any region starting with `eu-` (e.g., `eu-west-1`, `eu-central-1`)
- **US Regions**: Any region starting with `us-` (e.g., `us-east-1`, `us-west-2`)

### Mapping Logic

1. **US to EU Mapping**: When deployed in EU regions, US model IDs are automatically mapped to their EU equivalents
2. **EU to US Mapping**: When deployed in US regions, EU model IDs are mapped back to US equivalents — but **only through a direct mapping**. A fallback row is one-directional by construction: reversing it would move a working configuration off the model it names and onto the retired or EU-unavailable model the row exists to escape.
3. **Fallback Behavior**: If no mapping exists in the direction being applied, the original model ID is returned unchanged

### Configuration Processing

The UpdateConfiguration lambda processes default configurations as follows:

1. **Model ID Detection**: Identifies strings containing `us.` or `eu.` prefixes
2. **Region-Based Swapping**: Swaps model IDs based on deployment region
3. **Logging**: Logs all model swaps for debugging purposes

## Important Limitations

### Fallback Mappings

**⚠️ Critical**: Some US models are not directly available in EU regions and use fallback mappings:

- **Claude Opus 4 and 4.1**: neither has an EU inference profile →
  `eu.anthropic.claude-opus-4-5-20251101-v1:0`, which keeps a stranded Opus
  configuration on an Opus rather than demoting it to a Sonnet. Opus 4.5 and
  later each have their own EU profile and are direct mappings.
- **Nova Premier**: `us.amazon.nova-premier-v1:0` →
  `eu.anthropic.claude-sonnet-4-6`. Reachable only by a
  configuration stored before Nova Premier reached end of life (2026-09-14); it
  can no longer be selected, so nothing new produces this mapping.
- **Fallback targets are chosen from Active models.** A model AWS has moved to
  legacy receives no further Service Quota increases, so landing a stranded
  configuration on one would trade a dead model for a dying one.

### Implications of Fallback Mappings

1. **Performance Changes**: Fallback models may have different speed/cost characteristics
2. **Behavior Differences**: Different models may produce varying outputs for the same input
3. **Cost Impact**: Fallback models may have different pricing structures

### Third-Party Models (US-Only)

The following third-party models are available in US regions only and have no EU cross-region inference profiles. In EU deployments, the Meta Llama 4 models fall back to Claude Sonnet 4.6, while the single-region models (Gemma, Nemotron) are not available and should not be selected:

- **Meta Llama 4 Maverick 17B**: `us.meta.llama4-maverick-17b-instruct-v1:0` → `eu.anthropic.claude-sonnet-4-6` (fallback)
- **Meta Llama 4 Scout 17B**: `us.meta.llama4-scout-17b-instruct-v1:0` → `eu.anthropic.claude-sonnet-4-6` (fallback)
- **Google Gemma 3 27B IT**: `google.gemma-3-27b-it` — single-region only, no EU availability
- **NVIDIA Nemotron Nano 12B v2**: `nvidia.nemotron-nano-12b-v2` — single-region only, no EU availability
- **Qwen3 VL 235B A22B**: `qwen.qwen3-vl-235b-a22b` — single-region only, no EU availability

### Missing Direct EU Equivalents

The following US models do not have direct EU equivalents:
- Claude 3.5 Haiku (specific version)
- Claude Opus 4 variants
- Meta Llama 4 Maverick/Scout (US cross-region only)
- Google Gemma 3, NVIDIA Nemotron, Qwen (single-region US only)

## Best Practices

### For EU Deployments

1. **Verify Model Availability**: Ensure all configured models have EU mappings before deployment
2. **Test Thoroughly**: Test document processing with actual EU model endpoints
3. **Monitor Logs**: Check UpdateConfiguration lambda logs for model swap confirmations

### Default EU Models

This repository holds no measurement that ranks models against each other in EU
regions, so this page does not label any EU model as the fastest or the best
quality. What it can state is what an EU stack runs when you do not choose: the
system defaults name mostly `us.` models, and the UpdateConfiguration Lambda
rewrites each `us.` id through the mapping table above after merging the defaults
with the selected preset. The default preset (`lending-package-sample`) overrides
none of them, so an EU deployment of it uses the following models for document
processing and chat:

| Step | Default EU model |
|------|------------------|
| Classification | `eu.amazon.nova-2-lite-v1:0` |
| Extraction | `eu.anthropic.claude-sonnet-5` |
| Confidence assessment | `eu.amazon.nova-lite-v1:0` |
| Confidence and extraction-validation escalation | `eu.anthropic.claude-sonnet-5:1m` |
| Summarization | `eu.anthropic.claude-sonnet-5:1m` |
| Chat with Document | `eu.anthropic.claude-opus-4-8:1m` |
| Agent companion chat | `eu.anthropic.claude-haiku-4-5-20251001-v1:0` |

OCR uses Amazon Textract by default, so no Bedrock model is involved in that step
unless you set `ocr.backend` to `bedrock`. Each mapping in this table is a direct
mapping, not a fallback. The table does not cover every default: evaluation, the
error analyzer, rule validation and discovery also name default models, which are
rewritten the same way, and a `global.` id such as the rule-discovery default
`global.anthropic.claude-sonnet-4-6` is left unchanged, because a global cross-region profile is not tied to
one geography.

Some models are written in code rather than stored in a configuration, and are
used only when no configuration names one: Chat with Document when neither the
chat nor the summarization section sets a model, the multi-document discovery
steps (including the reflection report written when discovered classes are saved),
schema authoring and catalog matching in synthetic data generation, and the SDK
and CLI's local discovery, which reads the system defaults directly instead of a
deployed configuration. Each of these
uses the model the deploy-time mapping would have written for the stack's
Region, so an EU stack gets the `eu.` profile. The agents' fallbacks, used when
an agent's configured model cannot be read, follow the same rule, and so does a
classification call whose model was cleared, which falls back to Nova 2 Lite:
`eu.amazon.nova-2-lite-v1:0` in an EU Region and the `us.` profile elsewhere.

The same rule covers a model setting that a configuration leaves out entirely.
The step then runs its built-in default model, translated for the stack's Region
the way the deploy-time mapping translates a stored one: for example
`eu.anthropic.claude-opus-4-8:1m` for Chat with Document in a Blueprint-mode
configuration, whose defaults carry no chat section. A model you set explicitly is
never rewritten at read time.

A configuration profile saved in an EU stack before this behaviour existed stored
the `us.` id it was given at the time, and a stored id counts as one you set, so it
is not rewritten. A stack update rewrites the profiles the deployment provides. In
a profile you created, choose the model again, or restore that setting from the
default profile, for any step that fails with an invalid model identifier.

Claude Sonnet 4.5 (`eu.anthropic.claude-sonnet-4-5-20250929-v1:0`) remains
selectable but is not the default for any step in a commercial-partition
configuration. An AWS Health notice puts it in legacy
from 2026-10-08 with end of life on 2027-04-08, and a legacy model receives no
further Service Quota increases, so do not choose it for a new configuration.

## Troubleshooting

### Common Issues

1. **Model Not Found Errors**: Check if the model has an EU mapping
2. **Access Denied**: Verify Bedrock model access is enabled for EU models
3. **Unexpected US Model Usage**: Check logs for missing mappings

## Region Availability

This feature supports all AWS regions but is specifically designed for:
- **EU Regions**: `eu-west-1`, `eu-central-1`, `eu-north-1`, etc.
- **US Regions**: `us-east-1`, `us-west-2`, etc.
- **Canada (Central)**: `ca-*` regions have their own picklist filter and default swaps, described in [Canada (Central) Region Model Support](canada-region-model-support.md)

Other regions (Asia-Pacific, etc.) will use the original model IDs without mapping.

## OpenAI GPT-5.x Models (bedrock-mantle)

> **See [OpenAI GPT-5.x Models](openai-models.md) for the authoritative,
> full support matrix and caveats.** This section summarizes how they differ
> and why they are US-only (and therefore hidden in EU-region deployments).

OpenAI's frontier models (`openai.gpt-5.4`, `openai.gpt-5.5`, and the GPT-5.6
family `openai.gpt-5.6-sol` / `-terra` / `-luna`) are integrated differently
from every other supported model.

### How they differ

| Aspect | Claude / Nova (Converse) | OpenAI GPT-5.x (Responses) |
|--------|--------------------------|----------------------------|
| API | `bedrock-runtime` Converse | `bedrock-mantle` OpenAI Responses API (REST) |
| Endpoint | boto3 `converse()` | `https://bedrock-mantle.{region}.api.aws/openai/v1/responses` |
| Auth | IAM (boto3) | IAM via **SigV4-signed HTTP** (signing name `bedrock-mantle`) |
| Inference params | temperature / top_p / top_k | reasoning models — sampling params omitted; `reasoning.effort` |
| Prompt caching | cachePoint supported | 5.4/5.5 automatic; 5.6 explicit breakpoints (`<<CACHEPOINT>>` → `prompt_cache_breakpoint`) |
| Agentic extraction | supported | **not supported** (rejected by config-validate; raises at runtime) |
| Service tiers | priority / flex / standard | **standard only** |
| Region prefix / `:1m` | yes | none |

The accelerator's `idp_common.bedrock.BedrockClient.invoke_model` detects these
model IDs and routes them to `idp_common/bedrock/openai_responses.py`, which
translates the same inputs to/from the Converse-shaped contract — so all
services (OCR, classification, extraction, assessment, summarization,
evaluation) use them with no special handling. Chat-with-Document also supports
them: the chat processor streams GPT-5.x responses via the Responses API's SSE
stream (`stream_responses_api` in `openai_responses.py`), publishing incremental
token deltas to the UI exactly like the Converse streaming path.

### Regional availability

| Model | In-Region availability | Context window |
|-------|------------------------|----------------|
| `openai.gpt-5.5` | `us-east-1`, `us-east-2` | 272K |
| `openai.gpt-5.4` | `us-east-1`, `us-east-2`, `us-west-2`, `us-gov-west-1` | 272K |
| `openai.gpt-5.6-sol` | `us-east-1`, `us-east-2` | 272K |
| `openai.gpt-5.6-terra` | `us-east-1`, `us-east-2`, `us-west-2` | 272K |
| `openai.gpt-5.6-luna` | `us-east-1`, `us-east-2`, `us-west-2` | 272K |

There is **no EU availability and no geo/global cross-region inference**. When
the IDP stack is deployed in a region where the model is not available, the
request is routed to a known-available `bedrock-mantle` region (a warning is
logged about cross-region data movement). EU-region deployments hide these
models from the dropdowns entirely.

### Reasoning effort

GPT-5.x are reasoning models — they reject `temperature`/`top_p`/`top_k` and are
instead tuned via **reasoning effort**. Each model-selectable service (OCR,
classification, extraction, assessment, summarization, evaluation) exposes a
`reasoning_effort` config field with allowed values `minimal`, `low`, `medium`,
`high` (default `medium`). It is an **OpenAI-only** parameter — ignored by
Anthropic/Nova and other model families. Set it per service in the config (or
the UI editor); for example, in `extraction`:

```yaml
extraction:
  model: "openai.gpt-5.4"
  reasoning_effort: "high"
```

### Configuration / environment variables

⚠️ **No template sets any of these, so a deployed stack runs on the defaults.** The
code reads them, but they reach no Lambda's environment through the templates and no
stack parameter feeds them — so they are for running `idp_common` outside a stack, or
for a manual per-function override that the next stack update removes. In a stack, use
the per-service `reasoning_effort` config field shown above rather than the global
fallback.

| Variable | Purpose | Default (and, today, the effective value in a stack) |
|----------|---------|---------|
| `BEDROCK_MANTLE_REGION` | Pin the bedrock-mantle region for all GPT-5.x calls | unset — derived from stack region with per-model fallback |
| `BEDROCK_MANTLE_SIGNING_NAME` | SigV4 signing service name | `bedrock-mantle` |
| `BEDROCK_MANTLE_REASONING_EFFORT` | Global fallback reasoning effort when a service config omits `reasoning_effort` | `medium` |

### IAM

Lambda execution roles that perform generation are granted
`bedrock-mantle:CreateInference` (plus `GetProject` / `ListProjects` /
`ListTagsForResources`), equivalent to the AWS-managed
`AmazonBedrockMantleInferenceAccess` policy. When using cross-account Bedrock
via a hub-account role, that role must also grant these `bedrock-mantle`
actions (see [Cross-Account Bedrock](cross-account-bedrock.md)).
