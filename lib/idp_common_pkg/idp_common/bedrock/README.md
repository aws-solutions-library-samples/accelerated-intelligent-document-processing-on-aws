Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Bedrock Integration

The GenAIIC IDP Accelerator includes a robust client for Amazon Bedrock that provides resilient model invocation with built-in retry handling, metrics collection, and helpful utilities. This integration supports all document processing patterns that utilize Bedrock models.

## Using the Bedrock Client

### Simple Function Approach

For quick, straightforward use cases, you can use the function-style interface:

```python
from idp_common.bedrock import invoke_model

# Basic model invocation
response = invoke_model(
    model_id="anthropic.claude-haiku-4-5-20251001-v1:0",
    system_prompt="You are a helpful assistant.",
    content=[{"text": "What are the main features of AWS Bedrock?"}],
    temperature=0.0,
    top_k=5
)

# Process the response
output_text = response["response"]["output"]["message"]["content"][0]["text"]
print(output_text)
```

### Class-Based Interface

For more control and advanced features, use the BedrockClient class directly:

```python
from idp_common.bedrock.client import BedrockClient

# Create a custom client
client = BedrockClient(
    region="us-east-1",
    max_retries=5,
    initial_backoff=1.5,
    max_backoff=300,
    metrics_enabled=True
)

# Invoke a model
response = client.invoke_model(
    model_id="anthropic.claude-3-sonnet-20240229-v1:0",
    system_prompt="You are a helpful assistant.",
    content=[{"text": "How does document processing work?"}],
    temperature=0.0
)

# Extract text using the helper method
output_text = client.extract_text_from_response(response)
print(output_text)
```

### What the metering key names

Every invocation returns `{"response": ..., "metering": ...}`, where the metering
key is `"{context}/bedrock/{model id}"` — for example
`"Extraction/bedrock/us.anthropic.claude-sonnet-5"`. That model ID is the one
**actually sent to Bedrock**, and it is what cost reporting prices, so which
suffixes it keeps matters:

| Suffix | In the key? | Why |
|---|---|---|
| `:flex`, `:priority` (service tier) | kept | The tier re-prices **every** request made in it (flex 0.5×, priority 1.75×) and each tier has its own `config_library/pricing.yaml` entry, so the key has to name it to pick the right rate. |
| `:1m` (long context) | **stripped** | It names no separate rate: the 1M context window is priced at the model's standard per-token rates. It is also not part of the model ID — the client removes it and sends the `context-1m-2025-08-07` beta header instead — so a key carrying it names a profile that was never invoked. |

Note that both suffixes are stripped before Bedrock is called (`parse_model_id`
lifts a service tier out into `converse_params["serviceTier"]`), so the wire
format is not what separates them — pricing is.

`idp_common.bedrock.model_utils.metering_model_id` does the stripping for
**metering keys**; use it at any new metering emission site (a unit test in
`tests/unit/bedrock/test_long_context_metering_key.py` fails if a new site builds
the key from a raw model ID). It is **not** the only place `:1m` is handled, and
it is not meant to be. Six other sites strip the suffix by hand, none of them
about pricing: `client.py` normalizes a model ID to its base family name in
`is_claude_4_7_model` and `_strip_region_and_1m` (capability predicates — which
inference parameters the model accepts); `extraction/agentic_idp.py` and the
`chat_with_document_processor` Lambda plus its vendored copy under
`chat_stream_processor/` strip it to build the ID they actually invoke with; and
`calculate_capacity/index.py` falls back to the base ID for a Service Quotas
lookup, since a `:1m` variant shares the base model's quota. Deciding what to
*call*, or which quota to read, is a different question from what a metering key
should name, so those sites deliberately do not route through
`metering_model_id`.

Until v0.6.9 the key carried `:1m`, and `pricing.yaml` gave those keys a premium
rate card — a flat 2× input / 1.5× output that never applied to any model offered
with the suffix — which overstated long-context model cost by up to 1.8× in every
report; see `docs/cost-calculator.md` and issue #899.

## Working with Embeddings

Generate text embeddings for semantic search or document comparison:

```python
from idp_common.bedrock.client import BedrockClient

client = BedrockClient()
embedding = client.generate_embedding(
    text="This document contains information about loan applications.",
    model_id="amazon.titan-embed-text-v1"
)

# Use embedding for vector search, clustering, etc.
```

`generate_embedding` also takes `image_bytes` for the multimodal models (Titan
Multimodal Embeddings, Cohere Embed v3 and v4). Cohere embeds a text **or** an
image in one request: Bedrock refuses `texts` and `images` together for v3 and
v4, so a Cohere call given both raises `ValueError` without calling Bedrock.
Titan Multimodal takes both in one request. A Cohere image is sent as a `data:`
URI; for Cohere v3 the client also sends `input_type: "image"` whatever
`input_type` the caller passed, because v3 refuses an image under any other
input type. Cohere v4 keeps the caller's `input_type` for images.

## Prompt Caching with CachePoint

Prompt caching in Amazon Bedrock bills a repeated prompt prefix at a reduced cache-read rate. On most Claude models a read is 0.1× the input price (0.05× on Sonnet 5.5, Opus 5.5, Sonnet 5.6 and Opus 5.6) and a write 1.25×, so a prefix written and not read again within five minutes costs more than no caching, and a prefix below the model's minimum is never cached (see the minimum-token note below and `docs/benchmarking/studies/prompt-caching.md`). No benchmark in this repository has measured its effect on latency. The Bedrock client provides built-in support for this via the `<<CACHEPOINT>>` tag.

### Supported Models

CachePoint functionality is only available for specific Bedrock model IDs.
`CACHEPOINT_SUPPORTED_MODELS` in `client.py` is the authoritative list; it
currently covers the Claude Haiku 4.5 / Haiku 5.5 / Sonnet 4.x-5 / Sonnet 5.5 / Sonnet 5.6 /
Opus 4.x-5 / Opus 5.5 / Opus 5.6 families (including the `:1m` variants of the models that have one) and the Nova
models — for example:

- `us.anthropic.claude-haiku-4-5-20251001-v1:0`
- `us.anthropic.claude-haiku-5-5`
- `us.anthropic.claude-sonnet-5`
- `us.anthropic.claude-sonnet-5-5`
- `us.amazon.nova-lite-v1:0`
- `us.amazon.nova-pro-v1:0`

The Canada geo profile `ca.amazon.nova-lite-v1:0` is on the list as well,
measured in ca-central-1 (2026-10-12): a 7,530-token system prompt followed by a
`cachePoint` reported `cacheWriteInputTokens=7530`, and an identical second call
`cacheReadInputTokens=7530`.

The GovCloud lending preset uses `us-gov.anthropic.claude-sonnet-5-5` for
classification and `us-gov.anthropic.claude-haiku-5-5` for extraction and the
other model-backed stages. Both profiles were verified on Converse in
`us-gov-west-1` on 2026-12-02. A synthetic system prompt with a default
`cachePoint` wrote 20,802 cache tokens on the first request and read the same
20,802 tokens on the second request for each profile.

OpenAI GPT-5.x models are deliberately absent: they are served via the
bedrock-mantle Responses API and handle caching in `openai_responses.py`.

OpenAI GPT-6 Astra is absent for a third reason: it reaches Converse, but an
explicit `cachePoint` block raises `AccessDeniedException` while its **implicit**
caching works with no request change at all (a repeated 2,707-token prefix billed
`inputTokens=2` / `cacheReadInputTokens=2707`, us-west-2, 2026-09-10). Adding it
to the list would break requests without unlocking a discount that is already
being applied.

xAI Grok models are also deliberately absent, for a different reason: explicit
`cachePoint` blocks raise `AccessDeniedException`. Grok's model card advertises
*implicit* caching (no request change needed), but that was not observed to
engage — four back-to-back identical 20,033-token prompts each reported
`cacheReadInputTokens = 0`. Do not plan cost around a caching discount for Grok.

When using unsupported models, the client will automatically remove `<<CACHEPOINT>>` tags from the content while preserving all text, and log a warning.

### Using CachePoint in Your Prompts

To implement prompt caching, insert the `<<CACHEPOINT>>` tag in your text content to indicate where caching boundaries should occur:

```python
from idp_common.bedrock.client import BedrockClient

client = BedrockClient()

# Content with cachepoint tags
content = [
    {
        "text": """This is static context that doesn't change between requests. 
        It could include model instructions, few shot examples, etc.
        <<CACHEPOINT>>
        This is dynamic content that changes with each request.
        """
    }
]

response = client.invoke_model(
    model_id="anthropic.claude-3-sonnet-20240229-v1:0",
    system_prompt="You are a helpful assistant.",
    content=content,
    temperature=0.0
)
```

### Images are fitted to Bedrock's many-image cap before every call (#994)

Immediately before `converse`, `invoke_model` sweeps the assembled request with
`idp_common.image.fit_images_in_request`. Bedrock caps each image at 8,000 px per
side normally, but at **2,000 px** once the request carries more than 20 image
blocks — counting `document` blocks and images nested in a `toolResult`. That limit
binds on the request's image **count**, so no per-image guard can see it: every page
is individually legal and the request fails as a whole with `image exceed max
allowed size for many-image requests: 2000 pixels`.

This is the only place in the library that sees a complete request, which is why the
sweep lives here rather than in each stage. It therefore covers classification,
assessment, summarization, evaluation and few-shot examples as well as extraction
(which additionally clamps at page-load time, so the reduction is auditable and the
agentic path — which builds its own requests — is covered).

The sweep is best-effort: an image it cannot resize is sent unchanged with a warning
rather than failing a request Bedrock might accept, and one aggregate `WARNING` per
request replaces the per-image line. To avoid the re-encode entirely, set the
stage's `image.target_width` / `target_height` to 2,000 or less.

The same call then holds the request's images under Bedrock's **total request
size** (#2567, `_fit_request_payload` and `idp_common.image.fit_request_image_payload`):
Bedrock refuses an over-sized request as *Input is too long for requested model*,
whatever its token count. A request whose image and document bytes are within
`BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES` (25,000,000 base64 bytes) is not copied;
one over it is copied and its images re-encoded in bounded steps until they fit.
Unlike the many-image sweep this one can raise: a request the last step still cannot
fit is refused before `converse` with `RequestImagePayloadTooLarge`, which names the
byte budget, and `converse` is not called. Any other failure inside the fit is logged
and the request is sent as it is. See the image README for where the figure comes
from, which is one measurement on one model in one Region.

Three properties worth knowing about the call site:

- **It does not mutate what the caller passed.** When the content carries no
  `<<CACHEPOINT>>` tag, `processed_content is content` — the caller's own list — so
  `_fit_request_images` counts the blocks first and, only when the cap actually
  binds, works on a `deepcopy` of the request spine (`bytes` is atomic to
  `deepcopy`, so the image payloads are shared, not duplicated). Without that, a
  cached few-shot example image or a page-image list reused by a later pass would be
  permanently downscaled by one oversized request.
- **It runs once per `invoke_model`, not once per retry.** The sweep sits before
  `_invoke_with_retry`, and re-running it would be a no-op anyway since the images
  then fit.
- **It applies to every model family, not only Claude.** The 2,000 px figure is
  measured on Claude and is legal on all of them, so clamping cannot cause a
  rejection that would not otherwise happen; not clamping risks a hard failure on a
  family that turns out to enforce a similar cap. The cost is some resolution on a
  >20-image Nova / Grok / Astra request. The `LambdaHook` path returns before the
  sweep and is unaffected.

### How CachePoint Works

When the `invoke_model` method processes your content:

1. It detects any text elements containing the `<<CACHEPOINT>>` tag
2. The text is split at each tag location
3. The client inserts a `{"cachePoint": {"type": "default"}}` element between the split text parts
4. The resulting message structure enables Bedrock to cache the preceding content

### Multiple CachePoints and Mixed Content

You can use multiple cachepoints in a single prompt and combine them with other content types:

```python
content = [
    {"text": "Static instructions for document processing<<CACHEPOINT>>"},
    {"image": {"url": "s3://bucket/document.png"}},
    {"text": "Static analysis guidelines<<CACHEPOINT>>Dynamic query about the document"}
]
```

### Benefits of Prompt Caching

- **Faster Response Times**: Avoid reprocessing the same context repeatedly
- **Reduced TTFT**: Time-To-First-Token is significantly lower for subsequent requests
- **Cost Efficiency**: Potentially lower token usage by avoiding redundant processing

> **NOTE**: To effectively use Prompt Caching, there is a [minimum number of tokens](https://docs.aws.amazon.com/bedrock/latest/userguide/prompt-caching.html#prompt-caching-models) for the cache.

### Debugging CachePoint Processing

The Bedrock client includes detailed debug logging for cachepoint processing:

```python
import logging
logging.getLogger('idp_common.bedrock.client').setLevel(logging.DEBUG)

# Now invoke_model calls will log detailed cachepoint processing information
# including word counts and split points in the content
```

### Example CachePoint Processing
See notebook [Bedrock Client Prompt Cache Testing Notebook](../../../../notebooks/misc/bedrock_client_cachepoint_test.ipynb)

## Claude Sonnet 5.6 and Claude Opus 5.6

Both models reach the ordinary Converse path, so no routing code is involved. The
ids are `us.anthropic.claude-sonnet-5-6`, `global.anthropic.claude-sonnet-5-6`,
`us.anthropic.claude-opus-5-6` and `global.anthropic.claude-opus-5-6`. Every answer
below was measured on Converse in us-east-1 on 2026-12-21 and agrees with the two
Bedrock model cards, and the two models gave the same answer to every capability
probe in the table. They differ in when a reasoning block appears and in Opus
5.6's data-retention requirement, both described below.

| Property | Answer | Where it is encoded |
|---|---|---|
| `temperature`, `top_p`, `top_k` | rejected, so the client strips them | `_CLAUDE_4_7_BASE_NAMES` |
| `output_config.effort` | `low`/`medium`/`high`/`xhigh`/`max` accepted; card default `medium` | `_CLAUDE_EFFORT_BASE_NAMES` |
| Turning thinking off | impossible: `{"type": "disabled"}` and Sonnet 5.5's `{"type": "between_tools"}` are both rejected | `_THINKING_ALWAYS_ON_BASE_NAMES` |
| Forced `toolChoice` (`any`/`tool`) | rejected; `auto` works | `FORCED_TOOL_CHOICE_UNSUPPORTED` |
| Structured outputs (`outputConfig.textFormat`) | supported | `STRUCTURED_OUTPUT_BASE_NAMES` |
| Explicit `cachePoint` | supported; minimum prefix 512 tokens | `CACHEPOINT_SUPPORTED_MODELS`, `prompt_cache.py` |
| Image tier | high resolution (one 2550x3301 page = 4,774 input tokens) | `model_utils._HIGH_RES_MODEL_PATTERN` |
| Context / output | 1M default window with no `:1m` id; 128,000 output tokens | `model_config_limits.yaml` |
| Service tier | Standard only; priority and flex are refused | not gated in the client |

**Responses carry a `reasoningContent` block before the text.** In the calls made,
Sonnet 5.6 returned one even with no effort set, Opus 5.6 returned one at `xhigh` and
`max` but not below, and both returned one in every call at `max`. Whether a block
appears depends on the prompt, so treat its presence as normal on either model.
`extract_text_from_response` concatenates the `text` blocks and skips the
reasoning block, which was checked live through `BedrockClient.invoke_model` on all
four ids.

**Three things differ from the nearest sibling, and each would fail if inherited.**
Sonnet 5.6 cannot turn thinking off, while Sonnet 5.5 can with `between_tools`. Opus
5.6 has no `:1m` id and states its real 1M window on the base id, while Opus 5.5 has a
200K sizing budget plus a `:1m` twin. And because `claude-sonnet-5` and
`claude-opus-5` are substrings of the 5.6 ids, every exact-match set above names the
5.6 models explicitly.

**Errors are generic.** Rejections of sampling parameters, forcing and thinking
payloads all return `The provided request is not valid`, so the message cannot tell
the cause apart. The gates above are the only record of the answer.

**There is no `eu.` or `ca.` profile.** EU stacks use the `global.` ids. Canada stacks
use `us.` or `global.`: the `us.` profile is active in ca-central-1 and routes partly
to it.

**Opus 5.6 needs a Bedrock data-retention mode.** Its model card says to set the
account's data-retention mode with the Data Retention API before using it. In the test
account, Opus 5.6 calls failed from eu-central-1 and ca-central-1, where the mode was
`inherit`, and succeeded from us-east-1 and us-west-2, where it was
`provider_data_share`. Sonnet 5.6 succeeded in all four. The cause is inferred from
that pattern and the card, not proven, and the failure is the same generic
`ValidationException`, so check `aws bedrock get-account-data-retention --region
<region>` first when Opus 5.6 is refused.

GovCloud: both model cards list geo inference in us-gov-east-1 and us-gov-west-1, and
the price list prices both there, but no GovCloud id is offered here because it has
not been verified with GovCloud credentials. Opus 5.6 in GovCloud is limited to
zero-data-retention customers eligible for Enterprise Frontier Safeguards.

## OpenAI GPT-5.x Models (bedrock-mantle Responses API)

OpenAI's frontier models — **GPT-5.4** (`openai.gpt-5.4`), **GPT-5.5**
(`openai.gpt-5.5`), and the **GPT-5.6** family (`openai.gpt-5.6-sol`,
`openai.gpt-5.6-terra`, `openai.gpt-5.6-luna`) — are **not** served on the
Converse API like every other model. They are available only on the
**`bedrock-mantle` endpoint via the OpenAI Responses API**. The client hides
this difference: when a model ID starts with `openai.gpt-5`, `invoke_model`
transparently routes the request to a SigV4-signed HTTP call against
`bedrock-mantle` (implemented in [`openai_responses.py`](openai_responses.py))
and returns the **same `{"response", "metering"}` structure** every caller
already expects — so no caller code changes.

```python
from idp_common.bedrock import invoke_model

# Routed automatically to the bedrock-mantle Responses API.
response = invoke_model(
    model_id="openai.gpt-5.4",
    system_prompt="You are a helpful assistant.",
    content=[{"text": "Summarize this document."}],
    max_tokens=4000,
    reasoning_effort="medium",   # OpenAI-only: minimal | low | medium | high
)
text = response["response"]["output"]["message"]["content"][0]["text"]
```

### Behavior and limitations

- **Inference params**: these are reasoning models — `temperature`, `top_p`, and
  `top_k` are ignored. Control output via `reasoning_effort`
  (`minimal`/`low`/`medium`/`high`, default `medium`). The default can be set
  globally with the `BEDROCK_MANTLE_REASONING_EFFORT` env var.
- **Input modalities**: text and images only. Converse `document` blocks (e.g.
  whole-PDF input) are **not** supported and are dropped — callers needing PDF
  ingestion (Discovery) must use a Claude/Nova model.
- **Prompt caching**: differs by generation. GPT-5.4/5.5 cache **automatically**
  (any prefix > ~1,024 tokens, populated server-side and reused on repeat calls,
  no cache-write charge; `<<CACHEPOINT>>` markers are stripped). GPT-5.6
  caches **explicitly** — a `<<CACHEPOINT>>` marker (or `cachePoint` block) is
  translated into `prompt_cache_options`/`prompt_cache_breakpoint` with a
  deterministic `prompt_cache_key` derived from the cached prefix. Cache reads
  and (5.6-only) cache writes are metered via `cacheReadInputTokens` /
  `cacheWriteInputTokens`. Note: this is separate from `CACHEPOINT_SUPPORTED_MODELS`,
  which governs the Converse path only.
- **Service tiers**: standard only (no `:priority`/`:flex`).
- **Regions**: US only. GPT-5.4 in `us-east-1`, `us-east-2`, `us-west-2`,
  `us-gov-west-1`; GPT-5.5 in `us-east-1`, `us-east-2`; GPT-5.6 Sol in
  `us-east-1`, `us-east-2`; GPT-5.6 Terra/Luna add `us-west-2`. No EU/global;
  GovCloud is GPT-5.4 only. When the configured region lacks the model, the
  request is routed to a known-available region (override with
  `BEDROCK_MANTLE_REGION`).
- **Agentic extraction / Discovery**: not supported (the Strands path and
  Discovery's PDF document blocks are incompatible); these are rejected by
  `idp-cli config-validate` and guarded at runtime.

### Schema-enforced output (`output_schema`, opt-in)

The Responses API has its own constrained-decoding format, separate from the
Converse `outputConfig.textFormat` that Claude models take on `bedrock-runtime`
(see [Structured outputs](#structured-outputs-outputconfig)). It accepts:

```
text.format = {"type": "json_schema", "name": ..., "schema": {...}, "strict": true}
```

Note the field is **`text.format`** (the Responses API shape), *not* the Chat
Completions `response_format`.

```python
from idp_common.bedrock.openai_responses import invoke_responses_api

result = invoke_responses_api(
    client=default_client,
    model_id="openai.gpt-5.4",
    system_prompt="Extract the invoice fields.",
    content=[{"text": ocr_text}],
    max_tokens=4000,
    max_retries=3,
    context="Extraction",
    output_schema=class_schema,        # opt-in; None = unchanged behaviour
    output_schema_name="Invoice",
)
```

The return value is the same `{"response": ..., "metering": ...}` structure as
always — including the disjoint `inputTokens` accounting — so no downstream
consumer changes.

**Opt-in means opt-in.** With `output_schema=None` (the default) no `text` key is
added to the request body and every code path, including the error paths, is
byte-identical to what it was before the parameter existed.

**Schema normalization.** `to_strict_json_schema()` is applied automatically. It
is pure, non-mutating and idempotent, and it enforces the three rules strict mode
requires: `additionalProperties: false` on every object, every declared property
listed in `required`, and originally-optional properties widened to a nullable
union (`"type": ["string", "null"]`) so requiring them does not change semantics.
It also strips `x-*` vendor extensions (`x-aws-idp-*`, `x-aws-stickler-*`), which
are unknown keywords to the endpoint's schema validator. Two caveats: a property
that is a bare `$ref` cannot be widened and stays genuinely required; and the
exact keyword allow-list the endpoint enforces is undocumented, so other keywords
pass through verbatim rather than being silently dropped.

**Failure modes are raised, never swallowed.** All three are `RuntimeError`
subclasses, so existing `except RuntimeError` handlers still catch them:

| Exception | Trigger | Intended handling |
|---|---|---|
| `OutputSchemaRejectedError` | terminal 4xx while a schema was attached | catch and retry with `output_schema=None` (prompt-based schema); the endpoint's error text is preserved verbatim |
| `OutputRefusalError` | a `refusal` content block (note `status` can still be `completed`) | a refusal is not an empty extraction — surface it; `.refusal` and `.metering` are attached |
| `IncompleteOutputError` | `status == "incomplete"` (usually `max_output_tokens`) | partial text is invalid JSON under constrained decoding; raise `max_tokens` or shard the input; `.reason` and `.metering` are attached |

The refusal/incomplete errors carry `.metering` because the request was billed;
record it before re-raising if you account for cost.

> **Not yet live-verified.** `text.format` + `strict: true` is the documented
> OpenAI Responses API contract, and the AWS Responses API documentation defers to
> it for request-field details while listing the endpoint's behaviour differences
> (structured output is not among them). It has **not** been exercised against a
> live GPT-5.x deployment from this repo. Until it is, do not treat this as a hard
> guarantee — keep validating the parsed result against the schema downstream.
> `invoke_model()` on `BedrockClient` does not forward `output_schema` yet either;
> call `invoke_responses_api` directly, or plumb it through the client first.

### Streaming

For interactive use (e.g. Chat-with-Document), `stream_responses_api` yields
incremental text deltas, then a final `{"metering": ..., "text": ...}` dict:

```python
from idp_common.bedrock import stream_responses_api
from idp_common.bedrock.client import default_client

for item in stream_responses_api(
    client=default_client,
    model_id="openai.gpt-5.4",
    system_prompt="Answer concisely.",
    content=[{"text": "What is the total due?"}],
    max_tokens=2000,
    context="ChatWithDocument",
    reasoning_effort="low",
):
    if isinstance(item, str):
        print(item, end="")        # incremental token delta
    else:
        metering = item["metering"]  # final usage record
```

### Detecting these models

```python
from idp_common.bedrock import is_openai_responses_model

is_openai_responses_model("openai.gpt-5.4")          # True
is_openai_responses_model("us.anthropic.claude-...")  # False
```

For the full support matrix and IAM/env-var details, see the
[OpenAI GPT-5.x Models](../../../../docs/openai-models.md) guide.

## Helper Methods

The BedrockClient provides useful utilities for common tasks:

### Prompt Formatting

```python
from idp_common.bedrock.client import BedrockClient

client = BedrockClient()

template = """
Please analyze this {DOCUMENT_TYPE}:

<document>
{CONTENT}
</document>

Extract the following fields: {FIELDS}
"""

substitutions = {
    "DOCUMENT_TYPE": "invoice",
    "CONTENT": "Invoice #12345\nDate: 2023-05-15\nAmount: $1,250.00",
    "FIELDS": "invoice_number, date, amount"
}

formatted_prompt = client.format_prompt(template, substitutions)
```

Substitution is done with the `%` operator rather than `str.format`, so that a
brace sequence in the operator's own prompt text — a JSON example, or a
`{NAME}` the caller offers no value for — is left alone instead of raising
`KeyError`. `format_prompt` escapes every `%` in the template to a literal
before it rewrites `{KEY}` to `%(KEY)s`, which is the ordering that matters: a
prompt saying "over 90% confident" renders as written, a `%(FOO)s` the author
typed survives as prompt text, and an already-doubled `%%` still renders as one
`%`. Escaping after the rewrite instead would double-escape the conversions the
function itself introduced and emit `%(DOCUMENT_TEXT)s` where the value belongs.

Values are not re-scanned — they are inserted by the `%` operator, which does
not re-read what it wrote — so a `%` arriving from a class description, an
attribute description or an OCR page needs no handling at the call site.

Comments (`{# ... #}`) are removed from the template first
(`idp_common.prompt_comments.strip_prompt_comments`), so a comment is never sent
and a placeholder that appears only inside a comment does not satisfy
`required_placeholders`. Templates loaded through the runtime config reader
already arrive without comments; this covers a template handed to
`format_prompt` directly. Only the template is stripped: substituted values, such
as document text that itself contains `{#`, are inserted as they are.

`required_placeholders` is a check on the **template**, not on the substitutions
dict: it asks whether the prompt offers a slot the caller needs to fill, and
raises `ValueError` naming the missing ones.

### Response Text Extraction

```python
# Extract text from a complex response structure
text = client.extract_text_from_response(response)
```

Both extraction helpers scan **every** content block rather than indexing
`content[0]`. Reasoning models (Claude Sonnet 5 / 4.6+, and any model with
extended thinking on) emit one or more `reasoningContent` blocks *before* the
answer block, so `content[0]` is frequently not the answer.

## Streamed calls (`stream=True`)

`invoke_model(..., stream=True)` calls `converse_stream` with the same parameters
and assembles the events into the response `converse` returns: the same
`output.message.content` blocks (text, `toolUse` with its `input` parsed,
`reasoningContent`), `stopReason`, `usage`, `metrics` and the optional fields. Callers
and metering read it unchanged. The assembly is
`idp_common.bedrock.converse_stream.assemble_converse_stream`.

The reason to stream is the read timeout. `converse` is a single HTTP response, so
the client's read timeout (`CONFIDENCE_READ_TIMEOUT_SECONDS`, 300 s) bounds the whole
generation, and a request whose answer takes longer than that to produce times out on
every attempt. In a stream the same timeout bounds only the gap between two events.

An error event inside the stream reaches the retry ladder renamed to the spelling
`converse` uses (`throttlingException` becomes `ThrottlingException`), so a code the
ladder retries at request time, such as a throttle or `ServiceUnavailableException`,
is retried the same way mid-stream. `ModelStreamErrorException` has no request-time
counterpart and is not in the ladder's list: it is raised at once, and the extraction
handler surfaces it as `TransientError`, so Step Functions retries the step, except
when its message is the "invalid sequence as part of ToolUse" outcome, which
`idp_common.utils.transient_errors` classifies as deterministic (#895) and which fails
the section. The ladder does not retry it in-call because it cannot tell that outcome
apart, and would spend the invocation on attempts that fail the same way.

The call is also bounded by the Lambda invocation: it is not started inside
`DEADLINE_RESERVE_SECONDS` of the deadline, and a stream still delivering events there
is stopped, with a transient error. A stream that has stalled waits for the read
timeout, which can end past the reserve. A model Bedrock does not serve on
`ConverseStream` answers with a `ValidationException` naming streaming, and the call
is then sent once unstreamed. The refusal is remembered for the life of the process
under the model and the request features that can decide it (tools, structured output,
a guardrail), so later calls of that shape go unstreamed directly, while a different
shape for the same model still streams. A call
stopped mid-stream is not metered, because Bedrock reports usage in the stream's last
event.

A streamed call can also be stopped by the caller. `stream_watch` is a callable that
returns a new watch for each attempt: an object whose `feed(text)` is given every text
and tool-input delta of the reply, never reasoning, and returns True to stop reading.
The client then closes the stream, which ends the generation, and returns the reply
assembled so far with the `stopReason` `stopped_by_watch`
(`converse_stream.STOPPED_BY_WATCH`, not a value Bedrock sends), the watch's `fired`
value as `stoppedByWatch`, and no `usage`, for the reason above; its metering entry
holds only `requests: 1`, so a caller that prices the call must fill in the tokens.
Simple extraction passes `idp_common.extraction.repetition.RepetitionStreamWatch` to
stop a reply that has fallen into a repetition loop (#3083, see the
[extraction README](../extraction/README.md)).

Simple-mode extraction streams; every other caller uses `converse` unless it passes
`stream=True`. The flag is ignored for a Lambda hook and an OpenAI Responses model, and
a structured-output request is sent unstreamed under a botocore whose `ConverseStream`
does not take `outputConfig`.

## Structured outputs (`outputConfig`)

Bedrock structured outputs constrains decoding to a JSON Schema, so a reply that
ends normally is guaranteed to be JSON matching it. `invoke_model(...,
output_config=...)` passes a Converse `outputConfig` through:

```python
from idp_common.bedrock.client import supports_structured_output
from idp_common.bedrock.structured_output import converse_output_config, prepare_schema
from idp_common.bedrock.tool_schema import restore_names, sanitize_tool_schema

clean, name_map = sanitize_tool_schema(class_schema)
prepared = prepare_schema(clean)
if supports_structured_output(model_id) and prepared.fits:
    out = client.invoke_model(
        model_id=model_id, system_prompt=system, content=content,
        output_config=converse_output_config(prepared.schema, "extracted_fields"),
    )
    if out["response"]["stopReason"] == "end_turn":
        fields = restore_names(json.loads(client.extract_text_from_response(out)), name_map)
```

| Piece | What it does |
|---|---|
| `structured_output_unsupported_reason(model_id)` / `supports_structured_output` | The capability gate. An allowlist, `STRUCTURED_OUTPUT_BASE_NAMES`, of the Claude models whose Bedrock model card lists structured outputs; every Claude model the solution offers is on it, and a test fails if one is offered without being decided. Lambda hook, GPT-5.x, Nova, Grok and Astra are refused, as is a botocore whose service model lacks Converse `outputConfig` (read from the installed model, not a version number). |
| `prepare_schema(schema)` | Makes a sanitized schema acceptable: `additionalProperties: false` on every object, `$ref` inlined, only the documented keyword subset kept (`minItems` clamped to 1), and the limits of **16** union-typed and **12** optional properties met by listing optional properties in `required` and making them nullable while the union allowance lasts (a required nullable field comes back `null`; an optional string was measured coming back `""`). Returns a `PreparedSchema` with `fits`, `reason` and an `audit()` of what changed. |
| `converse_output_config(schema, name, description)` | The Converse carrier. The schema is a JSON **string** there. Property order is kept as authored, not sorted: the model emits fields in schema order, and alphabetizing them was measured to change extracted values. Insertion order is deterministic, so an identical schema still hits Bedrock's 24-hour grammar cache. |

`invoke_model` raises `ValueError` before any request when the model cannot take it,
or when the dict is not a `textFormat` JSON Schema with a string `schema`.

Things to know before relying on it:

- **The first request for a new schema compiles a grammar**, which can take up to
  ~90 s. The client read timeout is 300 s, above the 120 s the user guide asks for.
- **A schema can still be rejected at run time.** The optional-property limit is
  enforced during compilation, so "Schema is too complex" can arrive as a
  `ValidationException` up to ~90 s in. Catch it and retry without the format.
- **Only `end_turn` is a complete answer.** A `max_tokens` stop returns incomplete
  JSON even under constrained decoding, and a refusal or filter is not an answer.
- **Not compatible with citations**; Bedrock returns a 400 if both are requested.
- **Verified live** (us-east-1, 2026-11-11): every Claude model in
  `STRUCTURED_OUTPUT_BASE_NAMES` accepts it, alongside `output_config.effort`
  where the model takes effort; Amazon Nova answers "This model doesn't support the
  outputConfig field"; 13 optional properties fail with "Schema is too complex"
  after ~80 s, 17 union-typed are refused at once; and a `type` array beside an
  `enum` is refused ("Enum value ... does not match declared type").
- Source: the Bedrock user guide,
  [Get validated JSON results from models](https://docs.aws.amazon.com/bedrock/latest/userguide/structured-output.html).

## Tool Use (`toolConfig` / `toolChoice`)

`invoke_model` accepts two optional parameters that put a JSON Schema on the
wire as a Converse tool, which is the strongest output-shape enforcement
available on `bedrock-runtime`:

```python
TOOL_CONFIG = {                      # build this ONCE per document class
    "tools": [
        {
            "toolSpec": {
                "name": "extract_fields",
                "description": "Return the extracted fields.",
                "inputSchema": {"json": class_json_schema},
            }
        }
    ]
}

response = client.invoke_model(
    model_id="us.anthropic.claude-sonnet-5",
    system_prompt="You extract fields from documents.",
    content=[{"text": document_text}],
    tool_config=TOOL_CONFIG,
    tool_choice={"tool": {"name": "extract_fields"}},   # force the tool
)

data = client.extract_tool_use_from_response(response)   # dict, or None
if data is None:
    # A model can accept a toolConfig and still answer in prose.
    data = json.loads(extract_json_from_text(client.extract_text_from_response(response)))
```

When both parameters are omitted (the default) the request is identical to one
made before tool support existed — no `toolConfig` key is sent.

### The `tool_choice` contract

`toolChoice` is a *member of* `toolConfig` in the Converse API. It is accepted as
a separate parameter here purely as a convenience:

- `tool_config` is passed through **verbatim**, so you can also just embed
  `"toolChoice"` inside it and omit the parameter.
- When both are given, `tool_choice` is merged into a **shallow copy** of
  `tool_config` (your dict is never mutated). If `tool_config` already carried a
  different `toolChoice`, the parameter wins and a warning is logged.
- `tool_choice` **without** `tool_config` raises `ValueError` — Converse rejects
  a `toolChoice` with no tools.

Valid modes: `{"auto": {}}`, `{"any": {}}`, `{"tool": {"name": "..."}}`.

⚠️ **Carrying a `toolConfig` and being able to FORCE the call are two different
capabilities, and one model has the first without the second.** `{"auto": {}}` is
accepted wherever `supports_tool_config()` is True. The two forcing modes are not:
**Claude Opus 5.5 rejects both** with `tool_choice: type "tool" and "any" are not
supported for this model.`, while answering `auto` normally and emitting a
`toolUse` block. Ask `supports_forced_tool_choice(model_id)` (or
`forced_tool_choice_unsupported_reason` for the message) before forcing;
`_resolve_tool_config` raises `ValueError` rather than letting the request spend
its retry budget on a 400 that cannot succeed.

Because a forced `toolChoice` is the strongest shape enforcement `bedrock-runtime`
offers, there is no equivalent to fall back to on such a model — so
`extraction.forced_tool` degrades to the prose schema and records the reason in the
section's audit metadata. Every other currently selectable Claude and Nova family
accepts all three modes.

### Property names: sanitize before you send (#709)

Bedrock enforces `^[a-zA-Z0-9_.-]{1,64}$` on `toolSpec.inputSchema` property
keys. Document classes are authored for humans, so `"Account Number"` and
`"Purchase Date and Time"` are normal — **4 of the 152 shipped preset classes
contain names Bedrock would reject** (`bank-statement-sample`,
`lending-package-sample`, `lending-package-sample-govcloud`,
`rvl-cdip-package-sample`).

`invoke_model` **refuses** such a schema with a `ValueError` naming the offending
paths. It deliberately does not sanitize for you: renaming here would return a
response keyed by names you never asked for, with no map to reverse it — silently
renaming every field of every extraction. Do both halves yourself:

```python
from idp_common.bedrock.tool_schema import restore_names, sanitize_tool_schema

clean, name_map = sanitize_tool_schema(class_schema)   # "Account Number" -> "Account_Number"
response = client.invoke_model(..., tool_config=tool_config_for(clean))
fields = restore_names(model_output, name_map)          # and back again
```

`sanitize_tool_schema` leaves an already-valid name **byte-identical** (so a
working schema is unaffected and `name_map.is_empty()` makes `restore_names` a
no-op), resolves collisions with a deterministic numeric suffix rather than
merging two fields into one, and truncates to 64 characters.

> **It sanitizes recursively, and that is deliberate.** Bedrock's own check is
> **top level only** — a bad key inside an object property, inside `array.items`,
> or inside a `$defs` entry is accepted *today*. Relying on that would break the
> moment a class is wrapped in a list, and the day AWS makes the check recursive.
> The `ValueError` reports nested offenders for the same reason.

> **`$defs` definition names are renamed too, and every `$ref` follows.** Bedrock's
> rule never covered definition names, so they were originally left alone — but
> the *model* has to resolve the pointer that names them, and Claude Sonnet 5 does
> not resolve `#/$defs/Account Holder Address`: it emitted the group as a
> serialized JSON **string**, making every section with a spaced group name
> schema-invalid while Sonnet 4.6 resolved it fine (#783). Definitions are now
> sanitized with the same rules, local `$ref` pointers (raw or percent-encoded)
> are rewritten to match, the rename is recorded in `name_map.defs_renamed`, and
> each `$ref` node without a `type` gains the definition's `type` as belt and
> braces — the explicit `"type": "object"` made Sonnet 5 return an object even
> for the pointer it otherwise mis-resolved. The name map is then *linked*: each
> property whose `$ref` resolves to a definition shares that definition's map, so
> `restore_names` puts a `$ref`'d group's authored names back however many
> definitions the class has (it used to guess only when there was exactly one),
> and a pointer it cannot follow leaves those names sanitized rather than
> restoring them against the wrong map. Container detection resolves `$ref` too:
> a `$ref` to a shared *string* definition is a string, never parsed as a group.

### Capability gate

There are **two** gates here, on two different questions, and a model can pass the
first and fail the second.

**Can it carry a `toolConfig` at all?** (`supports_tool_config()` /
`tool_config_unsupported_reason()`.) Every model that reaches the Converse API can,
so there is no per-family allow-list (unlike `CACHEPOINT_SUPPORTED_MODELS`). Two
routes in `invoke_model` bypass Converse and therefore **cannot**:

| Route | Why |
|---|---|
| `model_id="LambdaHook"` | posts a Converse-shaped payload to a customer-owned Lambda, which need not implement tool use |
| OpenAI GPT-5.x (`openai.gpt-5.*`) | served by the bedrock-mantle Responses API, which has its own tools schema |

**Can the call be FORCED?** (`supports_forced_tool_choice()` /
`forced_tool_choice_unsupported_reason()`, keyed on `FORCED_TOOL_CHOICE_UNSUPPORTED`
by base name so every region prefix, the `:1m` variant and an inference-profile ARN
resolve to one entry.) This one **does** need a denylist, because of two models:

| Model | Why |
|---|---|
| Claude Opus 5.5 (`anthropic.claude-opus-5-5`) | carries a `toolConfig` and answers `toolChoice: auto` with a `toolUse` block, but rejects `{"any": {}}` and `{"tool": {...}}`: `tool_choice: type "tool" and "any" are not supported for this model.` |
| Claude Sonnet 5.5 (`anthropic.claude-sonnet-5-5`) | the identical behaviour and the identical error, verified live on Converse (`us.anthropic.claude-sonnet-5-5`, us-east-1, 2026-10-14). |
| Claude Sonnet 5.6 (`anthropic.claude-sonnet-5-6`) and Claude Opus 5.6 (`anthropic.claude-opus-5-6`) | the same behaviour, verified live on Converse (us. profiles, us-east-1, 2026-12-21); both model cards allow `tool_choice` `auto` and `none` only. The rejection now comes back as the generic `The provided request is not valid`, not the message above. |

⚠️ **The answer is not a property of the family, and Sonnet 5.5 is what proves it.**
Claude **Sonnet 5** accepts both forcing modes, so the Sonnet family spans both
answers exactly as the Opus family does. Since `claude-sonnet-5` is a *substring* of
`claude-sonnet-5-5`, only the exact base-name lookup gets this right — a gate written
against the shorter id would wrongly refuse forcing for Sonnet 5 too.

The model most likely to be added to this list by assumption is **Claude Haiku
5.5** — it shares both 5.5 models' sampling-parameter rejections and their effort
control, so "another 5.5" is the natural guess. It accepts both forcing modes and
emits the `toolUse` block (verified live on Converse,
`us.anthropic.claude-haiku-5-5`, us-west-2, 2026-10-08), so it is deliberately
absent.

Consult the forcing gate whenever you pass `tool_choice`; `auto` never needs it.
`extraction.forced_tool` already does, and falls back to the prose schema with the
reason in its audit metadata.

xAI Grok and OpenAI GPT-6 Astra reach Converse, so they **do** support
`toolConfig` — verified live with all three `toolChoice` modes
(`auto`/`any`/`tool`) for Grok and with a forced `toolChoice` for Astra, each
emitting a `toolUse` block. This is the reason both are allowed for agentic
extraction while GPT-5.x is not. Note the gate is about the ROUTE, not the vendor:
`openai.gpt-6-astra` passes it, `openai.gpt-5.6-sol` does not.

A separate gate, `supports_document_blocks()` /
`document_blocks_unsupported_reason()`, covers whole-PDF `document` content
blocks. Three families fail it — GPT-5.x (text + image only on the Responses
API), xAI Grok (*"This model doesn't support documents"*) and GPT-6 Astra
(*"This model doesn't support the document field for user messages"*) — which is
what excludes them from Discovery. Use it the same way as the tool-config gate.

**Inference-profile ARNs.** `is_grok_model()`, `is_astra_model()`,
`strips_sampling_params()`, `is_claude_4_7_model()`, `is_claude_effort_model()`,
`thinking_can_be_disabled()`, `thinking_disable_payload()`,
`forced_tool_choice_unsupported_reason()` and
`document_blocks_unsupported_reason()` resolve
inference-profile ARNs (via `resolve_model_id_from_arn`) before matching, so a
config that names
`arn:aws:bedrock:...:inference-profile/us.anthropic.claude-sonnet-5` — the form
recommended for cost-allocation tagging, and the only form GovCloud accepts — is
gated the same as the bare ID. **Opaque
`application-inference-profile/<uuid>` ARNs are the exception**: the underlying
foundation model cannot be determined without a `GetInferenceProfile` call, so
these gates return the permissive answer for them. A Grok application inference
profile will therefore bypass the sampling-param strip and the document-block
refusal and fail at the Bedrock call instead. (`_is_model_cachepoint_supported`
does make the control-plane call, if you need a model for how to resolve one.)

Passing `tool_config`/`tool_choice` for either route raises `ValueError` — the
schema is never silently dropped. Branch beforehand if you need a text fallback:

```python
from idp_common.bedrock.client import supports_tool_config, tool_config_unsupported_reason

if supports_tool_config(model_id):
    ...  # tool-based path
else:
    logger.info("No tool use: %s", tool_config_unsupported_reason(model_id))
    ...  # prompt-based schema path
```

### Caveats before you add a caller

- **A forced `toolChoice` is best effort, not a guarantee** — always validate the
  returned object. The guarantee is Bedrock structured outputs on Converse:
  `output_config` on `invoke_model`, sent as `outputConfig.textFormat` (see
  [Structured outputs](#structured-outputs-outputconfig)). `toolSpec.strict`, an
  InvokeModel `output_config.format` and `response_format` are not used here; all
  three were rejected (`Extra inputs are not permitted`) on both Converse and
  InvokeModel when last measured, and none has been re-measured.
- **Property names must be sanitized by the caller.** Converse rejects
  *top-level* `inputSchema.json.properties` keys that don't match
  `^[a-zA-Z0-9_.-]{1,64}$` (`Property keys should match pattern ...`). Names like
  `"Account Number"` appear in several shipped class schemas, so a schema taken
  straight from configuration can fail. `invoke_model` does **not** sanitize;
  rename recursively (even though only the top level is enforced today) and map
  the response keys back.
- **Keep the `toolConfig` deterministic per class.** Tools render *before*
  `system` in the prompt-cache prefix, so changing the tool schema invalidates
  the entire cached prefix — system prompt included. A stable per-class
  `toolConfig` caches normally (measured: +~400 cached input tokens); a
  per-request one destroys cache hits silently.
- A tool-using response has `stopReason == "tool_use"`; a prose answer has
  `end_turn`. Existing truncation checks elsewhere in the library only look for
  `max_tokens`, so they are unaffected.

## The LambdaHook route

`invoke_model(model_id="LambdaHook", model_lambda_hook_arn=...)` invokes a
`GENAIIDP-` Lambda function with a Converse-shaped payload instead of calling
Bedrock ([Lambda Hook Inference](../../../../docs/lambda-hook-inference.md)). A
payload is JSON, so binary content is staged in S3 first, under `temp/lambdahook/`
in the staging bucket: the `lambda_hook_staging_bucket` constructor argument, else
`WORKING_BUCKET`.

- **Images** become `image.source.s3Location`. With no staging bucket, or a failed
  upload, the image is sent inline with a warning. Content with no image is sent
  as it is, with no warning, whether or not a staging bucket is set.
- **Documents** become `document.source.s3Location`, keeping `format` and `name`.
  With no staging bucket, or a failed upload, the call raises `ValueError` instead:
  serialised inline, a document's bytes reach the hook as the text of a Python
  `b'...'` literal, which no hook can use.

Which configuration settings and which call sites reach this route, and which
cannot yet, is listed in `idp_common.config.lambda_hook_coverage`; a new
`BedrockClient(...)`, Strands model or runtime client fails
`scripts/tests/test_lambda_hook_coverage.py` until it is added there.
`tests/unit/test_lambda_hook_zero_direct_calls.py` drives one call per hookable
setting through this route with every model-runtime client replaced by one that
fails on use.

Chat with Document reaches this route through
`idp_common.chat_models.invoke_chat_lambda_hook` (context `ChatWithDocument`) when
the profile's `chat.model` is `LambdaHook`; `chat_lambda_hook_arn()` says which
function a profile names, and `chat_enabled()` reads `chat.enabled`.

## Guardrail Support

This module includes built-in support for Amazon Bedrock Guardrails, which help enforce content safety, security, and policy compliance across all Bedrock model interactions. Since the integration passes the Guardrail ID and version directly to Bedrock API calls, all Guardrail policy types are supported — including content filters, topic restrictions, PII detection, and [Automated Reasoning Checks](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-automated-reasoning.html) for formal verification of model outputs.

### Configuring Guardrails

Guardrails are configured via environment variables:

- `GUARDRAIL_ID_AND_VERSION`: Contains the Guardrail ID and Version in format `id:version`

An unset or empty variable, an empty half, or a value that does not split into
exactly two parts means no guardrail, and every request is sent exactly as it would
be without one.

### How Guardrail Integration Works

Within `idp_common` and the Lambdas built on it, the variable is parsed in one
place, `idp_common.bedrock.guardrail`, and each model-call path attaches the result
in the shape its API takes. (The knowledge base resolver's
`retrieve_and_generate` call parses the variable with its own code.)

| Path | API | What is attached | Helper |
|---|---|---|---|
| `BedrockClient.invoke_model` (and the module-level `invoke_model`) | `converse` | `guardrailConfig` | `guardrail_config_from_env()` |
| `create_strands_bedrock_model` and agentic extraction | Strands `BedrockModel` | `guardrail_id`, `guardrail_version`, `guardrail_trace` | `strands_guardrail_kwargs()` in `idp_common.agents.common.strands_bedrock_model` |
| A direct `converse` / `converse_stream` call (the chat processors) | `converse_stream` | `guardrailConfig` | `guardrail_config_from_env()` |
| A direct `invoke_model` call (the Z3 rule translator) | `invoke_model` | `guardrailIdentifier`, `guardrailVersion`, `trace` | `guardrail_invoke_model_params()` |

`BedrockClient.get_guardrail_config()` returns the same dict as
`guardrail_config_from_env()`. Debug logs show when a guardrail is applied.

Code that builds its own request rather than going through `BedrockClient` or the
factory must attach the guardrail with one of these helpers.
`scripts/tests/test_model_call_guardrail.py` enforces that. It finds every
`BedrockModel(`, `converse(`, `converse_stream(`, `invoke_model(` and
`invoke_model_with_response_stream(` in `lib/`, `src/lambda/`, `nested/*/src/` and
`patterns/*/src/` by AST. A `getattr` counts when its method name is a literal,
a loop variable over a literal sequence of names or a module-level tuple of them,
or a module-level string. Each call must go through one of the paths above,
attach the guardrail itself, or be listed with its own reason.

A wrapper that replaces a client's `converse_stream` or `converse`, as the agent
deadline and request-size guards do, passes in one shape only. The wrapper is a
class holding just an `__init__` that stores the wrapped method and a
`__call__(self, **request)` that calls it with `**request`, and `request` is
changed only by adding keys other than `guardrailConfig`. The model call is then
made by the code that calls the client, and that code is checked where it builds
the request. A wrapper of any other shape, or one around `invoke_model`, is
reported like a direct call. The gate's docstring lists what the check does not
see, such as what a wrapper does to the response.

Two paths do not send the guardrail:

- **Embeddings.** `generate_embedding` calls `invoke_model` on an embedding model,
  and the request carries no guardrail.
- **OpenAI GPT-5.x models.** `BedrockClient.invoke_model` sends these to the
  Responses API on the `bedrock-mantle` endpoint (`openai_responses.py`), and that
  request carries no guardrail. When one is configured, the first such request in
  each process logs a warning.

### Example with Guardrails

```python
import os
from idp_common.bedrock import invoke_model

# Set the environment variable (typically configured in Lambda environment)
os.environ["GUARDRAIL_ID_AND_VERSION"] = "your-guardrail-id:Draft"

# Call invoke_model normally - guardrails are applied automatically
response = invoke_model(
    model_id="anthropic.claude-3-sonnet-20240229-v1:0",
    system_prompt="You are a helpful assistant.",
    content=[{"text": "Tell me about security best practices."}],
    temperature=0.0
)
```

## Generation Parameter Configuration

The Bedrock client supports key generation parameters that control the output behavior of foundation models. Understanding these parameters is crucial for optimizing model performance for different document processing tasks.

### Understanding Generation Parameters

#### Temperature

Temperature controls the randomness of model outputs by scaling the probability distribution of next tokens:

- **Low temperature (0.0-0.3)**: More deterministic, focused outputs ideal for factual extraction
- **Medium temperature (0.4-0.7)**: Balanced outputs with some creativity
- **High temperature (0.8-1.0)**: More diverse and creative outputs

#### Top-p (Nucleus Sampling)

Top-p (nucleus sampling) computes the cumulative distribution over all token options in decreasing probability order and cuts it off once it reaches the specified probability threshold:

- Lower values (0.1-0.5): More focused on high-probability tokens
- Higher values (0.6-1.0): Includes more diversity in possible tokens

**Important**: Anthropic recommends adjusting either temperature OR top-p, but not both simultaneously, as this can lead to unpredictable generation behavior.

#### Top-k

Top-k limits the selection to only the k highest probability tokens before temperature/top-p logic runs:

- Lower values (5-20): Narrows token selection for more predictable outputs
- Higher values (50-200): Allows for more diverse language

### Parameter Implementation by Model Family

Different Bedrock models implement these parameters with varying defaults, naming conventions, and parameter placements:

- **Claude models**:
  - Default values: temperature=1.0, top_p=0.999, top_k=250 (wide open)
  - Parameters use snake_case: `temperature`, `top_p`, `top_k`
  - Implementation: `top_k` is placed in `additionalModelRequestFields`
  - **Reasoning effort** (Sonnet 5, Sonnet 5.5, Sonnet 4.6, Opus 4.5–4.8, Opus 5,
    Opus 5.5, Fable 5, Haiku 5.5 — see `is_claude_effort_model()`, which is the
    authority; every list of this set in the tree is a copy of it):
    `reasoning_effort` (`low`/`medium`/`high`/`xhigh`/`max`) maps to
    `additionalModelRequestFields.output_config.effort`.
    Ignored for Sonnet 4.5 / Haiku 4.5 (they 400 on it). `budget_tokens` is
    rejected — use effort. Verified live: effort changes output-token spend.
    **Haiku 5.5 is the first Haiku that takes effort**, so the Haiku family is
    split across the two sentences above: 4.5 rejects it, 5.5 accepts it (default
    `medium`, like Opus 5.5). Unlike Opus 5.5, thinking can still be disabled on
    it — and the model card adds a constraint this client does not model: with
    thinking disabled the effort level is capped at `high`.

    **Turning thinking OFF is three different answers across the three 5.5
    models, so ask rather than construct the field.** `thinking_can_be_disabled()`
    says whether it can be turned off at all, and `thinking_disable_payload()`
    returns the value to send:

    | Model | `thinking_can_be_disabled` | payload |
    |---|---|---|
    | Claude Opus 5.5 | `False` | none — effort is the only control |
    | Claude Haiku 5.5 | `True` | `{"type": "disabled"}` |
    | Claude Sonnet 5.5 | `True` | `{"type": "between_tools"}` |

    On **Opus 5.5** effort is the *only* thinking control: `thinking: {"type":
    "disabled"}` is rejected at every effort level (`"thinking.type.disabled" is
    not supported for this model`), so lowering effort is how you reduce thinking
    spend there. Its own default is
    `medium`, one level below the `high` the rest of the family defaults to, so
    leaving `reasoning_effort` unset is not the same choice on Opus 5.5 as it is on
    Opus 5.
    On **Sonnet 5.5** thinking *can* be turned off, but only with
    `{"type": "between_tools"}` — `{"type": "disabled"}` returns a 400 whose message
    names the replacement (verified live, `us.anthropic.claude-sonnet-5-5`,
    us-east-1, 2026-10-14). Its default effort is `high`, the ordinary one, **not**
    the `medium` that Opus 5.5 and Haiku 5.5 carry. The Converse path in `client.py`
    never sends a `thinking` field, so nothing in the product constructs any of
    these requests today; the pair of functions exists so a caller that wants to
    asks once instead of finding the 400 in production.
  - **max_tokens**: an OPTIONAL cap. It is `Optional[int]` in every service
    config (default `None`; an empty string in stored config also parses to
    `None`), and each service passes the value straight through. When `None`
    the client resolves the model maximum from `get_model_max_output_tokens()`
    — so leaving it unset (the default everywhere) means "use the model's max
    output". Set a positive value only to cap output below the model max. OCR
    passes `None` (no config knob); extraction/confidence have no `max_tokens`
    field at all and request the model maximum — except a confidence call on Nova
    Lite/Micro, which passes a row-sized output budget
    (`sizing.confidence_output_budget`) because that model was measured looping to
    its cap. The limits
    come from the DynamoDB Configuration Table when `CONFIGURATION_TABLE_NAME`
    is set (seeded from `config_library/model_config_limits.yaml` at deploy and
    editable in the web UI under "View / Edit Model Limits"; cached ~60s per
    container), falling back to the on-disk `config_library/` YAML offline.
    Omitting `maxTokens` would let Bedrock apply a small truncating default.
    If a request still exceeds the model cap, the client parses the true limit
    from the `ValidationException` and retries once.

- **Nova models**:
  - Limits differ within the family, so `model_config_limits.yaml` gives the
    members whose Bedrock model card names a different window their own entry
    ahead of the family pattern: Nova 2 Lite (`nova-2-lite`, every geo, global
    and service-tier id) has a 1,000,000-token input window and 64,000 output
    tokens, Nova Micro 128,000 input and 10,000 output, and Nova Pro, Nova Lite,
    Nova Premier and any other Nova 2 id 300,000 input and 10,000 output. Nova 2
    Pro has no Bedrock model card, so it keeps the conservative family values.
    Because the client requests the model maximum when `max_tokens` is unset, a
    Nova 2 Lite call with no cap asks for 64,000 output tokens, and Bedrock holds
    that amount of the tokens-per-minute quota until the request finishes. The
    system defaults therefore set `max_tokens: 10000` for the short-reply steps
    that use Nova 2 Lite (the three classification calls, `ocr.max_tokens` and
    `evaluation.llm_method.max_tokens`).
  - Default values: temperature=0.7, topP=0.9, topK≈50 (moderately constrained)
  - Parameters use camelCase: `temperature`, `topP`, `topK`
  - Implementation: `topK` is placed in `additionalModelRequestFields.inferenceConfig`

- **OpenAI GPT-5.x models** (`openai.gpt-5.*`):
  - Reasoning models — `temperature`/`top_p`/`top_k` are **not used** (ignored)
  - Controlled instead via `reasoning_effort` (`minimal`/`low`/`medium`/`high`)
  - Served on the `bedrock-mantle` Responses API, not Converse — see the
    [OpenAI GPT-5.x Models](#openai-gpt-5x-models-bedrock-mantle-responses-api)
    section above

- **xAI Grok models** (`us.xai.grok-4.6`, `global.xai.grok-4.6`):
  - Reasoning model — `temperature` and `topP` are **hard-rejected** with a 400
    naming the field, so `strips_sampling_params()` omits the whole sampling
    group (`top_k` was never forwarded for non-Claude families). This is a
    stronger contract than GPT-5.x, where the params are merely ignored.
  - **Reasoning effort**: always on, defaults to `low`. `reasoning_effort` maps
    to `additionalModelRequestFields.reasoning.effort` and accepts
    `none`/`low`/`medium`/`high`/`xhigh` — **not** `max` (Grok 400s on it), and
    **not** Claude's `output_config.effort` carrier (silently ignored here).
  - **max_tokens** rides in `inferenceConfig.maxTokens`, the Converse-standard
    field and the default for every non-Claude family. Claude's
    `additionalModelRequestFields.max_tokens` is *accepted but silently ignored*
    by Grok, so a wrong carrier fails open (uncapped output) rather than loudly.
  - Served on Converse, so `toolConfig` works with all three `toolChoice` modes
    — this is why Grok supports **agentic extraction** and GPT-5.x does not.
  - Cannot accept `document` content blocks (`supports_document_blocks()` is
    False), which excludes it from Discovery. See
    [xAI Grok Models](../../../../docs/grok-models.md).
  - Not in `CACHEPOINT_SUPPORTED_MODELS`: explicit `cachePoint` blocks raise
    `AccessDeniedException`, and the advertised implicit caching was not
    observed to engage. `<<CACHEPOINT>>` markers are stripped from the text.

- **OpenAI GPT-6 Astra** (`us.openai.gpt-6-astra`, `global.openai.gpt-6-astra`):
  - **Converse, not the Responses API.** This is the one thing to internalize:
    despite the `openai.` prefix, Astra is NOT on the `bedrock-mantle` path its
    GPT-5.x stablemates use. `is_openai_responses_model()` matches `openai.gpt-5`
    and therefore returns False for Astra, which is what routes it to Converse.
    `tests/unit/test_bedrock_astra.py` pins that so widening the GPT-5.x prefix
    cannot silently steal this model.
  - CRIS-only: there is no in-region form on `bedrock-runtime` (the bare
    `openai.gpt-6-astra` is rejected — "Invocation of model ID ... with on-demand
    throughput isn't supported"). `us.` covers the US geo, `global.` covers every
    Region including the EU and APAC ones, which is why EU deployments can use it
    (see `filter_models_by_region` in `update_configuration`).
  - Reasoning model — `temperature` and `topP` are **hard-rejected** with a 400
    naming the field, same contract as Grok, so `strips_sampling_params()` omits
    the whole sampling group.
  - **Reasoning effort**: always on. `reasoning_effort` maps to
    `additionalModelRequestFields.reasoning.effort` — Grok's carrier — but a
    **third vocabulary**: `none`/`low`/`medium`/`high`/`xhigh`/`max`. That is
    `CLAUDE_EFFORT_LEVELS` plus `none`. It accepts `max` (Grok 400s on it) and
    rejects `minimal` (GPT-5.x accepts it). Claude's `output_config.effort` is
    **rejected** here ("Unknown parameter: 'output_config'"), not merely ignored,
    so the carrier must be exactly right. See `ASTRA_EFFORT_LEVELS`.
  - **max_tokens** rides in `inferenceConfig.maxTokens` (the Converse-standard
    field). Cap is 128,000 against a 1,050,000-token context window.
  - Served on Converse, so `toolConfig` works and `toolUse` is emitted under a
    forced `toolChoice` — Astra supports **agentic and forced-tool extraction**,
    unlike GPT-5.x. `_validate_agentic_openai` gates on the mantle route, not the
    vendor, so it allows Astra by construction.
  - Cannot accept `document` content blocks ("This model doesn't support the
    document field for user messages"), which excludes it from Discovery — the
    one gate where it IS treated like GPT-5.x.
  - Not in `CACHEPOINT_SUPPORTED_MODELS`: explicit `cachePoint` blocks raise
    `AccessDeniedException`. Unlike Grok, though, its **implicit caching
    demonstrably works** on this path — a repeated 2,707-token prefix billed
    `inputTokens=2` with `cacheReadInputTokens=2707`. No request change is needed,
    and the existing metering already records `cacheReadInputTokens`, so the
    discount reaches cost reports without any code here.
  - Service tiers: **Standard only**. `flex` and `priority` are rejected, so no
    tier-suffixed IDs are offered.
  - `bedrock-mantle` does serve Astra, but only in `us-west-2` and without CRIS or
    application inference profiles. The accelerator deliberately does not use that
    route: Converse gives worldwide Regions, tool use, guardrails, cost-allocation
    profiles and caching, while mantle would add only server-side tools and
    explicit cache breakpoints. See
    [OpenAI Models](../../../../docs/openai-models.md).

**Common implementation details**:
- Temperature is always included in the main `inferenceConfig`, except for the
  sampling-param-stripped models (Claude 4.7+, xAI Grok, OpenAI GPT-6 Astra)
- top_p is added to `inferenceConfig` as "topP"
- `maxTokens` goes in `inferenceConfig` for every family EXCEPT Claude, which
  uses `additionalModelRequestFields.max_tokens`

### Task-Specific Best Practices

For document understanding tasks, we recommend the following parameter settings:

1. **Key Information Extraction**:
   - Temperature: 0.0 (deterministic)
   - Top-p: 0.1 (focused on highest probability tokens)
   - Top-k: 5 (restrict to most likely tokens)
   - Rationale: Maximizes precision and consistency for structured data extraction

2. **Classification**:
   - Temperature: 0.0 (deterministic)
   - Top-p: 0.1 (focused)
   - Top-k: 5 (restricted)
   - Rationale: Ensures consistent classification decisions with minimum variance

3. **Summarization**:
   - Temperature: 0.0 (deterministic)
   - Top-p: 0.1 (focused but allows some flexibility)
   - Top-k: 5 (moderately restricted)
   - Rationale: Balances factual accuracy with coherent narrative flow

Remember: As Anthropic recommends, adjust either temperature OR top-p, but not both simultaneously. For document processing tasks that require high accuracy and consistency, we've found that using a temperature of 0.0 with a low top-p value (0.1) provides the most reliable results.

## Resilience Features

The BedrockClient automatically handles common failure scenarios:

- Exponential backoff with jitter for rate limits and transient errors
- Intelligent classification of retryable vs. non-retryable errors
- Every transport failure botocore's own `standard` retry mode treats as transient
  is retried: its two base classes `ConnectionError` (a failed or timed-out
  connection, a proxy failure, and a TLS session that broke, `SSLError`) and
  `HTTPClientError` (a read timeout, a connection dropped before the response arrived,
  a broken response stream). botocore's own retries are pinned to one attempt, so each
  ladder is the only layer that sees them, and each catches the same tuple,
  `model_utils.BOTOCORE_TRANSIENT_TRANSPORT_ERRORS`: `_invoke_with_retry` (counted as
  `BedrockTimeouts`), `_generate_embedding_with_retry` (`BedrockEmbeddingTimeouts`),
  the bedrock-mantle ladder and the agentic retry decorators in
  `utils/bedrock_utils.py`. The ladders used to list subclasses, so a broken TLS
  session and, earlier, a dropped connection failed the call on its
  first attempt, and the embedding ladder retried no transport failure at all
  (#1706, #2386).
- What arrives under those bases and fails identically on every attempt is not
  retried, and the call counts as a non-retryable error (`BedrockNonRetryableErrors`,
  `BedrockEmbeddingNonRetryableErrors`) on its first attempt:
  - a TLS **certificate that failed verification**, which botocore reports with the
    same `SSLError` class as a broken session
    (`model_utils.is_certificate_verification_failure`);
  - a TLS negotiation the server refused — an OpenSSL reason such as
    `WRONG_VERSION_NUMBER` (an `https` client on a plaintext port),
    `NO_SHARED_CIPHER` or a `*_ALERT_HANDSHAKE_FAILURE` alert;
  - a CA bundle path (`verify=` or `AWS_CA_BUNDLE`) that names no file;
  - an `HTTPClientError` wrapping a `ValueError` or `TypeError`, which is how botocore
    reports a request it could not build (an invalid header value, a malformed proxy
    URL).

  `model_utils.is_deterministic_transport_failure` is that rule, and it is the one
  `utils.transient_errors` applies at the task level, so a failure the processing
  step will not retry is not retried inside the call first. It finds the botocore
  exception through `__cause__` too, so the agentic decorator judges an error Strands
  raised `from` it the same way. It lives in `model_utils` because `utils` imports
  `bedrock.model_utils` and `model_utils` imports nothing else from `idp_common` at
  import time.
  `tests/unit/bedrock/test_transport_retry_vocabulary.py` pins the tuple to botocore's
  checker, builds the `SSLError`s through a real `bedrock-runtime` client, and runs
  every ladder over the deterministic shapes in `tests/unit/_transport_errors.py`;
  `tests/unit/bedrock/test_retry_ladder_bounds.py` does the same for a dropped
  connection.
- An HTTP 500, 502, 503 or 504 reply is retried whatever error code it carries, on
  both `_invoke_with_retry` and `_generate_embedding_with_retry`. That includes the
  bare status botocore uses as the code when a reply names no error type (`"500"`,
  message `"Internal Server Error"`), which used to be logged as "Non-retryable
  Bedrock error" and fail the call on its first attempt (#2036). A 501 or a 4xx is
  still not retried on these two ladders; the bedrock-mantle path keeps its own rule
  and retries any status of 500 or above. Each retry is logged as a server error and
  counts in `BedrockThrottles` (or `BedrockEmbeddingThrottles`) like any retryable
  error. The category metric goes by the code first: a 503 counts in
  `BedrockServiceUnavailable`, the circuit breaker's default trigger, unless its code
  names another category (a throttle carrying a 503 counts as `BedrockThrottling`).
  The rule is `model_utils.http_server_error_status`. The agentic retry decorators
  in `utils/bedrock_utils.py` apply it to Bedrock model calls only, and only under
  their default vocabulary; `utils.transient_errors` uses only its bare-status half
  (see the [utils README](../utils/README.md)). The Z3 rule translator has its own
  retry list and does not use it.
- A 429 reply that names no error type (botocore's code `"429"`, typically a front
  end throttling the request) is retried by the same rule, and is logged and counted
  as throttling (`BedrockThrottling`). Only the bare code counts: a 429 carrying a
  named code is judged by the name, so `ThrottlingException` is retried and
  `ModelNotReadyException`, which neither ladder lists, is not (#2112).
- Detailed logging with appropriate content sanitization
- Metrics collection for request counts, latencies, and token usage
- A retry frees the attempt it replaces before it starts. Every ladder here
  (`_invoke_with_retry`, `_generate_embedding_with_retry`,
  `_invoke_lambda_hook_with_retry`) retries by calling itself, and an `except`
  handler only records the decision: the call is made after the `try` statement,
  once the handler has exited. A call made from inside the handler runs while the
  failure is still being handled, so the exception stays reachable for the rest of
  the ladder, and through its traceback, its chained exceptions and botocore's
  `error=` and `request=` kwargs so does the failed attempt's serialised request
  body, with every attached image base64-encoded: one more copy per retry. Before
  recording the decision the handler also calls `_drop_failed_attempt(e)` (defined in
  the leaf module `idp_common/failed_attempt.py`, which the agentic retry decorator in
  `utils/bedrock_utils.py` also uses), which
  detaches the tracebacks along that chain. botocore's `Endpoint._send_request`
  holds the exception it raises in a local, which makes a reference cycle; without
  the detach the attempt is unreachable but stays in memory until the cyclic
  garbage collector next reaches it. The LambdaHook ladder serialises its payload
  inline, so its frame holds no copy of the serialised request.
  No ladder retries from anywhere inside a `try` statement, the body included. The
  LambdaHook function-error retry (a hook that answers with `FunctionError:
  Unhandled`) is decided in the `try` body, where no exception is being handled, but
  it is made after the statement like every other retry: made from the body, the
  outer frame's own handlers caught whatever the nested ladder finally raised and
  retried it again on their own count, so with `max_retries=4` one function error
  followed by read timeouts made 9 invocations instead of 5, and the worst mix of
  function errors and throttles found made 22 (40 against 8 at the default of 7). A request now makes at
  most `max_retries + 1` invocations whatever mix of failures it meets;
  `tests/unit/bedrock/test_retry_ladder_bounds.py` checks every ordering of the three
  retryable failure kinds (#1706).
- `LambdaHookRequestsFailed` is emitted once per failed request, at the
  `except Exception` handler every terminal function error passes through, and never
  at the `raise` that feeds it. The same test file drives every `raise` in the hook
  ladder, which it finds in the source and confirms by tracing the lines executed,
  and asserts one emission for each failure and none for a request that recovers.
  `tests/unit/bedrock/test_retry_releases_failed_attempts.py` drives every handler
  that can retry with a stub that fails the way botocore does, and measures the
  memory still held at each attempt with the cyclic collector off. It also fails
  when an `except` handler of a ladder calls the ladder by name or contains any
  `return`, which is how a retry spelled through `getattr`, an alias or
  `functools.partial` shows up. `_drop_failed_attempt` stops at the exception the
  caller was already handling when it called in, so a caller's own traceback is
  left intact. Not covered: a retry started inside a handler through an alias whose
  result leaves the handler by assignment, on a branch no route drives, and a retry
  loop placed inside an `except` block (#1678).

## Configuration Options

When creating a BedrockClient instance, you can customize:

- `region`: AWS region for Bedrock (default: AWS_REGION env var or us-west-2)
- `max_retries`: Maximum retry attempts for throttled requests (default: 7)
- `initial_backoff`: Starting backoff time in seconds (default: 2)
- `max_backoff`: Maximum backoff time in seconds (default: 300)
- `metrics_enabled`: Whether to publish CloudWatch metrics (default: True)

This integration provides the foundation for reliable, scalable document processing with Amazon Bedrock models throughout the accelerator.
