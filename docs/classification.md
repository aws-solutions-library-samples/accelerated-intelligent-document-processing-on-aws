---
title: "Customizing Classification"
description: "Customizing document classification"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Customizing Classification

Document classification is a key component of the GenAIIDP solution that categorizes each page and section of a document into predefined classes. This guide explains how to customize classification to best suit your document processing needs.

## What to expect

Each point below is stated in full, with its measurement, in the section it links to.

- **These settings apply to pipeline mode only.** With `use_aws_blueprints: true`
  the blueprint service (Bedrock Data Automation by default, or Amazon Textract
  Insights) classifies against its blueprints, and the strategy, granularity,
  prompt and model settings on this page do not apply. See
  [Classification in Blueprint mode and pipeline mode](#classification-in-blueprint-mode-and-pipeline-mode).
- **The defaults** are the `combined` strategy (split and classify in one call) at
  `page` granularity, sending page text and page images, on Amazon Nova 2 Lite. See
  [How the classification settings are organised](#how-the-classification-settings-are-organised).
- **Finding where sections start is the hard part.** With boundary detection on
  (`sectionSplitting: llm_determined`, the default), real-world packets are
  over-split 1.5×–2.3× regardless of prompt ([Measured effect](#measured-effect)).
  The two granularities fail in opposite directions: page granularity splits a
  document that reprints its identity header on every page, and packet
  granularity merges two back-to-back documents of the same class
  ([Page versus packet granularity: opposite failure modes](#page-versus-packet-granularity-opposite-failure-modes)).
- **A wrong boundary is silent.** A long table that reprints its title on every
  page and carries only a bare page number is split into several sections, and the
  document still reaches `COMPLETED`; only the section count changes. The supported
  fix is a `BOUNDARY:` sentence in the class description
  ([Known failure mode: repeating running headers](#known-failure-mode-repeating-running-headers)).
- **If you know a document's shape, assert it.** `document_shape.sectionSplitting:
  disabled` (one section) and `page` (one section per page) replace boundary
  detection with a claim about the document, and nothing downstream can recover
  from the claim being wrong ([What decides the choice](#what-decides-the-choice)).
- **On cost, the model choice outweighs every other setting.** On the v0.6.16
  benchmark grid classification was about 1% of the per-document bill with Nova 2
  Lite and about a sixth with Claude Sonnet 5
  ([What each setting costs](#what-each-setting-costs)).
- **The class confidence carries little signal on the default model.** Nova 2 Lite
  answered 0.95 for 90% of pages, including half its own errors; measure the
  separation on your own documents before routing work on the score
  ([Calibration: measure it before you act on it](#calibration-measure-it-before-you-act-on-it)).
- **A page classification cannot place is flagged, not hidden.** It is labelled
  `unclassified` (or `fallback_class`) and a processing issue on its section says
  what happened; in most cases the rest of the document is classified and
  completes. The table there lists the cases that fail the document instead
  ([Pages Classification Could Not Classify](#pages-classification-could-not-classify)).
- **A customised page prompt does not get the shipped boundary rules.** A stored or
  preset `classification.combined.page.task_prompt`, and a configuration profile you
  saved yourself, keep the prompt they were saved with across an upgrade
  ([How the model is asked to decide it](#how-the-model-is-asked-to-decide-it)).

The next section says which granularity, modality and strategy to choose. The
configuration layout, what each setting costs and the full reference follow it.

## Choosing granularity, modality and strategy

Granularity and modality are per call: the combined call has one of each, and
split-then-classify sets them separately on splitting and on section classification (which has
modality only — it is always one call per section).

### Use `granularity: packet` when

- **Boundaries depend on seeing the packet**, not on each page in isolation —
  continuing narratives, numbered sections, a cover sheet whose role is only
  clear from what follows it.
- **Classification cost is a large share of the bill.** Packet granularity pays
  the prefix and the output once instead of per page, which matters most on long
  packets with few sections.
- The packet fits the window you set, or you are happy to window it. Set
  the call's `packet.window_pages` rather than relying on a model's context size.

### Use `granularity: page` when

- **Packets contain several sections of the same class** and the
  boundary cue is a per-page detail (a restarting page number, a repeated
  header) that a per-page verdict catches reliably.
- **Processing speed matters**: pages are classified in parallel, so a long
  packet's wall-clock cost is roughly one call rather than N.
- You want a per-page confidence score. Packet granularity scores per *segment*,
  which is a coarser signal for HITL routing.

### Modality

- **Both on** (the default) is the right starting point: layout and text each
  carry boundary and class evidence the other does not.
- **`images: false`** is the lever for image-dominated cost, and the one to
  reach for first — it is usually a far larger saving than anything else here.
  Measure the accuracy cost on your own documents; on clean text documents it is
  often nil.
- **`text: false`** suits scans whose OCR is poor enough to mislead, and
  requires a real OCR backend only if you still want the page-content regex
  shortcut (which reads the text even when it is not sent).

### Page versus packet granularity: opposite failure modes

The hardest boundary case is a **reprinted identity block**: a multi-page
document whose header, account number and address appear again on every page.
Read one page at a time, every page looks like a first page. Read the packet at
once, two adjacent sections of the same class look like one. Those are the same
ambiguity seen from the two available vantage points, and the two granularities
fail on opposite sides of it.

Measured on a matched pair of generated bank-statement fixtures, Nova 2 Lite,
expected section counts from exact ground truth:

| Fixture | Shape | `granularity: page` | `granularity: packet` |
|---|---|---|---|
| one 3-page statement, identity header reprinted on every page | expect **1** section | **3** — wrong | **1** — right |
| two 3-page statements, header on each first page | expect **2** sections | **2** — right | **1** — wrong |

Page granularity split a single statement into one section per page; packet
granularity merged two adjacent statements into one. Both results held under
`strategy: combined` and `strategy: split_then_classify`, so this is a property of the
granularity rather than of the strategy. **Choose by which error your corpus can
afford.** A corpus of long single-section documents is safer at packet granularity; a
corpus of back-to-back same-type forms is safer at page granularity.

Two levers were measured on the over-split case and neither solves it:

- **`boundary_hints: class_names`** left it at 3 sections. Putting the class
  names into the boundary prompt does not help when the ambiguity is about where
  one section ends, not about what kind it is.
- **`contextPagesCount: 1`** improved it from 3 sections to 2 — a real
  improvement, not a fix — and on the *other* fixture the same setting moved a
  correct 3-section answer to 2. That is the over-merge trade this page warns
  about, measured in both directions on one pair of fixtures: showing a page its
  neighbours makes continuation pages easier to recognise and makes two
  back-to-back sections of the same class easier to confuse.

If neither error is acceptable, assert the shape instead of detecting it:
`document_shape.sectionSplitting: disabled` gives a document known to hold a single section
exactly one section, and `page` gives a document of one-page sections exactly one
section each. Both are assertions, so they are only right when you know the
shape — see [Section Splitting](#section-splitting).

### Strategy

- **Combined (`combined`)** for single-page documents and short packets, where
  split-then-classify adds a call to save a prefix that was only paid once.
- **Split-then-classify (`split_then_classify`)** for long documents with few sections, when you
  want a different model for classifying than for splitting, or when you
  need to know whether your section errors are boundary errors or label errors.

#### Why the prefix saving is smaller than it looks

The argument for split-then-classify above is that a combined boundary decision carries
the class vocabulary it does not need. That is true, and it is **not** worth the
list price of those tokens, because the prefix is cached. The default
classification model, `us.amazon.nova-2-lite-v1:0`, is in
`CACHEPOINT_SUPPORTED_MODELS` in
`lib/idp_common_pkg/idp_common/bedrock/client.py`, the shipped combined prompts
put the class list, the descriptions and the few-shot examples **before**
`<<CACHEPOINT>>`, and `config_library/pricing.yaml` prices that model's
`cacheReadInputTokens` at a quarter of its `inputTokens` with
`cacheWriteInputTokens` at zero. So from the second page of a run onward the
prefix the combined strategy "wastes" is billed at 25% of list and was free to write.
Split-then-classify can therefore recover at most three quarters of the prefix on a cache-hit
page — and it spends a whole extra request per section to do it.

Which way that nets out depends on how many pages each section has, so measure
it rather than reasoning about it. ⚠️ **The figures below are one regime, and it
is the regime least favourable to split-then-classify** — a 3-page document holding three
1-page sections, a 2-class vocabulary with short descriptions, Nova 2 Lite,
classification Bedrock tokens only. One page per section means the per-section
second call is a whole extra request against a prefix that was small to begin
with. Do not read it as a general result:

| Cell | Bedrock requests | Fresh input tokens |
|---|---|---|
| combined, `granularity: page` | 3 | 1,527 |
| split-then-classify, `granularity: page` | 6 | 2,988 |
| combined, `granularity: packet` | 1 | 1,650 |
| split-then-classify, `granularity: packet` | 4 | 3,258 |

At each granularity split-then-classify cost about twice the fresh input tokens and twice
the requests. Section counts were correct in all four cells, so this is a cost
difference and not an accuracy trade. (Cache-read volumes are omitted
deliberately: they depend on what else had recently run against the same prefix,
so single runs are not comparable on that column.)

The durable reasons to pick split-then-classify are not the prefix:

- **One classification call per *section* instead of per page.** This is the one
  that scales, and it is the opposite of the regime measured above: on a 40-page
  statement, the combined strategy makes 40 classification calls to produce one answer
  and split-then-classify makes one splitting pass plus one classification call. That
  is call arithmetic, not a measurement: long sections have not been benchmarked. On
  the 5–20-page packets of the v0.6.16 classification benchmark, split-then-classify at
  packet granularity cost 74% of the default's classification spend per page, placed
  more section boundaries correctly (0.675 against the default's 0.501) and labelled
  slightly fewer of them correctly (0.926 against 0.936). At page granularity it cost
  the same as the default and scored higher on every accuracy column (boundaries 0.711,
  labels 0.979, page classes 0.869 against the default's 0.839), but reported a
  confidence that barely separates right pages from wrong ones (a calibration separation
  of 0.015 against the default's 0.039). Twenty packets were run once each, so read
  these as a direction rather than a ranking
  ([config-guidance §5.6](./benchmarking/config-guidance.md#56-classification-granularity-modality-and-strategy)).
- **A different model per call.** Splitting and classification are
  different problems and the cheapest model that is good at one is often not the
  other. The combined strategy has a single model field for both.
- **The `boundary_accuracy` / `label_accuracy` decomposition**, which tells you
  which half to fix. See [Telling a wrong boundary from a wrong
  label](#telling-a-wrong-boundary-from-a-wrong-label).

Measure on your own corpus. The two calls are metered separately
(`Splitting/` and `SectionClassification/`, against the combined strategy's
`Classification/`), so the cost table answers the question directly.

### Comparison Table

| | `page` | `packet` |
|---|---|---|
| Calls per document | N (one per page) | 1, or ⌈(N − `overlap_pages`) / (`window_pages` − `overlap_pages`)⌉ |
| Context when deciding a boundary | One page, plus `contextPagesCount` neighbours | The whole packet (or window) |
| Prefix cost | Paid per page | Paid once per call |
| Image tokens | Same | Same |
| Confidence unit | Per page | Per segment |
| Parallelism | Pages run concurrently | Windows run in sequence |
| Large packets | No practical limit | Windowed; `window_pages: 0` is limited by context |
| Packets of same-class sections | Separated two back-to-back statements correctly, but split a single statement with a reprinted header into one section per page ([measured above](#page-versus-packet-granularity-opposite-failure-modes)) | Kept the single statement whole, but merged the two back-to-back statements into one |
| Section boundaries on real packets | 0.501 of true sections reproduced (the default: text and images, `combined`) | 0.557–0.736 under the `combined` strategy, at 27–54% of the default's classification cost per page; 20 packets, one run each, so a direction rather than a ranking ([config-guidance §5.6](./benchmarking/config-guidance.md#56-classification-granularity-modality-and-strategy)) |

## How the classification settings are organised

Classification does two jobs: it **splits** the document into sections, and it
**classifies** each one. **Strategy** decides whether those are one model call or
two, and every other setting sits inside the call that uses it, so a block the
selected strategy does not run is not shown in the configuration editor and has
no effect.

```yaml
classification:
  strategy: combined   # "Split and classify together (one call)" | split_then_classify ("Split first, then classify each section")
  fallback_class: unclassified   # assigned when no class can be decided

  combined:                      # strategy: combined
    granularity: page            # page | packet — how many calls are made
    page:   {contextPagesCount, system_prompt, task_prompt}
    packet: {window_pages, overlap_pages, system_prompt, task_prompt}
    llm:                         # the model settings of this call
      model: us.amazon.nova-2-lite-v1:0
      model_lambda_hook_arn      # only with model: LambdaHook
      temperature / top_p / top_k / max_tokens / reasoning_effort
      modality: {text, images}   # what this call is sent
      image: {target_width, target_height}
      validation: {enforceValidClasses, maxValidationRetries}
      confidence: {mode, top_k_candidates, ...}

  split_then_classify:           # strategy: split_then_classify
    splitting:                   # where each section starts — no class list
      method: llm
      llm:
        granularity, page, packet, boundary_hints
        model settings           # no validation or confidence: it returns no class
    section_classification:      # one class per section, one call per section
      method: llm                # llm | decision_model | embeddings
      pages: first_k             # first | first_k | all
      k: 2
      llm:
        system_prompt, task_prompt
        model settings + validation + confidence
      decision_model:            # only with method: decision_model
        endpoint, input, max_pages, max_input_tokens, instructions, timeout_ms, max_concurrency
      embeddings:                # only with method: embeddings
        model, references, min_similarity, temperature, max_image_dimension
      low_confidence: {min_confidence, on_low_confidence}

  document_shape:                # Advanced — what you already know about a document
    sectionSplitting: llm_determined   # detect boundaries | disabled | page
    maxPagesForClassification: ALL     # only with sectionSplitting: disabled
    pageOrder: scan                    # scan | printed_page_numbers
```

The model settings are the same block in every call: a model, its parameters,
**modality** (send page text, send page images) and the image size. The two
calls that assign a class — the combined call, and split-then-classify's section classification —
add **validation** and **class confidence**. Splitting has neither, because it
returns page ranges and never a class.

Two of those settings are substituted rather than used as written when they
cannot be. An empty `model` is not "no model" — every call needs a model id to
send — so it falls back to the default classification model, which is the same
Amazon Nova 2 Lite the defaults put on all three calls (`us.amazon.nova-2-lite-v1:0`,
or `eu.amazon.nova-2-lite-v1:0` in an EU Region), with a line in the log. And a `reasoning_effort` outside the levels listed in the editor is
replaced with `medium`, also with a line in the log, because the value is
forwarded to the provider as written and a misspelled one either fails the
request or is silently ignored by a model family that has no effort control.

| Setting | Values | What it decides |
|---|---|---|
| `strategy` | `combined` (default; *Split and classify together (one call)* in the editor) \| `split_then_classify` (*Split first, then classify each section*) | **Whether splitting and classifying are one call or two.** `split_then_classify` finds the boundaries with no class vocabulary in the prompt, then classifies each section with one call. |
| `granularity` (per page-reading call) | `page` (default) \| `packet` | **How many calls are made.** `page`: one call per page, each returning that page's verdict, with the boundaries pieced together from those verdicts. `packet`: one call per document (or per window), with the model seeing the whole packet and returning the segments directly. The combined call and the splitting call each have their own. |
| `modality.text` / `modality.images` (per call) | `true` \| `false` \| empty | **What each call sees.** Empty, shown in the editor as *Infer from the task prompt*, means "infer from this call's task prompt placeholders". |
| `document_shape.sectionSplitting` | `llm_determined` (default) \| `disabled` \| `page` | **Whether boundaries are detected at all.** `disabled` treats the document as one section and `page` treats every page as one, so neither needs a boundary from the model. See [Section Splitting](#section-splitting). |
| `document_shape.maxPagesForClassification` | `ALL` (default) \| a positive number of pages | **How much of a single-section document is classified.** Only with `sectionSplitting: disabled`: the first N pages are classified and the whole document takes their majority class. With page images off, a page with no OCR text does not count toward N. See [Page limit configuration](#page-limit-configuration) below, which carries the spelling hazards. |

The settings combine freely. Split-then-classify with splitting at `packet` granularity
and page images on is one splitting call over the whole packet with its images,
followed by one section classification call per section found.

A stored configuration written for an earlier release, with every setting
directly under `classification:`, is converted to this layout automatically when
it is read; nothing needs editing.
[Migrating from v0.6.12 to v0.6.13](migration-v0612-to-v0613.md) lists what each
old setting becomes and the cases where the conversion is not a pure move.

### Configuration keys and their labels in the editor

The configuration editor's form view names settings by what they do. The JSON and
YAML views, uploaded files, and the cost table use the configuration keys and
stored values.

| Configuration key | Label in the form view |
|---|---|
| `strategy: combined` | *Split and classify together (one call)* |
| `strategy: split_then_classify` | *Split first, then classify each section* |
| `fallback_class` | *Fallback class* |
| `combined` | *Split and classify together* |
| `split_then_classify` | *Split first, then classify each section* |
| `split_then_classify.splitting` | *Splitting*; its `method` is *Splitting method*, with `llm` shown as *LLM* |
| `split_then_classify.section_classification` | *Section classification*; its `method` is *Section classification method*, with `llm` shown as *LLM* |
| `…granularity` | *Granularity*: `page` is *Page - one call per page, in parallel (default)*, `packet` is *Packet - one call for the whole document* |
| `…page`, `…packet` | *Page settings*, *Packet settings* |
| `…packet.schema_enforcement` | *Schema enforcement*: `none` is *None - prompt only (default)*, `tool` is *Forced tool*, `native` is *Structured outputs (Claude only)* |
| `…llm` | *Inference settings* |
| `…llm.model` | *Model ID* |
| `…modality.text`, `…modality.images` | *Send page text*, *Send page images*: empty is *Infer from the task prompt (default)*, `true` is *Yes*, `false` is *No* |
| `…image.target_width`, `…image.target_height` | *Target width (px)*, *Target height (px)* |
| `…confidence.mode` | *Class confidence mode*: `topk` is *Top-K - ranked candidate classes (default)*, `verbalized` is *Verbalized - one 0-1 score*, `off` is *Off - no score* |
| `split_then_classify.splitting.llm.boundary_hints` | *Boundary hints*: `none` is *None - no class vocabulary (default)*, `class_names` is *Class names - names only, as a hint* |
| `split_then_classify.section_classification.pages` | *Pages per section*: `first` is *First page*, `first_k` is *First k pages (default)*, `all` is *All pages* |
| `document_shape` | *Advanced - known document shape* |
| `document_shape.sectionSplitting` | *Section splitting*: `llm_determined` is *Detect boundaries (default)*, `disabled` is *One section*, `page` is *One per page* |
| `document_shape.maxPagesForClassification` | *Pages to classify*: `ALL` is *All pages (default)* |
| `document_shape.pageOrder` | *Page order*: `scan` is *Scan order (default)*, `printed_page_numbers` is *Printed page numbers* |

In the cost table, *Splitting* is metered as `Splitting/…` and *Section
classification* as `SectionClassification/…`. The combined strategy stays under
`Classification/…`.

### What each setting costs

- **`granularity: packet` saves the repeated prefix and the per-page output.**
  A page-level call re-sends the instructions, the class list, every class
  description and every few-shot example on every page, and asks for roughly
  150–350 output tokens of reasoning each time. A packet call pays all of that
  once.
- **It does *not* reduce image tokens.** A page's image costs the same whether
  it arrives in its own call or alongside nineteen others. So
  **`packet` + `modality.images: false` is the large cost lever**, and `packet`
  with images on is mainly an *accuracy* change — it is the only way the model
  ever sees the whole packet when deciding where sections start.
- **Images are usually the largest single input cost per page**, roughly
  1.1K–4.8K tokens depending on the model and the image size, against a few
  hundred output tokens. Each call's `image.target_width` / `target_height` and
  `modality.images: false` are the two levers on that.
- **`contextPagesCount` is the most expensive setting per unit of change.**
  Each call carries up to 2k+1 pages: ×3 at k=1 and ×5 at k=2, in both text and
  image tokens.
- **`strategy: split_then_classify` drops the class vocabulary from every splitting call
  and classifies once per section instead of once per page.** By call count it
  should favour long documents with few sections, though long sections have not been
  benchmarked; on single-page documents it adds a second call to save a prefix that was
  only paid once. On 5–20-page packets it measured as a boundary gain and a label loss
  ([The split-then-classify strategy](#the-split-then-classify-strategy)). Each call can use
  its own model, so splitting can run on a cheap model and classification on a
  stronger one.
- **A declared document shape skips the boundary work.** Under
  `sectionSplitting: disabled` or `page`, split-then-classify makes no splitting calls:
  the segments are known, so it goes straight to section classification.
- **The model choice outweighs all of it.** On the v0.6.16 benchmark grid (133
  runs per model) Nova 2 Lite, Claude Haiku 5.5 and Claude Sonnet 5 placed the
  section boundary correctly on 131, 133 and 133 runs, with the same downstream
  extraction recall and accuracy, at a classification cost of $0.0069, at least $0.0083 and
  $0.1268 per document respectively. Haiku 5.5's figure is a lower bound, because
  its banded pricing is held as one flat rate — see
  [config-guidance §5.3](./benchmarking/config-guidance.md#53-classification-model).
  Classification was about 1% of the whole per-document bill with Nova 2 Lite and
  about a sixth with Sonnet 5.

### Combinations refused when you save

- `modality.text: false` **and** `modality.images: false` on any call — nothing
  left to classify.
- `ocr.backend: none` with `modality.images: false` on a call the selected
  strategy makes — no OCR text is produced and no images are sent, so
  classification would be working from the literal string
  `[No text content for page N]`. A packet call in that state would go out
  anyway and return a confident class derived from nothing; it fails instead,
  with a message naming both remedies.
- `packet.overlap_pages` greater than or equal to `packet.window_pages` — each
  window would cover no new pages, so a long packet would cost one call per page
  while claiming to be the cost-saving granularity.
- A model ID that is not a known Bedrock model, or a `max_tokens` above the
  model's output limit, on a call the selected strategy makes. Each is named by
  its path, for example `classification.split_then_classify.section_classification.llm.model`.

A model that does not accept images is not refused at save time, because no
list of which models accept images is kept. Bedrock refuses the request instead,
and the error then names the call's `modality.images` setting, how many images
were sent and the model. An error about a request being too long, or about its
images being too large or too many, carries no such sentence: that model accepts
images, and the remedy is a smaller window or smaller page images.

## Classification in Blueprint mode and pipeline mode

`use_aws_blueprints` chooses which of the two runs. They classify in entirely different
places, which is why the settings on the rest of this page apply to pipeline mode
only:

### Blueprint mode (`use_aws_blueprints: true`)

- Classification is performed by the profile's blueprint service, against the blueprints of the project linked to the configuration profile. `blueprint_service` chooses the service: Bedrock Data Automation (BDA, the default) or [Amazon Textract Insights](./textract-insights.md). The rest of this section describes BDA
- Each blueprint corresponds to a document class. The classes can be defined in the solution's configuration and pushed to BDA with **Sync blueprints…** on the Configuration page, or defined in BDA and pulled in with **Sync from BDA…** (see [BdaIDP Sync Feature](./pattern-1.md#bdaidp-sync-feature))
- The pipeline-mode classification settings described on the rest of this page (strategy, granularity, prompts, models) do not apply

### Pipeline mode (`use_aws_blueprints: false`)

In Pipeline mode, combined classification works at one of two granularities:

#### Page granularity with sequence segmentation (default)

- Classifies each page independently using both text and image data
- **Uses sequence segmentation with BIO-like tagging for section boundary detection**
- **Each page receives both a class and a boundary indicator ("start" or "continue")**
- **Automatically splits packets into sections where several sections may be combined**
- Works exceptionally well for complex packets containing multiple sections of the same or different types
- Supports optional few-shot examples to improve classification accuracy
- Selected with `classification.combined.granularity: page`, the default
- See the [few-shot-examples.md](./few-shot-examples.md) documentation for details on configuring examples

##### Sequence Segmentation Approach

Page granularity implements a sophisticated sequence segmentation approach similar to BIO (Begin-Inside-Outside) tagging commonly used in NLP. This enables accurate splitting of packets into sections, where a single document may contain several distinct sections.

**How It Works:**

Each page receives two pieces of information during classification:
1. **Class**: The classification label (e.g., "invoice", "letter", "financial_statement")
2. **Section Boundary** (`document_boundary`): A boundary indicator that signals section transitions:
   - `"start"`: Indicates the beginning of a new section (similar to "Begin" in BIO)
   - `"continue"`: Indicates continuation of the current section (similar to "Inside" in BIO)

**Benefits of Sequence Segmentation:**

- **Packet Support**: Accurately splits packets into their sections
- **Type-Aware Boundaries**: Detects when a new section of the same class begins
- **Automatic Section Creation**: Pages are grouped into sections based on both type and boundaries
- **Improved Accuracy**: Context-aware classification that considers document flow
- **No Manual Splitting Required**: Eliminates the need to manually split packets before processing

**Example Segmentation:**

Consider a packet with 6 pages containing two invoices and one letter:

```
Page 1: type="invoice", boundary="start"      → Section 1 (Invoice #1)
Page 2: type="invoice", boundary="continue"   → Section 1 (Invoice #1)
Page 3: type="letter", boundary="start"       → Section 2 (Letter)
Page 4: type="letter", boundary="continue"    → Section 2 (Letter)
Page 5: type="invoice", boundary="start"      → Section 3 (Invoice #2)
Page 6: type="invoice", boundary="continue"   → Section 3 (Invoice #2)
```

The system automatically creates three sections, properly separating the two invoices despite them having the same class.

##### Page Context for Classification

Page granularity supports including surrounding pages as context to improve classification accuracy. This is particularly useful when a single page doesn't contain enough information to determine its class or boundary status.

**Configuration:**

```yaml
classification:
  combined:
    granularity: page
    page:
      contextPagesCount: 1  # Include 1 page before and 1 page after as context
      # contextPagesCount: 0  # Default: no additional context
      # contextPagesCount: 2  # Include 2 pages before and 2 pages after
```

Splitting at page granularity, under split-then-classify, has the same setting at
`classification.split_then_classify.splitting.llm.page.contextPagesCount`.

**How It Works:**

When `contextPagesCount` is set to a value greater than 0, the classification prompt includes surrounding pages as additional context:

- **`contextPagesCount: 1`**: Includes 1 page before and 1 page after the target page
- **`contextPagesCount: 2`**: Includes 2 pages before and 2 pages after the target page
- **Edge handling**: At the start and end of the document, only available pages are included (e.g., first page has no "before" pages)

**Enhanced Prompt Structure:**

The system replaces the standard `{DOCUMENT_TEXT}` and `{DOCUMENT_IMAGE}` placeholders with context-aware versions that clearly separate context pages from the page being classified:

**Text Context Structure:**
```xml
For context, here is the OCR text for the page(s) immediately prior to the page you should classify:
<context-pages-before>
[OCR text from all context pages before - combined if multiple pages]
</context-pages-before>

Here is the OCR text for the page to classify:
<current-page>
[OCR text for the page being classified]
</current-page>

For context, here is the OCR text for the page(s) immediately after the page you should classify:
<context-pages-after>
[OCR text from all context pages after - combined if multiple pages]
</context-pages-after>
```

**Image Context Structure:**
```
For context, here are the image(s) for the page(s) immediately prior to the page you should classify:
[Image 1 - context page before]
[Image 2 - context page before (if contextPagesCount >= 2)]

Here is the image for the page to classify:
[Image - current page being classified]

For context, here are the image(s) for the page(s) immediately after the page you should classify:
[Image 1 - context page after]
[Image 2 - context page after (if contextPagesCount >= 2)]
```

**Note:** Context pages are combined within their respective sections (before or after). The structure uses descriptive text labels and XML tags (`<context-pages-before>`, `<current-page>`, `<context-pages-after>`) to clearly indicate which content is for context versus which content should be classified.

**Benefits:**

- **Improved Boundary Detection**: Context helps the LLM identify section transitions
- **Better Classification Accuracy**: Surrounding pages provide additional clues
- **Handles Ambiguous Pages**: Pages that look similar can be distinguished by context
- **Flexible Configuration**: Adjust context size based on document complexity

**Use Cases:**

- Documents where headers/footers span multiple pages
- Multi-page forms where individual pages look similar
- Document packages with varying page layouts
- Cases where LLM boundary detection has been unreliable

**Considerations:**

- Increases token usage proportionally to the number of context pages
- May increase latency due to larger prompts
- Works best when surrounding pages provide meaningful classification hints

**Configuration for Boundary Detection:**

The boundary detection is automatically included in the classification results. No special configuration is needed - the system will populate the `document_boundary` field in the metadata for each page:

```json
{
  "page_id": "1",
  "classification": {
    "doc_type": "invoice",
    "confidence": 0.95,
    "metadata": {
      "document_boundary": "start",  // New section begins
      "classification_reason": "Invoice number and remittance block present"
    }
  }
}
```

`confidence` and `classification_reason` appear only when the model returned
them — see [Classification Confidence](#classification-confidence) below.

The value is also **persisted** on the page record and exposed on the API, so an
unexpected split or merge can be inspected after the fact instead of re-derived
from Lambda logs.

###### How the model is asked to decide it

Each page is classified in an **independent** LLM call that sees only that page
(plus any neighbours from `contextPagesCount`) and is never told its position in
the packet. So "does this continue the previous document?" is a question the model
often cannot answer from what it was given — and the prompt used to ask exactly
that. Failing runs said so in their own reasoning: *"Since no prior page 1 has been
established in this sequence, this is treated as the start of the document."* The
result was intermittent over-splitting of multi-page documents
([#653](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/653)).

The combined page prompt, `classification.combined.page.task_prompt`, carries a `<boundary-detection-rules>` block that
asks a question a single page **can** answer — is this page a *first* page? — from
its own evidence, in priority order: pagination (`Page 2 of 2` ⇒ `continue`), then
the presence of an opening identity block, then **table continuation** — a page of
table rows whose column headings repeat at the top is a continuation page, because
repeated column headings are not a document title — then other continuation
evidence. The table-continuation rule was added for
[#726](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/726):
on a single-class config the classifier called the second or third page of a
three-page bank statement `start` in about half of the runs, because the reprinted
`Date | Description | Amount` heading row looked like a heading. Measured with the
real OCR and classification services (Nova 2 Lite, `temperature 0`) on the
benchmark fixtures: the unpaginated 3-page statement went from **8/15** to
**15/15** correct section counts, with the two-documents (5/5) and paginated (5/5)
fixtures unchanged. Confirmed end to end on a deployed stack with a same-stack A/B
(`boundaryab` suite, the frozen v0.6.7 prompt as the control, 5 repeats): the
unpaginated statement scored **1/5** under the v0.6.7 prompt and **5/5** under the
new rules, the two-documents and paginated fixtures 5/5 under both, and the
running-header fixture 0/5 under both. Note that an upgrade delivers the new rules to `Config#default`
(and to a `CustomConfigPath` config, which is re-resolved from S3) but **not** to a
configuration profile you saved yourself — a saved profile is an independent snapshot
that keeps whatever page task prompt it was saved with. Re-apply the block or
reset the prompt to the default in such a profile. Two clauses in the block are a matched
pair and must not be removed independently:

| Clause | Prevents |
|---|---|
| *no preceding page shown* — absence of page 1 in the input says nothing about the document | **over-splitting** (every page reported as `start`) |
| *consecutive documents of the same type* — a genuine first page is `start` even when the previous page has the same class | **over-merging** (back-to-back copies of one form collapsing into one section) |

The block sits **before `<<CACHEPOINT>>`**, so it is part of the cacheable prefix
and is not re-billed per page.

> `contextPagesCount: 1` is not a substitute. It fixes the simple two-page case but
> biases the model toward `continue`, which then merges genuinely separate
> back-to-back sections — trading over-splitting for over-merging. Measured on a
> 4-page packet holding two copies of one form, `contextPagesCount: 1` **on its own
> scores 0/5** — it merges all four pages. It remains the right answer for one case
> the rules cannot cover: **pages scanned out of order**, where a page has no way to
> know it is physically second.

###### Measured effect

On **DocSplit-Poly-Seq** — 500 packets, 7,330 pages, 2,027 sections, 5,000
packet-runs — split accuracy on multi-section packets, rules vs. the prior prompt:

| Model | Δ split accuracy | |
|---|---|---|
| Qwen3-VL | +0.117 | p<0.05 |
| Claude Opus 5 | +0.040 | p<0.05 |
| Amazon Nova 2 Lite (default) | +0.030 | p<0.05 |
| Claude Sonnet 5 | +0.013 | p<0.05 |
| gpt-5.6-sol | +0.004 | not significant |

Paired bootstrap + Wilcoxon; **no model regresses**. Under-split rate is 0.000 in
all ten cells, so the over-merge guard holds. Page-level *class* accuracy moves at
most 0.015 — the rules affect boundaries only, not classification. On #653's
reported two-page form, Sonnet 5 goes from 6/24 to 10/10.

Two limits worth knowing before you rely on this:

- **It leans on pagination markers.** Corpora whose scans mostly lack them (for
  example RVL-CDIP) see much less benefit — the header-block and continuation
  heuristics are softer signals than `Page 2 of 3`.
- **`llm_determined` over-splits 1.5×–2.3× on real-world packets regardless of
  prompt.** That is a separate and larger problem than the one these rules fix; the
  rules narrow the gap, they do not close it. If exact section counts matter to you,
  measure on your own documents.

###### Known failure mode: repeating running headers

The rules are wrong on one common document shape, and the fix is a per-class
setting rather than a change to the rules
([#750](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/750)).

A long table — a fund/distribution schedule, a brokerage or transaction
statement — typically reprints its **title, logo and column headers on every
page** and paginates with a **bare page number** (`7`), not `Page 7 of 17`. That
combination defeats the priority order above:

- rules 1–2 never fire, because a lone `7` matches none of the pagination
  patterns the model is given;
- rule 3 (opening header block ⇒ `start`) is evaluated **before** rules 4–5
  (table / other continuation evidence ⇒ `continue`), and the repeated running
  header satisfies it — especially when the reprinted column headers themselves
  carry a date (`NAV as of 10/31/2024`), which rule 3 lists as page-1 evidence.
  Rule 4 (added for #726) only clears a page whose repeated content is the table's
  **column headings**; a reprinted **title and account block** still reads as an
  opening block, so a synthetic 3-page statement with that running header and no
  pagination scores 0/5 before and after the #726 change, on Nova 2 Lite and on
  Claude Haiku 4.5 alike;
- `contextPagesCount: 0` (the default) means the continuation rules have no preceding
  page to compare against — rule 4 judges the page's own table rows and rule 5's
  *"running balance or subtotal carried forward"* is a within-page clue.

The model says so in its own reasoning: *"The page number '15' at the top right
indicates this is part of a multi-page document, **but the presence of the full
title** and structured data table **confirms this is the start** of the
document's content."*

It is **silent**: each fragment is still 100% complete and the document still
reaches `COMPLETED`. Only the section count changes — so a downstream consumer
that reads one section sees a truncated list and blames extraction.

**The supported fix is the `PRECEDENCE` clause: put the boundary rule in the
class description.** A document type's own boundary instructions override the
generic rules, which is exactly what this shape needs:

```yaml
classes:
  - x-aws-idp-document-type: AnnualDistributions
    description: >-
      Annual taxable distributions schedule.
      BOUNDARY: this is ONE continuous multi-page document - a single table that
      runs to the disclosures page. Every page reprints the title, logo and table
      column headers and carries only a bare page number, so only the page
      numbered 1 is "start"; every other page is "continue".
```

Name `"start"` and `"continue"` explicitly — those are the values
`document_boundary` takes, and a paraphrase leaves the mapping to the model.

**Why this is not fixed in the shared prompt.** Every generic lever was measured
against the three boundary fixtures in `benchmarks/matrices/doc_matrix.yaml`
(Nova 2 Lite, `temperature: 0`, 10 runs per cell, scored against exact ground
truth). Each one buys the running-header case at the cost of a case #653 already
balances:

| prompt / setting | 16-page running-header table (want 1) | `small_narrow` — 3-page statement, no pagination (want 1) | `paginated_3pg` (want 1) | `twodocs_2x20` — two forms back to back (want 2) |
|---|---|---|---|---|
| v0.6.7 rules (#653, before the #726 table-continuation rule) | **0/10** | 7/10 | 10/10 | 10/10 |
| + *"a running header is not an opening block"* | — | 4/10 ↓ | 10/10 | 10/10 |
| + *"a bare page number > 1 is decisive"* | 10/10 | 2/10 ↓ | 10/10 | 10/10 |
| + both | 10/10 | 0/10 ↓ | 10/10 | 10/10 |
| `contextPagesCount: 1`, rules unchanged | 10/10 | 10/10 | 10/10 | **5/10 ↓** |
| **class-description `BOUNDARY:` sentence** | **10/10** | unaffected | unaffected | unaffected |

Re-measured for #726 (5 runs per cell, real services): `contextPagesCount: 1` fixes
the running-header statement (4/5) and the unpaginated one (5/5) but scores **0/5** on
`twodocs_2x20` with the shipped rules and with the #726 rules alike — the
over-merge trade is not a prompt-wording artefact.

`contextPagesCount: 1` is the right lever if your corpus contains no back-to-back
copies of the same form — it fixes both over-split directions with the shipped
prompt, at the cost of the over-merge direction and roughly 3× the image tokens
per classification call.

**`granularity: packet` is the other lever, and on this shape it works.** A
3-page statement with the identity header reprinted on every page returned 3
sections at page granularity and **1** — correct — at packet granularity, under
`combined` and `split_then_classify` alike. That is the expected direction: the rules
above fail because a page judged alone has nothing to compare its header
against, and a packet call sees every page at once. The cost is the mirror-image
error, measured on the same pair of fixtures: at packet granularity two 3-page
statements filed back to back merged into one section where page granularity got
them right. `boundary_hints: class_names` was also measured on the over-split
case and left it at 3 sections. See [Page versus packet granularity: opposite failure
modes](#page-versus-packet-granularity-opposite-failure-modes) for
the pair. So on a corpus of long single-section documents, packet granularity is a
genuine fix for this shape; on a mixed corpus the class-description `BOUNDARY:`
sentence remains the only lever measured not to cost anything elsewhere.

Two notes on reading that table next to the *Measured effect* numbers above:

- It is **Nova 2 Lite**, the shipped default and the model on which the rules have
  the most headroom to move. `small_narrow` at 7/10 for the shipped rules is
  consistent with the independent 0/5 → 3/5 on the same unpaginated shape. The
  Sonnet-5 factorial in
  `benchmarks/results/v0.6.7/boundary-factorial/FINDINGS.md` scores 1.00 on all
  three fixtures for **both** prompts — Sonnet 5's true effect is +0.013, which
  three synthetic documents at n=5 cannot resolve, so that null says nothing about
  this failure mode either way.
- The running-header column is **not** one of the synthetic fixtures. A synthetic
  reproduction was attempted (running header + as-of date + bare page number, at 3
  and 12 pages) and scored 10/10 correct, i.e. it does **not** reproduce; the
  trigger needs more of the real document than the generator emits. The 0/10 is
  measured on `samples/Nuveen.pdf` itself, and CI Step 8 is the standing guard.

⚠️ **A stored or preset `classification.combined.page.task_prompt` overrides the
default, so it does not get these rules.** If you customized the prompt, re-apply the block or
reset to the default. The presets shipped in `config_library/` are kept in sync by
`scripts/tests/test_classification_prompt_copies_in_sync.py`.

##### Enforcing a Valid Class Vocabulary (Validation + Retry)

With a fixed set of classes, a language model can occasionally return a label
that is **not** in your configured list (for example predicting `receipt` when
only `invoice`, `w2`, and `check` are valid). Smaller / cheaper models are
especially prone to this. Every call that assigns a class — the combined call at page or
packet granularity, and split-then-classify's section classification — includes a
deterministic validation + retry guardrail to prevent out-of-vocabulary
classifications:

1. After the model returns a class, it is validated against the configured
   class vocabulary.
2. If the class is **not** valid, the model is **re-prompted** — the original
   request content is re-sent with an appended correction message that lists
   the allowed classes. (This matters: on a model that honors it, classification
   runs at `temperature=0`, so re-sending an identical request would return the
   identical invalid answer. The correction changes the input and steers the
   model back to the allowed set.)

   > **`temperature=0` is not universal.** `idp_common` strips
   > `temperature`/`top_p`/`top_k` before the request for every model in
   > `_CLAUDE_4_7_BASE_NAMES` in `idp_common/bedrock/client.py` (Claude Opus
   > 4.7/4.8, Opus 5, Opus 5.5, Opus 5.6, Sonnet 5, Sonnet 5.5, Sonnet 5.6 and Haiku 5.5), because the
   > models in it that were probed reject sampling parameters with an HTTP 400.
   > Not every rejection is on record for every parameter: none is recorded for
   > Opus 4.8, and for Opus 5.5 only `temperature` and `top_p` are (see the
   > [greedy-decoding study](benchmarking/studies/greedy-decoding-tool-use.md)).
   > On those models classification **samples**,
   > and identical inputs can return different answers run to run. Assuming the
   > parameter applies everywhere is what makes [#653](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/653)
   > — intermittent page-boundary misdetection — look like a model defect rather
   > than a prompt one.
3. The retry repeats up to `maxValidationRetries` times.
4. If all retries are exhausted, the page is assigned `fallback_class`
   (default `unclassified`) and a warning-severity
   `classification_invalid_class_fallback` processing issue is recorded on the
   section that holds the page, naming the class the model returned. The document
   continues processing — there is no hard failure, but the stored class is not the
   model's answer and the section says so. See [Pages classification could not
   classify](#pages-classification-could-not-classify).

```yaml
classification:
  fallback_class: unclassified        # Class used when retries are exhausted (default: unclassified)
  combined:
    llm:
      validation:
        enforceValidClasses: true     # Validate + retry on invalid class (default: true)
        maxValidationRetries: 2       # Re-prompt up to N times (default: 2)
  split_then_classify:
    section_classification:
      llm:
        validation:                   # the same block, for split-then-classify section classification
          enforceValidClasses: true
          maxValidationRetries: 2
```

| Setting | Default | Description |
|---------|---------|-------------|
| `validation.enforceValidClasses` | `true` | When `true`, validate the predicted class and re-prompt on out-of-vocabulary results. When `false`, an invalid class is logged and used as-is. |
| `validation.maxValidationRetries` | `2` | Maximum number of re-prompts. `0` disables retries (a single invalid prediction goes straight to the fallback). |
| `fallback_class` | `unclassified` | Class assigned when retries are exhausted. Use one of your defined classes, or the built-in `unclassified`. Any other string is stored as written, and a page given it has no extraction schema, so `idp-cli config-validate` warns when it names no configured class, suggesting the nearest class name for a likely typo; the warning does not block an upload; clearing it gives `unclassified`. One setting for the whole classification step; extraction reads it too. |

> **Catch-all class:** if you want an explicit "other"/"unknown" bucket, define
> it as one of your classes — the model will then be able to select it
> legitimately, and it counts as a valid prediction.
>
> **Packet granularity:** a reply that names an invalid class for any segment
> re-prompts the whole window, and a segment still invalid after the retries is
> given the fallback class.

A runnable demonstration (forcing an out-of-vocabulary prediction and showing
the retry correct it) is available in
`notebooks/misc/classification-valid-class-enforcement.ipynb`.

#### Packet granularity: one call per packet

- Analyzes the entire packet to identify section boundaries
- Identifies the distinct sections within a multi-page document
- Determines the class of each section
- Better suited for packets where context spans multiple pages
- Selected with `classification.combined.granularity: packet`

The default packet task prompt is
[`combined.packet.task_prompt.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/combined.packet.task_prompt.txt)
(`classification.combined.packet.task_prompt`; see
[Default prompts](#default-prompts) for the others), and the configuration panel
exposes it under *Packet settings* once the combined call's granularity is `packet`. It
instructs the model to:

1. Read through the entire document package to understand its contents
2. Identify page ranges that form complete, distinct documents
3. Match each document segment to one of the defined document types
4. Record the start and end pages for each identified segment

The sections are numbered in page order whatever order the model's reply lists
the documents in, so section 1 is always the document that starts first. That is
what evaluation relies on, since it pairs each section with the baseline section of
the same number.

⚠️ **Write a packet prompt under `combined.packet.task_prompt`, not
`combined.page.task_prompt`.** The two are asked for different output shapes:
the page prompt returns one class and a boundary verdict, the packet prompt a
`segments` array, and each granularity reads only its own.

Example configuration:

```yaml
classification:
  combined:
    granularity: packet
    llm:
      model: us.amazon.nova-pro-v1:0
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
        </document-boundary-rules>

        <<CACHEPOINT>>

        <document-text>
        {DOCUMENT_TEXT}
        </document-text>
```

##### Packet granularity: images, few-shot examples and windowing

**Page images.** Every page's image is attached, each labelled with its ordinal
in the call so the model can say which image it is looking at — layout is most
of what tells you where a section starts. Subject to the call's
`modality.images`.

**Few-shot examples.** `{FEW_SHOT_EXAMPLES}` is filled from each class's
`x-aws-idp-examples`, the same way the page-level path fills it.

> ⚠️ **In a split-then-classify *splitting* prompt this placeholder renders empty, at
> either granularity.** Sending no examples is part of what makes the splitting
> call cheap, so a splitting template that references `{FEW_SHOT_EXAMPLES}`
> gets nothing rather than an error. See
> [which placeholders a stage is allowed to render](../lib/idp_common_pkg/idp_common/classification/README.md#which-placeholders-a-stage-is-allowed-to-render).

**Windowing.** A packet larger than one window is split into overlapping windows
whose results are merged:

```yaml
classification:
  combined:
    granularity: packet
    packet:
      window_pages: "20"    # 0 = never window: a packet too large for the model fails
      overlap_pages: "2"
```

Splitting at packet granularity, under split-then-classify, has the same window settings at
`classification.split_then_classify.splitting.llm.packet`.

The default of 20 is where Bedrock starts downscaling: above 20 image blocks in
one request every image is shrunk to 2,000px, so a wider window with images on
silently halves its own page resolution.

The overlap exists so the window *after* a junction can see the pages before its
own first page — a boundary landing on a window's first page would otherwise
have to be judged with no preceding context, which is precisely the weakness
packet granularity exists to fix. The overlapping pages' own verdicts are taken
from the **earlier** window, which is the one that had their preceding context.
Windows are merged by projecting each window's segments onto per-page verdicts
and re-running the same fold page-level classification uses, so a windowed packet
and a page-level document cannot disagree about how verdicts become segments.
A single window (the common case) uses the model's segments directly, unless
they overlap: when a call returns segments that share pages (a 1–5 segment
followed by a 2–2 segment, say), each page is kept in the segment the model
reported **first** — the same rule a windowed packet applies — and a warning names
the pages. Every page therefore belongs to exactly one section. The later segment
still starts a new document at the first page it keeps, so two documents of the
same class that the model let share a page are not joined into one. The exception
is a segment lying wholly **inside** another one from the same call, such as a
whole-packet 1–4 segment listed together with 2–2, 3–3 and 4–4: the inner, narrower
segment keeps its pages and the enclosing one keeps the rest, so the documents the
model listed inside it stay separate sections whether the reply listed them before
or after the segment enclosing them. The rule is applied page by page: of the
segments covering a page, any that encloses another of them is set aside, and the
one reported first among the rest keeps the page. Two segments that only share some
pages therefore still give a shared page to the one reported first, unless that one
also encloses another segment covering the page. If a
model reports a spurious small segment inside a correct larger one, the larger
document is split around it.

A window that fails deterministically does not discard the others: the error is
recorded and the other windows' boundaries are kept. A window that fails with a
throttle or another transient error stops the pass instead, and the classification
step is retried with the state machine's backoff, so one throttled call does not fail
the document.

A reply that is not JSON gets one re-prompt asking for the JSON only. A reply that is
JSON but not an object holding a `segments` list, or whose every segment is unusable
(a required key missing, unreadable or reversed page numbers, a `type` that is not
text, or no page of the document covered), or that holds a number too long to read
(over 4,300 digits) or nesting too deep, gets the same re-prompt,
with a line naming the keys each segment must carry. A window makes at most one such
re-prompt, so if the second reply is unusable in either way the window fails with an
error saying so. A reply with no segments at all, and a reply cut off at
`max_tokens`, are not re-prompted; the window fails with an error saying which.
Every call is metered. See the
[classification module README](../lib/idp_common_pkg/idp_common/classification/README.md#windowing-and-merging)
for the details.

`window_pages` is a page count, so a window can still be too large for the model
once its page images are attached: a full window of full-resolution scans can
exceed a smaller model's input, and the Converse API also limits how many images
one message may carry, so with images on a large `window_pages` can be refused for
its image count however few tokens it holds. A window the model refuses as too
long, or as carrying too many images, is split in two and both halves
are retried, down to single pages, with the overlap repeated at the junction and
merged by the same earlier-window rule. Retrying is bounded: the calls made for
split windows stop at twice the packet's page count, and anything left is reported
as not classified. Every half that fits is a separate billed call, so if this
appears in the logs routinely, lower `window_pages` or set `image.target_width` /
`target_height`. With `window_pages: 0` the window is not split.

**How to pick the two numbers.**

- Keep `window_pages` at **20 or below** whenever images are on, so a request
  stays under the 20-image-block threshold above which Bedrock downscales every
  image. Raising it to get fewer calls costs page resolution on every call.
- Keep it **no smaller than your longest single section**. A section that
  straddles two windows has its boundary judged twice from two partial views,
  which is the main way windowing loses accuracy. If your longest section is
  longer than 20 pages and images matter, prefer page granularity over a wide
  window.
- `0` means never window: one call for the whole packet, which fails outright
  above the model's context window rather than degrading. Use it when you need
  the old single-call behaviour and your packets are bounded.
- `overlap_pages` must be **strictly smaller** than `window_pages` or the save is
  refused. It should cover the longest run of continuation pages you expect
  before a boundary cue appears — 2 is enough when first pages are clearly
  marked, more when a section opens with a cover sheet or a table that runs on.
  Each additional window costs `overlap_pages` extra pages of input, so the cost
  is roughly `overlap / (window - overlap)` on top of the un-overlapped page
  count.

The number of calls over N pages is 1 when `window_pages` is 0 or N fits in one
window, and otherwise `ceil((N - window_pages) / (window_pages - overlap_pages))
+ 1`.

##### Schema enforcement for packet calls

A packet call asks for a `segments` JSON object in its prompt and parses the
reply. A reply that does not parse costs one re-prompt, and a second unreadable
reply fails the window, which on an unwindowed packet is the whole document.
`packet.schema_enforcement` puts the shape of that reply on the request instead.
It is set per call, on `classification.combined.packet` and on
`classification.split_then_classify.splitting.llm.packet`, and it is shown as
**Schema enforcement** in the call's **Packet settings** on the Configuration
page.

| Value | What the request carries | Models |
|---|---|---|
| `none` (default) | Nothing beyond the prompt; the request is the same as before the setting existed | All |
| `tool` | The segments schema as a Converse tool the model is forced to call | Models that accept a forced `toolChoice`; not Claude Opus 5.5 or 5.6, Claude Sonnet 5.5 or 5.6, a LambdaHook or a GPT-5.x model |
| `native` | The segments schema as a Bedrock structured-outputs JSON Schema, so the reply always matches it | Claude models whose model card lists structured outputs; not Nova, Grok, Astra, a LambdaHook or a GPT-5.x model |

The schema is built from your configuration. For the combined call it lists
your classes as the allowed values of `type`, each segment's
`ordinal_start_page` and `ordinal_end_page` as integers, a `reason`, and the
confidence the call's `confidence.mode` asks for: `candidates` (drawn from the
same class list) in `topk` mode and `confidence` in `verbalized` mode. All of
them are required. For the splitting call it lists the two page numbers and a
`boundary_reason` only, because that call never reports a class. The prompt is
not changed.

The reply still goes through every check a prose reply gets. A segment outside
the pages shown is dropped, a page the reply leaves out joins its neighbour and
is reported, and class validation still runs. A schema guarantees the reply's
shape, not that its ranges cover the packet.

When the chosen value cannot apply, the call runs as it would under `none` and
the classification log says why. That happens when the model or route cannot
take the request (the table above), and when Bedrock rejects the schema with a
`ValidationException`. In that case the request is sent again once without the
schema, and the rejection is remembered for that model until the function's
container is recycled. A content-filter block, an input that is too long and an
image rejection are not retried this way, because the request would be refused
the same way without the schema. A model that accepts the forced tool and
answers in prose anyway, and a structured reply that stopped at `max_tokens`,
are parsed as text, as under `none`.

**Measured effect.** Measured on 2026-12-23 with the `lending-package-sample`
classes, combined packet classification, text and images, Claude Haiku 4.5 and
Textract page text, on two sample packets: `lending_package.pdf` (6 pages, 6
documents; 5 runs per value) and `lending_package-long.pdf` (27 pages in two
windows; 3 runs per value).

| | `none` | `tool` | `native` |
|---|---|---|---|
| Replies that needed a re-prompt, and windows that failed | 0 | 0 | 0 |
| Pages left in no section | 0 | 0 | 0 |
| 6-page packet: sections exactly right | 5 of 5 | 5 of 5 | 5 of 5 |
| 27-page packet: sections found (every run identical) | 12 | 12 | 14 |
| Input tokens, change from `none` (6-page / 27-page) | - | +7.6% / +3.0% | +4.8% / +1.9% |
| Output tokens, change from `none` (6-page / 27-page) | - | -0.8% / +4.9% | -15.7% / -8.3% |
| Median seconds per packet (6-page / 27-page) | 9.7 / 21.4 | 9.8 / 23.0 | 9.2 / 21.3 |

No reply failed to parse under any value, so these packets cannot show the
failure the setting exists to remove; they show what it costs when nothing
fails. The 27-page packet holds three pairs of identical single-page documents
(two payslips, two checks, two insurance applications). Under `none` and `tool`
every pair was returned as one two-page section; under `native` the payslips and
the checks were split and the insurance applications were not. That is one
packet at temperature 0, so it is a single observation repeated, not evidence
that `native` finds boundaries better.

Keep `none` unless your own packets show malformed replies: check the
classification log for "could not be parsed as JSON" and "held no usable
segment" re-prompts, which are the failures this setting removes. Then compare
the modes on a sample of those packets before you change it.

##### Limitations of packet-level classification

Despite its strengths in handling full-document context, this granularity has several limitations:

**Context & Model Constraints:**: 
- Long documents can exceed the context window of smaller models. Set the call's `packet.window_pages` to split them; with `window_pages: 0` the request fails outright.
- Lengthy inputs may dilute the model’s focus, leading to inaccurate or inconsistent classifications.
- Requires high-context models. A 1-million-token input window is reached two different ways, and only one of them is a `:1m` id. The extended-context Claude variants — `us.anthropic.claude-sonnet-4-6:1m`, `us.anthropic.claude-sonnet-5:1m` and the `:1m` Opus variants — **opt into** it; `us.anthropic.claude-sonnet-5-5` and `us.anthropic.claude-haiku-5-5` have it **by default** and have no `:1m` id at all, so looking for one rules out two models that already qualify. Amazon Nova 2 Lite also has a 1M window, by default and with no `:1m` id. Every other base Claude 4.x/5 model carries 200K, Nova Pro and Nova Lite 300K, and Nova Micro 128K. Smaller models are not suitable for this method. `config_library/model_config_limits.yaml` is the authority for which id gets which window.
- For more details on supported models and their context limits, refer to the [Amazon Bedrock Supported Models documentation](https://docs.aws.amazon.com/bedrock/latest/userguide/models-supported.html).

**Scalability Challenges**: Not ideal for very large or visually complex document sets. In such cases, page granularity is more appropriate.

### The SageMaker UDOP backend is not deployable from this solution

`ClassificationService` accepts `backend="sagemaker"` alongside the default
`"bedrock"`, which routes page classification to a pre-trained UDOP (Unified
Document Processing) model on a SageMaker endpoint. **Nothing in the deployed
solution reaches it**: no template takes a UDOP endpoint parameter, and the
classification Lambda constructs the service without a `backend` argument, so it
always takes the Bedrock default. The parameter is usable only by code calling
the library directly, with an endpoint it supplies itself.

Everything else on this page describes the Bedrock path.

## Section Splitting

`classification.document_shape.sectionSplitting` controls how classified pages are grouped into sections. It applies to both strategies and both granularities, and the configuration editor shows it under *Advanced - known document shape* with the labels *Detect boundaries (default)*, *One section* and *One per page*. It has three values:

### Available Values

#### 1. `disabled` - No Splitting (Entire Document = One Section)

**Behavior:**
- All pages are assigned to a single section
- Uses a **page-weighted vote across the segments that were detected** to determine the document class: each segment casts as many votes as it has pages, and the class with the most votes wins
- Excludes segments whose class is not one of the configured classes, so unclassifiable and blank pages do not affect the result
- If there's a tie, uses the class of the earliest segment carrying a tied class, for determinism
- Ignores the detected boundaries when building sections — it still reads them to weight the vote
- With a **single-class configuration**, sends no page to the model: every page is given that class with confidence `1.0`. Under `llm_determined`, a multi-page document in such a configuration still goes to the model for its section boundaries: page by page at page granularity, and in one call for the whole document at packet granularity
- Under split-then-classify, makes **no splitting call**: the whole document is one segment, given its class by one section classification call

**Use Cases:**
- Documents known to be single-type with no internal divisions
- Simplified processing where granular section splitting isn't needed
- When you want to force all pages to be treated as one cohesive section
- **Documents with occasional blank or unclassifiable pages** (these won't affect the final classification)

**Configuration Example:**
```yaml
classification:
  document_shape:
    sectionSplitting: disabled
```

**Result:**
- Document with 10 pages → 1 section containing all 10 pages
- All pages assigned the most common (voted) class

**Voting Behavior:**

The `disabled` value votes on the document classification, which provides
robust handling of edge cases. The same rule runs at **both** granularities and
under both strategies — what differs is only how the segments it counts were
produced:

1. **Config-Driven Voting**: Only segments whose class matches a document type defined in your configuration are eligible to vote. This automatically excludes:
   - Blank pages (`unclassifiable_blank_page`, `blank`, etc.)
   - Error states (`error (backoff/retry)`, `unclassified`)
   - LLM hallucinations or typos that don't match any defined class

2. **Pages, Not Segments, Are The Weight**: each eligible segment contributes one vote per page it covers, so a 5-page segment outweighs a 1-page one. The class with the most page-votes becomes the document classification.

3. **Tie-Breaking**: If two classes have the same weight, the class of the earliest segment carrying a tied class is used for determinism.

4. **Fallback**: If no segment carries a configured class, the first segment's class is used, with a warning in the log.

⚠️ **One disagreeing page leaves the section unscored.** A page whose own
verdict was a class other than the winner has its confidence cleared, and a
section's confidence is the aggregate over all its pages, which is `None` as soon
as any page is unscored. A page that produced no verdict of its own inherits its
segment's class *and* confidence, so silence does not count as disagreement —
see [Not scored vs. scored 1.0](#not-scored-vs-scored-10).

**Example:**
```
6-page document with classifications:
- Page 1: DRILLING_PLAN_GEOLOGIC
- Page 2: DRILLING_PLAN_GEOLOGIC  
- Page 3: DRILLING_PLAN_GEOLOGIC
- Page 4: DRILLING_PLAN_GEOLOGIC
- Page 5: DRILLING_PLAN_GEOLOGIC
- Page 6: unclassifiable_blank_page (excluded from voting)

Voting result: DRILLING_PLAN_GEOLOGIC (5 votes)
→ Entire document classified as DRILLING_PLAN_GEOLOGIC
```

**GitHub Issue Reference:**
This voting behavior addresses [Issue #167](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/167) where documents with blank last pages were incorrectly classified as the blank page type.

#### 2. `page` - Per-Page Splitting (Each Page = Own Section)

**Behavior:**
- Every page becomes an independent section
- Each page keeps the class it was individually assigned
- **Prevents automatic joining of adjacent same-class sections**
- Under split-then-classify, makes **no splitting call**: each page is its own segment, given its class by its own section classification call

**Use Cases:**
- **Critical for long documents with multiple same-type forms** (e.g., multiple W-2 forms, multiple invoices)
- When LLM boundary detection is unreliable or fails frequently
- Government form processing where each form must be processed independently
- Scenarios where deterministic splitting is required

**Configuration Example:**
```yaml
classification:
  document_shape:
    sectionSplitting: page
```

**Result:**
- Document with 10 pages → 10 sections (one per page)
- Each page maintains its individual classification

**GitHub Issue Reference:**
This value directly addresses [Issue #146](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/146) where long documents with multiple same-type forms were being incorrectly joined together.

#### 3. `llm_determined` - LLM Boundary Detection (Default)

**Behavior:**
- Uses "Start"/"Continue" boundary indicators from LLM responses
- Automatically groups related pages into logical sections
- Implements BIO-like tagging for sophisticated section segmentation

**Use Cases:**
- Complex packets requiring intelligent boundary detection
- When LLM boundary detection works reliably
- Default behavior that works well for most use cases

**Configuration Example:**
```yaml
classification:
  document_shape:
    sectionSplitting: llm_determined  # This is the default
```

**Result:**
- Document with 10 pages → Variable number of sections based on LLM boundary detection
- Pages grouped according to section boundaries and class changes

### Value Comparison Table

| Value | Sections Created | Boundary Detection | Same-Type Handling | Deterministic | Performance |
|----------|-----------------|-------------------|-------------------|---------------|-------------|
| `disabled` | 1 section always | None — asserted | All joined | Yes | Fastest |
| `page` | N sections (N pages) | None — asserted | Never joined | Yes | Fast |
| `llm_determined` | Variable | LLM boundaries | May join | No | Standard |

### What decides the choice

⚠️ **`disabled` and `page` are assertions, not preferences.** They do not ask
the model to lean one way; they replace boundary detection with a claim about the
document, and nothing downstream can recover from the claim being wrong. A packet of
eight forms declared `disabled` returns one section, with one extraction over
eight forms' worth of pages. That is why these two sit under `document_shape` —
*what you already know about this document* — rather than beside the strategy.

So the choice is really a question about your input, not about accuracy:

- **You know every document holds exactly one section** → `disabled`. This is the
  common case for a single-document intake pipeline, and it is the only value
  that enables `maxPagesForClassification`.
- **You know every document is a run of one-page sections**, or a packet holds
  same-type forms back to back and you would rather over-split than merge them →
  `page`. This is the deterministic answer to the multiple-W-2 problem below.
- **You do not know, or documents vary** → `llm_determined`, the default. Pay for the
  boundary decision.

Three further properties worth knowing:

- **`disabled` and `page` are the only values that let a multi-page document
  skip the model entirely.** With a single-class configuration, or a
  document-name regex match that already fixes the class, there is nothing left
  to decide and no call is made. Under `llm_determined` the model is still called
  in both of those cases when the document has more than one page, on purpose:
  the class may be known but the boundaries are not, and silently skipping the
  call would collapse every packet into one section. A single-page document
  skips the call under `llm_determined` too, because one page cannot be split.
- **`document_shape` applies identically under both strategies.** Under `split_then_classify`
  a declared shape skips the splitting call outright, leaving one section
  classification call per asserted section.
- **`split_then_classify` with `sectionSplitting: page` is strictly dominated.** It makes
  one classification call per page with no splitting call, which on a measured
  3-page document cost the same requests and essentially the same input tokens as
  `combined` at page granularity (3 calls, 1,545 against 1,527 input tokens) —
  the same price for a configuration that cannot return a per-page boundary
  verdict. If you want one section per page, `combined` is the simpler
  spelling.

### Configuration Placement

`sectionSplitting` sits under `document_shape`, beside the page limit that only
applies to a single-section document:

```yaml
classification:
  document_shape:
    sectionSplitting: disabled         # Options: llm_determined (default), disabled, page
    maxPagesForClassification: "3"     # Only with disabled: classify the first 3 pages
```

Both are assertions about the document, so both are checked when you save.
`sectionSplitting` accepts only those three values — an unrecognised one is
**refused**, naming the setting, rather than quietly becoming `llm_determined`,
which is the expensive value and changes where sections start. Clearing the field
takes the default silently, as clearing any other setting does.

⚠️ The same check runs on **deploy**, not only on save. A `CustomConfigPath`
file carrying an unrecognised `sectionSplitting` fails the stack operation that
applies it — which on an update means a rollback, so correct the value before
deploying rather than after. `strategy`, either `granularity`, `boundary_hints`,
either `method` and `section_classification.pages` behave the same way; the
exceptions are `reasoning_effort` and `maxPagesForClassification`, which are
normalised with a warning because a bad value there has a safe reading. No
shipped preset or configuration can carry a bad one: the editor renders these as
picklists, and every value in `config_library/` is on-list.

`maxPagesForClassification` accepts `ALL` or a positive number of pages;
anything else — a word, a negative number, an unquoted YAML `true` — is reported
and the document is classified in full, because that is what the pipeline does with a
limit it cannot read, and a stored value saying otherwise only looks like a
setting that is in force.

### Interaction with the strategies

**Combined, page granularity:**
- `disabled`: All pages in one section, with the class most pages were given (see Voting Behavior above)
- `page`: Each page's individual classification preserved in separate sections
- `llm_determined`: Pages grouped by class + boundary verdicts

**Combined, packet granularity:**
- `disabled`: All pages in one section, with the class most pages were given
- `page`: Each page gets its own section, with the class of the segment it fell in
- `llm_determined`: The model's segments used as sections (default behavior)

**Split-then-classify:**
- `disabled`: No splitting call; one section classification call over the document
- `page`: No splitting call; one section classification call per page
- `llm_determined`: The splitting call finds the segments, then one section classification call each

### Real-World Example: Multiple W-2 Forms

Consider a 6-page document containing three W-2 forms (2 pages each):

**With `sectionSplitting: llm_determined` (may work or may fail):**
```
Result depends on LLM boundary detection accuracy
Best case: 3 sections (one per W-2)
Worst case: 1 section (all W-2s incorrectly joined)
```

**With `sectionSplitting: page` (deterministic solution):**
```
Page 1 → Section 1 (W-2)
Page 2 → Section 2 (W-2)
Page 3 → Section 3 (W-2)
Page 4 → Section 4 (W-2)
Page 5 → Section 5 (W-2)
Page 6 → Section 6 (W-2)

Result: 6 independent sections
Each W-2 page processed separately
No risk of incorrect joining
```

**With `sectionSplitting: disabled` (simplest case):**
```
All 6 pages → Section 1 (W-2)

Result: Single section
Entire document treated as one unit
```

## Page Order

Pages are classified in the order they were scanned. When a file's pages were
scanned out of order (an automatic feeder misfeed, a re-stacked batch), the
classifier sees them out of order too, and a multi-page form whose pages are not
adjacent in the scan becomes two sections: its second page, seen before its first,
looks like the start of a new document. Raising `contextPagesCount` gives each page
more neighbours to judge from, at a cost in tokens on every call, and does not help
once the pages are far apart.

`classification.document_shape.pageOrder` (*Page order* in the editor, under
*Advanced - known document shape*) changes the order the classifier sees:

| Value | What happens |
|---|---|
| `scan` (default) | Pages are classified in scan order, as they always have been. |
| `printed_page_numbers` | Each page's printed page number is read from its OCR text, and when the numbers can be trusted the pages are classified in that order. |

```yaml
classification:
  document_shape:
    pageOrder: printed_page_numbers
```

It applies to both strategies and both granularities, and to `maxPagesForClassification`
(the first N pages become the first N *printed* pages). It does nothing in Blueprint mode,
on a one-page document, or when classification calls no model at all (one configured
class, or a document-name regex match, under `sectionSplitting: disabled` or `page`).

### How page numbers are read

The numbers come from the text the OCR step already wrote for each page, so no model
is called; the only added cost is one read of each page's text. Only the first three
and the last three non-empty lines of a page are looked at, which is where running
headers and footers land, so a number in the body of a page is not read. Notes the
OCR step appends after the page text (the signature-detection summary and the
`ocr.mark_handwriting` legend, each starting with its own `--- OCR … ---` header) are not
printed on the page and are not counted as its last lines. The `(HANDWRITING)`
marker that setting puts after handwritten words is ignored too, so a page number
Textract read as handwriting is still read. Two kinds of marking are recognised:

- **Explicit**: `Page 3 of 7` or `Pg. 3/7` anywhere on one of those lines; `Page 3`,
  `p. 3`, `3 of 7` or `- 3 -` as a line of its own; and `Page 3` at the end of a
  line that holds other text (`Form 1040 (2023)  Page 3`, `Rev. 01/2026 • Page 3`)
  when it is written as a label: `Page` with a capital, after something other than
  a word. `continued on page 3` and `see Page 3` are read as references to another
  page and ignored; `Continued on reverse - Page 3` still reads as 3.
- **Bare**: a line that is only a number (`3`) or a fraction (`3/7`), used only when
  the page has no explicit marking.

Numbers of more than three digits (a year) and a `3 of 2` are not page numbers, and
a page that prints two different totals (`Page 2 of 4` and `Page 2 of 5`) is
ambiguous.

### When the pages are reordered

All or nothing. The pages are reordered only when **every** page has exactly one
number, the numbers are distinct and form one run with no gaps, every page that
prints a total prints the same one and no number exceeds it, and — if any page's
number is a bare numeral — the run starts at 1 (a bare number is also what a form's
box value looks like on a line of its own). A document that is already in printed
order is classified exactly as with `scan`.

Otherwise the scan order is kept, the document is classified exactly as with `scan`,
and the first section carries a `classification_page_order_not_applied` warning
naming the reason and the pages concerned:

| Reason | Meaning |
|---|---|
| `no_text` | A page has no OCR text (an image-only page, a blank sheet, or `ocr.backend: none`). |
| `ambiguous` | A page shows two different candidate numbers. |
| `no_number` | A page has no recognisable page number in its header or footer. |
| `inconsistent_totals` | Pages print different totals (`of 4` and `of 5`), or a number above the printed total. |
| `duplicate` | Two pages print the same number. This is what a packet of several documents each numbered from 1 produces, and one sequence cannot order them. |
| `gap` | The numbers skip one (1, 2, 4). |
| `unanchored` | The numbers include bare numerals and do not start at 1. |

The warning counts towards the document's *Processing Issues* badge like any other
issue, so enable the setting where scans are mostly numbered.

### What the results look like

Page IDs do not change. Page 3 of the scan is page 3 in the results, in the page
viewer, in extraction and assessment, in `page_indices` and in evaluation, whatever
order it was classified in. What changes is which pages are grouped together: a
form printed as pages 2 and 3 but scanned as pages 3 and 1 becomes one section whose
`page_ids` are `["1", "3"]`, listed ascending like any section's. Sections are
listed and numbered by their first scan page, as they are with `scan`, so a document
whose grouping does not change gets the same section IDs either way — which is what
evaluation pairs sections by. The order used is recorded on the document as
`metadata.page_order`, with `printed_order` holding the scan page IDs in printed
order; page references in classification's processing issues and errors are
rewritten to the scan page IDs.

Three things to know:

- **Extraction reads a section's pages in ascending page-ID order**, so the form
  above is extracted with scan page 1 (its printed page 3) before scan page 3 (its
  printed page 2). The grouping is right; the order within the section is the scan
  order.
- **A classification reason is the model's own text**, and a page number it mentions
  refers to the order the model was shown, which is the printed order.
- **Pages from different documents whose numbers happen to form one run are
  reordered.** Measured on the text embedded in this repository's sample PDFs, 2,000
  random mixtures of 2 to 6 text-bearing pages drawn from different places produced a
  usable order 7 times, all of them two-page mixtures. In 4 the numbers were already
  in scan order, so nothing moved; 3 were reordered, and one of those was two pages
  of the same statement put back in order. Two bare numerals that happen to read 2
  and 1 (a packing slip and a return form, each ending in a lone number) are swapped
  the same way. A scanned PDF has no
  embedded text, so the image-only samples were not part of that measurement.

## Pages Classification Could Not Classify

A page can come out of classification without a usable class. When that happens
the page is labelled `unclassified` (or `fallback_class`, which defaults to
the same), and because no class of that name exists in configuration it has no
extraction schema — so extraction skips the model for its section and the section
completes holding no data. A document in that state still completes normally, and
that is the right behaviour: one unreadable page should not discard the rest of a
packet.

What it must not do is complete without saying so. Classification records a
processing issue on the section that holds the page, which is where the Sections
panel renders it and where `ProcessingIssueCount` on the document counts it. The
severity says how much attention the case deserves:

> **Scope: the combined strategy at page granularity, and section classification under
> split-then-classify.** On the page-level path every case below is recorded. Under
> split-then-classify, the section classification step records two of them on the
> section: `classification_failed` when its call fails (or returns no class with
> `enforceValidClasses` off), and `classification_invalid_class_fallback` when the
> fallback class replaced an out-of-vocabulary answer. Packet granularity with the
> combined strategy records none of those three, except `classification_page_no_content`
> for a text-only packet that OCR read as entirely blank (see its row). At packet granularity, under either
> strategy, it records `classification_page_assigned_to_neighbour` instead when the
> model's page ranges left a page out. `classification_confidence_missing` can be recorded
> on any of these paths when the call that chose a class was asked for a confidence,
> except for the sections the table lists as unscored by design. When `maxPagesForClassification` limits
> classification to the first pages, the issues recorded on those pages are carried
> onto the document's one section.

| Issue code | Severity | What happened | What to do |
|---|---|---|---|
| `classification_failed` | error | A classification attempt errored, exhausted its retries, or its required `image_uri`/`raw_text_uri` were missing, so the page has no class of its own and nothing was extracted from it, unless `sectionSplitting: disabled` gave it its section's class (see below the table). On the Bedrock backend's page path it is produced in two cases: the page's text or image could not be read from S3, or a page artifact is missing, so nothing was sent — the root cause names the read that failed, and the document also fails — or the page's reply was withheld by a content filter, described below. Otherwise it comes from `classify_page_sagemaker`, which a stack this solution deploys does not use: no template here creates a SageMaker endpoint or UDOP model, and you reach it only by pointing the classifier at your own endpoint through the `samples/lambda-hook-inference` hook. On the page-level path, a Bedrock model call that errors propagates instead and fails the document, where the error appears in the execution history rather than as an issue. Under split-then-classify, a section classification call that errors is caught per segment: the section is labelled `unclassified`, carries this issue with the call's error as its root cause, and the error is also in the document's errors. The exception on both paths is a reply Amazon Bedrock's content filter withheld (a `ValidationException` saying the output was blocked by the content filtering policy): that page or section is labelled `unclassified` and carries this issue naming the block, but the block is not added to the document's errors, so the rest of the document is classified and completes. The same applies to a reply Amazon Bedrock ends with the stop reason `content_filtered`, or `guardrail_intervened` when the stack's guardrail blocked it, instead of raising an error. A block still fails the document on a packet-granularity call (including a withheld reply whose text would have parsed as a class, which was previously accepted as one), on a split-then-classify splitting call, when the document name matched a class's `x-aws-idp-document-name-regex` (the page's class is asserted, so labelling it `unclassified` would split the asserted document around it), and when `maxPagesForClassification` limits classification to a sample of pages (the sample's class is given to every page of the document, so a blocked sample would leave the whole document `unclassified` with no error). A throttle or another transient error is not caught that way: it fails the classification step, which the state machine retries | For a read failure, check the page's artifacts in the working bucket and reprocess. For a content-filter block, review the page, or reprocess with a different classification model. For a split-then-classify section, check the section classification model call in the ClassificationFunction log group (throttling, model access, quota) and reprocess. Otherwise check the ClassificationFunction log group for the page and, if you supplied the endpoint yourself, its health, model access and quota |
| `classification_page_no_content` | warning | The page had nothing to classify: no usable OCR text (text that is only whitespace counts as none), and no page image either because none could be loaded or because `modality.images` is off. With images on, a blank page normally still has an image and does not land here; with text-only modality, every page without OCR text does (separator sheets, signature pages, image-only scans). Such an empty page is labelled `unclassified` (under `sectionSplitting: disabled`, usually its section's class; see below the table) and the rest of the document is classified and completes normally. A page whose text or image could not be read, or whose page artifact is missing, still fails the document, and the message names the read that failed. It is also recorded when no model is called because the document's name matched a class's `x-aws-idp-document-name-regex` or the configuration has one class, under `sectionSplitting: disabled` or `page`: with `modality.images` off at combined page granularity each page's text is read to check it (only the pages the model path would classify when `maxPagesForClassification` is set: the first N pages with text, and the blank pages before them), and a blank page is named in the issue as given the asserted class (a page whose text could not be read is not reported there and does not fail the document). At packet granularity with images off, it is recorded when every page of the document has no OCR text and a real OCR backend produced that text (a blank fax, say): no model is called, every page is labelled `unclassified` (or the class a document-name regex asserts), and the document completes. Under split-then-classify, images must be off for both the splitting call and section classification; when only section classification sends images, the document fails with a message naming the splitting call's `modality.images`. When images are inferred from the prompt rather than set, a document under `ocr.backend: none` fails instead (with images set off explicitly, that configuration is refused when saved), and so does a document any of whose pages' OCR text could not be read; the message names which | Check the OCR step for those pages unless they are genuinely empty. If image-only pages are expected, turn `modality.images` on so they can be classified |
| `classification_invalid_class_fallback` | warning | The model returned a class outside the configured vocabulary after every retry, so `fallback_class` was assigned. The stored class is not the model's answer, and extraction ran against the fallback's schema, except under `sectionSplitting: disabled` when the section's class is another one (see below the table) | Add the class the model kept choosing if it is legitimate, or sharpen the class descriptions it confused. See [Enforcing a Valid Class Vocabulary](#enforcing-a-valid-class-vocabulary-validation--retry) |
| `classification_page_order_not_applied` | warning | `document_shape.pageOrder` is `printed_page_numbers`, and the printed page numbers could not be trusted for the whole document, so the pages were classified in scan order. Recorded on the first section; `details.reason_code` and `details.problem_page_ids` say why and which pages. See [Page Order](#page-order) | Nothing, if scan order is right for this document. Otherwise check the named pages' OCR text for their page numbers |
| `classification_page_assigned_to_neighbour` | warning | Packet granularity only. The page ranges the model returned left these pages out of every document, so each was added to the document of the page before it in the same packet call (or, when nothing precedes it in that call, the document after it) and given that document's class. Under `sectionSplitting: disabled` this is not needed, because the one section already holds every page. The pages were extracted with that section; what is not the model's answer is which section they are in. A page whose packet call failed is not placed this way: no call decided anything about it, and the failure is already reported as a document error | Check that the pages belong to the section they were added to |
| `classification_confidence_missing` | warning | The call that chose these sections' classes was asked for a confidence (`confidence.mode` is `topk` or `verbalized`), but its reply carried no usable `candidates` or `confidence` key for them, so they are stored with no score. The class is still the model's answer. This is **one issue per document**, attached to the first unscored section. Its message names up to 20 of the unscored sections and up to 20 of their pages. `details` lists up to 100 section ids and 100 page ids, with `section_count` and `page_count` giving the full totals. Sections unscored by design are not reported: a document-name-regex class, a fallback class, a decision-model label that did not escalate to the LLM, a reply with no class, a page relabelled with its section's class under `sectionSplitting: disabled`, and the one section a `maxPagesForClassification` sample is extrapolated to | Confidence-based review has nothing to act on for those sections. If you wrote your own `<output-format>`, add the key to its JSON example (see [The output-format example names the key](#the-output-format-example-names-the-key)). Otherwise try another classification model |

One issue per section per cause, listing the page IDs, so a long run of
unclassifiable pages produces one row rather than one per page.
`classification_confidence_missing` is the exception: it is one issue per document.

**Under `sectionSplitting: disabled` such a page usually takes its section's
class.** The document's one section gets the configured class with the most pages
(or, when no page has a configured class, the first page's class), and every page is
relabelled with it, including a page whose classification failed, that had nothing
to classify, or that was coerced to the fallback. That page is then extracted with
the rest of the section, against the section's class's schema, not left out as
`unclassified` and not extracted against the fallback's schema; its confidence is
left unscored, because the class it now carries is not one it predicted. The same
relabelling happens when the document's name matches a class's
`x-aws-idp-document-name-regex`, which assigns that class to every page.

The issue's message says which happened. When the class the page ended up with
differs from the one classification gave it (`unclassified`, or the fallback class),
the message names the section's class and says the page was extracted against its
schema, or, when that class is not a configured class (with `enforceValidClasses`
off, or a fallback the configuration does not define), that there was no schema and
nothing was extracted. When the section's class is excluded from processing
(`x-aws-idp-exclude-from-processing`), the message says so and that nothing was
extracted, whichever class the page carried. When the two agree, for example when every page failed or the
fallback class won the vote, the message reads as it does under the other settings.

**Why two of them are warnings and not errors.** An error-severity issue puts a red
indicator on the section in the UI, and an indicator that appears on most documents
is one nobody reads — the same reasoning that keeps the confidence alarm usable in
[Monitoring](./monitoring.md#confidence-assessment-degraded). The fallback case is
where a page the model cannot place ends up, so it is the one you are most likely to
see; a class was assigned, it is just not the model's.

⚠️ The document list's **Processing Issues** badge is severity-blind — it renders
`ProcessingIssueCount`, which counts warnings and errors alike — so a deployment
whose documents routinely contain pages the classifier cannot place will show the
badge on them. That is the intended reading, since those pages produced no extracted
data, but if it is unwanted the lever is to define a catch-all class the model can
legitimately choose (see **Catch-all class** under [Enforcing a Valid Class
Vocabulary](#enforcing-a-valid-class-vocabulary-validation--retry)), which removes
the condition rather than hiding it. The badge clears when a later run of the
document records no issues; a "has processing issues" **filter** is stickier, because
the index attribute behind it is only ever set and never cleared.

**Why no CloudWatch metric.** Every fleet-level alarm in this solution is paired
with a threshold parameter a deployer tunes, and none of these three has an
established base rate to set one from; an unalarmed metric would only add cost.
The issues reach the Sections panel, the document's `ProcessingIssueCount` and the
processing-issues index, which is what a document-level query reads.

**Downstream.** The confidence pass does **not** also report an `unclassified`
section as unscored. It has no confidence to be missing that this page's issues do
not already explain, and a `root_cause` written from the Assessment step would
point the operator at Extraction, where nothing is wrong. A section whose class is
a *named* class missing from configuration is a different case and **is** reported
from both Extraction and Assessment — see
[Monitoring](./monitoring.md#confidence-assessment-degraded).

## Excluding Static Pages (e.g. Instructions, Legal Boilerplate)

Many forms packages bundle several pages of **static** content alongside
the pages that actually carry dynamic, applicant-specific data. Think of
the first four pages of a DS-11 U.S. Passport Application (WARNING
notice, fee instructions, FEDERAL TAX LAW disclosure, ACTS OR
CONDITIONS affidavit) — they are identical across every applicant and
carry no fields to extract.

You can mark a class as *excluded* so that downstream stages
(extraction, assessment, summarization, rule validation, evaluation)
will **skip** sections classified as that class, avoiding wasted LLM
calls, tokens, and noise in accuracy metrics.

https://github.com/user-attachments/assets/3c5106ee-ffaf-48d0-ac57-6de78a221474

### How classification decides a section is "excluded"

The **primary mechanism is the LLM classifier** using each class's
`description` field. Mark the class as excluded via
`x-aws-idp-exclude-from-processing: true`; the multimodal page-level
classifier then picks the class by description like any other class,
and the `excluded` flag propagates onto the resulting `Section`. This
is the canonical, robust path — tolerant of form revisions, OCR quirks,
wording differences, and visual-only pages.

The optional `x-aws-idp-document-page-content-regex` extension is just
a **tokens-saving fast-path** for pages whose OCR text reliably matches
a known stable boilerplate phrase; if the regex misses, the LLM still
classifies the page correctly via the description. Regex alone is not
a substitute for a well-written class `description`.

### Configuring through the UI

In the Web UI **Configuration Editor → Document Schema**, select a
document-type class and use the **"Exclude from Processing"** checkbox
and the **"Exclusion Reason"** text input (appears when the checkbox is
enabled). Changes round-trip through the standard configuration save
flow, no YAML editing required.

### Class-level extensions

Add two JSON Schema extensions to the class:

```yaml
- $schema: https://json-schema.org/draft/2020-12/schema
  $id: PassportApplicationInstructions
  type: object
  x-aws-idp-document-type: PassportApplicationInstructions
  description: >-
    Static informational pages of a DS-11 passport application —
    WARNING notice, fee instructions, FEDERAL TAX LAW, ACTS OR
    CONDITIONS affidavit. No applicant-specific data.

  # The new, feature-defining flag.
  x-aws-idp-exclude-from-processing: true

  # Optional human-readable reason, surfaced in UI badges and the
  # evaluation report.
  x-aws-idp-exclusion-reason: instructions

  # Optional: use the existing page-content regex fast path so pages
  # containing these anchor phrases are classified instantly without
  # an LLM call.
  x-aws-idp-document-page-content-regex: "(?is)(WARNING:\\s*False statements|FEDERAL TAX LAW\\s*Section 6039E|ACTS OR CONDITIONS)"

  # Excluded classes have no extractable fields.
  properties: {}
```

### What happens at each stage

| Stage | Behavior on an excluded section |
|-------|---------------------------------|
| **Classification** | Section is classified normally (regex fast path or LLM). The `excluded` and `exclusion_reason` flags are copied from the class config onto the `Section` object. |
| **Extraction** | `process_document_section` short-circuits and writes a small stub `result.json` with `{"status": "skipped_excluded_class", "excluded": true, ...}`. Zero LLM calls. |
| **Assessment** (confidence) | Returns without writing anything (no extraction results exist to assess). No processing issue and no `AssessmentConfidenceUnavailable` metric: an excluded section never had extraction run, so it has no confidence to be missing — unlike a section that *should* have been scored and was not, which is [reported](./monitoring.md#confidence-assessment-degraded). |
| **Summarization** | Writes a small `summary.json` stub. No LLM call. |
| **Rule Validation** | Skips the section in `validate_document_async`. |
| **Evaluation** | Filters excluded sections out of precision/recall/F1. They still appear in the markdown report under an **Excluded Sections (Not Evaluated)** table so nothing is silently dropped. |
| **Reporting database** | Excluded sections are skipped when writing the per-section parquet rows (their stub JSON has no attributes to aggregate). |
| **UI** | Sections panel renders excluded sections with a grey `Skipped: <reason>` badge next to the class name. |

### Backwards compatibility

* If the `x-aws-idp-exclude-from-processing` extension is absent (the
  existing case), everything behaves as before.
* Legacy snake_case keys `exclude_from_processing` and
  `exclusion_reason` are accepted too for hand-authored configs.
* `Section.to_dict()` only emits the flags when they are set, so
  documents persisted before the feature still round-trip cleanly.

### End-to-end example

A working sample config for the DS-11 passport application form is
available at `config_library/unified/ds11-passport-application/`
(together with a fixture PDF `samples/DS11-USPassportApplication.pdf`).
A single-file Jupyter notebook walking through the full pipeline —
OCR → classification (LLM + optional regex) → extraction → assessment
→ summarization, with side-by-side real vs. stub output inspection —
ships at
`notebooks/usecase-specific-examples/ds11-passport-application/demo.ipynb`.

## The split-then-classify strategy

`strategy: split_then_classify` (*Split first, then classify each section* in the editor)
splits the two jobs into two calls: a splitting call, then section classification.
`combined` stays the default.

```
packet ──► splitting ─────────────► segments {start_page, end_page}
                                        │
                                        ▼
           section classification ─► segments {start_page, end_page, class, confidence}
                                        │
                                        ▼
                     section forming, HITL, extraction (unchanged)
```

A combined call does two different jobs at once, and pays for it in two ways.
**Every boundary decision carries the whole class vocabulary** — the class list,
every description and every few-shot example — although finding a boundary does
not depend on any of it; at page granularity that prefix is paid once per page.
And **classifying scales with pages rather than sections**: a 40-page statement
is classified forty times to produce one answer.

```yaml
classification:
  strategy: split_then_classify
  split_then_classify:
    splitting:
      method: llm
      llm:
        granularity: packet        # page | packet — this call's own
        boundary_hints: none       # or class_names (names only, no descriptions)
        model: us.amazon.nova-2-lite-v1:0
        modality: {text: "", images: ""}
        packet: {window_pages: "20", overlap_pages: "2"}
    section_classification:
      method: llm
      pages: first_k               # first | first_k | all
      k: "2"
      llm:
        model: us.anthropic.claude-haiku-4-5-20251001-v1:0
        validation: {enforceValidClasses: true, maxValidationRetries: "2"}
        confidence: {mode: topk}
```

The splitting call has its own granularity, page and packet settings, prompts and
model settings — the same call shape as the combined call, asked a smaller question. At
packet granularity it is one call (or one per window) asking for page ranges; at
page granularity it is one call per page asking only `start` or `continue`, which
still makes N calls but drops the prefix from each. It has no validation or
class confidence, because it returns no class.

> ⚠️ **Writing a custom splitting prompt: the vocabulary placeholders render
> empty there.** `{CLASS_NAMES_AND_DESCRIPTIONS}`,
> `{CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS}` and `{FEW_SHOT_EXAMPLES}` are
> all substituted with nothing in a splitting prompt, at either granularity
> and whatever `contextPagesCount` is set to — that absence *is* the dropped
> prefix, so referencing one gets you silence rather than an error.
> `boundary_hints: class_names` is the supported way to put the class **names**
> into this call; it renders a short `{BOUNDARY_HINTS}` block, which in turn is
> empty in every call other than splitting, because it tells the model to
> report no class. See
> [which placeholders a stage is allowed to render](../lib/idp_common_pkg/idp_common/classification/README.md#which-placeholders-a-stage-is-allowed-to-render).

Section classification is **one call per segment**, over the pages `pages`
selects. `first_k` is the default because a section's identity is almost always
on its opening pages, while `all` makes classifying a long segment cost what
page-level classification cost. It has its own prompts, modality, image size,
validation and class confidence.

#### Setting `boundary_hints`

`boundary_hints` decides whether the splitting prompt is told your class
names. Leave it at **`none`** by default: withholding the vocabulary from the
splitting call is the saving split-then-classify exists for, and a boundary is a question
about where a section ends rather than about what kind it is.

Reach for **`class_names`** when `boundary_accuracy` is the metric that is
failing — not `label_accuracy` — **and** your class names are the kind of string
that appears on a first page: a form number (`form_1040`, `w2`), a document
title, an institution's own name for a statement. Those give the model a literal
token to look for at the top of a page. If your class names are internal labels
(`type_a`, `customer_doc_3`), `class_names` sends tokens that match nothing and
costs the saving for no signal. On the over-split fixture [measured
above](#page-versus-packet-granularity-opposite-failure-modes),
`class_names` changed nothing, which is the expected result when the ambiguity
is about extent rather than identity. `class_names` sends names only, never
descriptions or examples.

#### Setting `pages` and `k`

`pages` decides how much of each section the classifying call sees, and it is
the only split-then-classify setting whose cost grows with section length:

- **`first_k` with `k: 2`** is the default and covers the opening identity block
  of nearly every form — a cover page plus the first content page.
- **`first`** is the cheapest. Use it when every class is identifiable from its
  very first page, which is usually true of forms and statements.
- **`all`** makes a long section cost roughly what page-level classification
  would have cost, which removes most of split-then-classify's advantage. It is the right
  answer only when a class is genuinely not identifiable from its opening pages.
- **Raise `k` above 2** only for classes whose distinguishing content sits past
  the cover page — a bundle whose first page is a generic transmittal sheet, or
  two classes that share an opening page and differ later.

Cost is roughly linear in the pages sent. Measured on one 6-page section (Nova 2
Lite, section classification input tokens only): `first` sent 1 page for 1,317
input tokens, `first_k` with `k: 2` sent 2 pages for 2,777, and `all` sent 6 for
6,599.

⚠️ `pages` and `k` are **section classification** settings and cannot change the boundaries —
if your sections are wrong, this is not the axis to tune.

Four things worth knowing:

- **Each call names its own model.** That is most of the point: splitting
  may want a capable multimodal model looking at a whole packet, while
  classifying a clean segment is often a much easier problem a cheaper model
  answers just as well. A custom or fine-tuned classification model
  (`CustomClassificationModelARN`, or *Create Config Profile* on a
  fine-tuning job) is written to section classification.
- **The halves are metered separately**, as `Splitting/...` and
  `SectionClassification/...` in the cost table and the reporting database,
  while the combined strategy keeps `Classification/...`. That split is what makes "is this
  actually cheaper on my documents?" answerable from the cost table rather than
  from arithmetic.
- **A document-name regex match skips section classification entirely.** The
  name already asserts the class, so a name-matched 40-page packet costs its
  splitting calls and no classification calls at all.
- **A declared document shape skips splitting entirely.** Under
  `document_shape.sectionSplitting: disabled` the whole document is one segment, and
  under `page` every page is one, so no splitting call is made.

A segment whose section classification call fails is labelled `unclassified`:
its section and its pages all read `unclassified`, the failure is in the
document's errors, and the section carries a `classification_failed` processing
issue in the Sections panel. When the failure is Amazon Bedrock's content filter
withholding the reply, the section is labelled and flagged the same way but the
block is not in the document's errors, so the document completes. Its boundaries are still good, and a real class
guessed in its place would propagate into extraction as though it had been
decided. A segment whose answer was outside the vocabulary after every retry gets
the configured `fallback_class` instead, as on the page-level path, and its section
carries a `classification_invalid_class_fallback` warning. Extraction treats `unclassified` as classification having determined no
class, rather than as a class missing from the configuration.

`splitting.method` ships with one value, `llm`. `section_classification.method`
also takes `decision_model` ([Decision models](decision-models.md)) and
`embeddings` (below). A boundary-detection model and external classifier endpoints
(SageMaker, a Bedrock custom model, or a Lambda adapter in front of anything else)
are described in
[issue #1329](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1329);
each needs measurement on real documents before its defaults can be set honestly.
`splitting.boundary_model` is declared so adding that method later needs no
configuration migration, and is ignored until the method exists.

### Section classification by embeddings

`section_classification.method: embeddings` labels a section by comparing its page
images with reference images or descriptions of each class, using a Bedrock
multimodal embeddings model, and sends every section it is not sure of to the
`llm` settings of section classification. It is off by default, applies only to
`strategy: split_then_classify` (the combined call decides boundaries and classes
together, so there is no separate labelling step to replace), and is never used
without the LLM fallback.

The embeddings this method computes are used only to label the section and are not
kept. To store an embedding of every classified section, whatever the strategy and
method, so the Analytics agent can search them, see
[Section Search](section-search.md) (`classification.section_vectors`).

```yaml
classification:
  strategy: split_then_classify
  split_then_classify:
    section_classification:
      method: embeddings
      pages: first_k               # the pages embedded, averaged into one vector
      k: "2"
      embeddings:
        model: ""                  # empty: Cohere Embed v4 for the stack's Region
        # model: LambdaHook          # or send each embedding request to a hook:
        # model_lambda_hook_arn: arn:aws:lambda:...:function:GENAIIDP-...
        references: examples       # examples | descriptions
        min_similarity: 0.0
        temperature: 0.034
        max_image_dimension: 512
      low_confidence:
        min_confidence: 0.97       # the measured starting value, see below
        on_low_confidence: llm     # required with method: embeddings
      llm: {...}                   # labels every section below the thresholds
```

With `model: LambdaHook`, each embedding request goes to the function in
`model_lambda_hook_arn` as an `embed` request instead of to Bedrock; see
[Embedding requests](lambda-hook-inference.md#embedding-requests).

**How a section is labelled.** The pages `pages` and `k` select are downscaled to
`max_image_dimension` pixels on the longer side, embedded, and averaged into one
vector. Each class has reference vectors: with `references: examples`, the images
of its few-shot examples (`x-aws-idp-examples` entries with an
`x-aws-idp-image-path`, read the way [few-shot examples](few-shot-examples.md) are);
with `references: descriptions`, its name and description embedded as text. A
class's similarity is the cosine similarity of its best-matching reference. A
softmax at `temperature` turns the similarities into a probability per class, so
the top probability reflects both how similar the section is to the best class
and how far ahead of the runner-up that class is. That probability is the
section's confidence and the distribution is its class candidates, in the same
shape the LLM writes, so HITL, the Sections panel and extraction need nothing new.

**When the LLM labels it instead.** A section whose best similarity is below
`min_similarity`, whose probability is below `low_confidence.min_confidence`, or
none of whose pages has an image, is labelled by the `llm` settings exactly as
`method: llm` would have labelled it. The configuration is refused unless
`on_low_confidence` is `llm` and at least one of the two thresholds is above 0,
because an embedding always has a nearest class, including for a page of no
configured class. Each page's classification reason says which path labelled
its section: it starts `Embeddings (<model>): <class> (similarity ..., margin ...,
probability ...)`, and ends `..., so labeled by the LLM: <the LLM's reason>` when
the LLM did.

With `references: examples`, a class with no example image has no reference: the
embeddings never choose it, and its sections are labelled correctly only when they
fall below a threshold and reach the LLM. Fewer than two classes with references
fails every section with a message naming the cause. A failed embedding call fails
its section, as a failed LLM call does; a throttle the client's retries could not
absorb retries the classification step. Neither is converted into an LLM call.

**Cost.** Embedding calls are metered under
`SectionClassification/bedrock/<model>`, beside the LLM's own key, with the
input-token count Bedrock reports. Cohere Embed v4 counts an image by its pixels,
about 196 pixels per token: 996 tokens for a page at 512 pixels, 4,069 at 1024 and
10,647 at 150 DPI unscaled (one US Letter page, measured). Reference vectors are
cached for the life of the Lambda container, so a warm container embeds each
example image once; the first document after a cold start pays for all of them.
`config_library/pricing.yaml` prices Cohere Embed v4 at $0.12 per million input
tokens, the InputTokenCount rate in the AWS price list for `us-east-1`, with one
row per Region profile the default resolves to (`us.`, `eu.` and
`global.cohere.embed-v4:0`). Text and image calls are priced at that one rate: an
image is billed as input tokens by its pixel count, and Bedrock reports those
tokens in the same count. The price list also lists a second, lower Embed v4
usage type ("Units", $0.00000002 per unit) and does not say how it relates to
these calls, so your bill may be lower than the reported cost. The higher rate is
shipped so that the report does not understate spend. The `eu.` and `global.` rows
carry the `us-east-1` rate. To use your own rate, override the rows in the
Pricing editor.

#### What the benchmark measured

One benchmark run (2026-11-20, 171 test sections of the RVL-CDIP-N documents behind
the DocSplit test set, Nova 2 Lite as the LLM) found that the hybrid at
`min_confidence: 0.97` matched `method: llm`'s label accuracy (0.947) while still
sending 75% of sections to the LLM, that embeddings alone reached 0.661 to 0.743,
and that whether the method saves money depends on how Cohere Embed v4 image calls
are billed. The temperature and threshold were fitted for Cohere Embed v4 with
example images at 512 px; refit both when the model, the image size, the references
or the classes change. The corpus, the split, every row of the results, the
confidence intervals and the command for measuring your own corpus are in the
[embeddings section-labelling study](./benchmarking/studies/embedding-section-labelling.md).

Storing per-document embeddings and searching them from agents is not part of this
method; it keeps nothing after a section is labelled.

### Telling a wrong boundary from a wrong label

`split_accuracy_without_order` requires a predicted section to match on **both**
its page set and its class, so a wrong boundary and a wrong label are reported
as the same failure — and those two call for different fixes. The evaluation
report now also carries the two halves:

| Metric | Means |
|---|---|
| `boundary_accuracy` | Ground-truth sections whose exact page set a predicted section matched, ignoring class |
| `label_accuracy` | Of those, the fraction whose class also matched |

The decomposition is exact: `split_accuracy_without_order =
boundary_accuracy × label_accuracy`. `label_accuracy` is reported as *not
scored* rather than `0.0` when no section's boundaries matched — "we never got
far enough to judge the labels" is a different fact from "every label was
wrong", and that is the pair of readings the split exists to keep apart. Both
are computed for the combined strategy too.

## Customizing Classification in Pipeline Mode

### Configuration Settings

#### Page Limit Configuration

For a document you know is a single section, classify only its first pages:

```yaml
classification:
  document_shape:
    sectionSplitting: disabled          # one section per document
    maxPagesForClassification: "3"      # Default "ALL": classify every page
```

When set to a number, only the first N pages are classified, and their majority
class is applied to every page in the document as one section.

When no classification call is sent page images, a page whose OCR text is blank
(a blank cover sheet or separator) does not count toward N: classification starts
at page 1 and continues until it has classified N pages that have text. The blank
pages it passes are treated as they are with no limit: at page granularity they are
given the document's class and named in a `classification_page_no_content`
warning, and a packet call sees them beside the other pages. A document with no
text on any page is labelled `unclassified` throughout, and the warning names every
page. With images on, a page without text still has an image to classify, so the
first N pages are classified whatever their text. On a mostly blank document the
limit therefore does not cap how many pages are read: a packet call includes every
page up to the Nth page with text, and at page granularity each blank page is
labelled without a model call. The limit applies only
with `sectionSplitting: disabled`; with boundary detection on it is ignored, with
a warning in the classification log, because a limit would collapse only documents
longer than N while sectioning shorter ones normally.

⚠️ **Quote the value, or write it as a bare number.** `maxPagesForClassification:
true` is not a page count: an unquoted YAML boolean is reported and the document is
classified in full. `ALL` and `0` both mean "every page".

### Prompt Components

You can customize classification behavior through the prompts of each call. The
examples below are written for the combined page call
(`classification.combined.page`); the packet call, the splitting call and section
classification have the same two prompts in their own blocks.

Each default classification prompt starts with a `{# ... #}` comment stating its
contract: the output it must ask for, the placeholders it can use and where
`<<CACHEPOINT>>` goes. Comments are removed before a prompt is sent; see
[Comments in a prompt](configuration.md#comments-in-a-prompt).

### Default prompts

Each default classification prompt is its own plain-text file, named by its key
path under `classification`. The file is the text the stack sends when your
configuration does not set that prompt (less its `{# ... #}` comments), and the
configuration editor's help text for each prompt field links to the same file.

| Prompt | Default |
|---|---|
| Combined call, page granularity: system prompt | [`combined.page.system_prompt.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/combined.page.system_prompt.txt) |
| Combined call, page granularity: task prompt | [`combined.page.task_prompt.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/combined.page.task_prompt.txt) |
| Combined call, packet granularity: system prompt | [`combined.packet.system_prompt.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/combined.packet.system_prompt.txt) |
| Combined call, packet granularity: task prompt | [`combined.packet.task_prompt.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/combined.packet.task_prompt.txt) |
| Combined call: confidence block, `topk` mode, page granularity | [`combined.llm.confidence.task_prompt_topk.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/combined.llm.confidence.task_prompt_topk.txt) |
| Combined call: confidence block, `verbalized` mode, page granularity | [`combined.llm.confidence.task_prompt_verbalized.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/combined.llm.confidence.task_prompt_verbalized.txt) |
| Combined call: confidence block, `topk` mode, packet granularity | [`combined.llm.confidence.task_prompt_topk_packet.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/combined.llm.confidence.task_prompt_topk_packet.txt) |
| Combined call: confidence block, `verbalized` mode, packet granularity | [`combined.llm.confidence.task_prompt_verbalized_packet.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/combined.llm.confidence.task_prompt_verbalized_packet.txt) |
| Splitting call, page granularity: system prompt | [`split_then_classify.splitting.llm.page.system_prompt.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/split_then_classify.splitting.llm.page.system_prompt.txt) |
| Splitting call, page granularity: task prompt | [`split_then_classify.splitting.llm.page.task_prompt.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/split_then_classify.splitting.llm.page.task_prompt.txt) |
| Splitting call, packet granularity: system prompt | [`split_then_classify.splitting.llm.packet.system_prompt.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/split_then_classify.splitting.llm.packet.system_prompt.txt) |
| Splitting call, packet granularity: task prompt | [`split_then_classify.splitting.llm.packet.task_prompt.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/split_then_classify.splitting.llm.packet.task_prompt.txt) |
| Section classification: system prompt | [`split_then_classify.section_classification.llm.system_prompt.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/split_then_classify.section_classification.llm.system_prompt.txt) |
| Section classification: task prompt | [`split_then_classify.section_classification.llm.task_prompt.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/split_then_classify.section_classification.llm.task_prompt.txt) |
| Section classification: confidence block, `topk` mode | [`split_then_classify.section_classification.llm.confidence.task_prompt_topk.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/split_then_classify.section_classification.llm.confidence.task_prompt_topk.txt) |
| Section classification: confidence block, `verbalized` mode | [`split_then_classify.section_classification.llm.confidence.task_prompt_verbalized.txt`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/prompts/classification/split_then_classify.section_classification.llm.confidence.task_prompt_verbalized.txt) |

The classification defaults (`base-classification.yaml`) reference these files
rather than holding the text, and the reference is resolved when the defaults are
loaded, so a stored, downloaded or exported configuration carries the prompt text
itself. How the reference works is described in the
[system defaults README](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/config/system_defaults/README.md#default-prompts-in-their-own-files).

### System Prompts

Define overall model behavior and constraints:

```yaml
classification:
  combined:
    page:
      system_prompt: |
        You are an expert document classifier specializing in financial and business documents.
        Your task is to analyze document images and classify them into predefined categories.
        Focus on visual layout, textual content, and common patterns found in each document type.
        When in doubt, analyze the most prominent features like headers, logos, and form fields.
```

### Task Prompts

Specify classification instructions and formatting. A page prompt must ask for
the boundary verdict as well as the class, because `document_boundary` is the
signal `document_shape.sectionSplitting: llm_determined` — the default — groups pages
into sections with. A prompt that returns only a class name leaves every page
looking like the start of a new section:

```yaml
classification:
  combined:
    page:
      task_prompt: |
        Analyze the following document page and classify it into one of these categories:
        {CLASS_NAMES_AND_DESCRIPTIONS}

        Also say whether this page is the FIRST page of a document ("start") or a
        later page of a document that began earlier ("continue").

        <output-format> {
          "classification_reason": "the evidence for this class and this boundary verdict",
          "class": "exact_document_type_from_list",
          "document_boundary": "start or continue"
        } </output-format>

        <<CACHEPOINT>>

        <document-ocr-data> {DOCUMENT_TEXT} </document-ocr-data>
        <document-image> {DOCUMENT_IMAGE} </document-image>
```

⚠️ **Three things a hand-written classification prompt has to carry, none of
which produces an error if it is missing.**

- **The output shape the active call's parser reads.** A page call is parsed for
  `class` and `document_boundary`; a packet call is parsed for a `segments` array
  of `ordinal_start_page`/`ordinal_end_page`/`type`. Asking for the wrong one
  fails the parse rather than the validation. The shipped
  [default prompts](#default-prompts) are the reference for both shapes, and the
  split-then-classify splitting prompts drop `class`/`type` entirely because that
  call assigns no class.
- **Both `{DOCUMENT_TEXT}` and `{DOCUMENT_IMAGE}`, unless you mean to drop one.**
  An unset `modality.text` or `modality.images` is **inferred from this call's
  task prompt**, so deleting `{DOCUMENT_IMAGE}` turns images off for the call
  silently. That is the documented way to make a call text-only — it is only a
  problem when it was not intended.
- **The boundary rules themselves, if you are relying on boundary detection.**
  The shipped prompt's `<boundary-detection-rules>` block is what makes a
  repeated table heading read as a continuation page rather than a new section;
  a short prompt without it will split long tables.

The snippets further down this page are **fragments** that illustrate one setting
at a time — placeholder position, few-shot splicing, image sizing — and are not
complete prompts. Start from the shipped prompt and change what you need.

### Class Descriptions

Classes live in the top-level `classes:` list, not under `classification:`. Each
entry is a JSON Schema object whose `x-aws-idp-document-type` is the class name
the model must return and whose `description` is what
`{CLASS_NAMES_AND_DESCRIPTIONS}` renders into the prompt. Write a description
detailed enough to separate the class from its neighbours — it is the only thing
distinguishing them in the prompt:

```yaml
classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: invoice
    x-aws-idp-document-type: invoice
    type: object
    description: "A commercial document issued by a seller to a buyer, related to a sale transaction and indicating the products, quantities, and agreed prices for products or services."
    properties: {}
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: receipt
    x-aws-idp-document-type: receipt
    type: object
    description: "A document acknowledging that something of value has been received, often as proof of payment."
    properties: {}
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: bank_statement
    x-aws-idp-document-type: bank_statement
    type: object
    description: "A document issued by a bank showing transactions and balances for a specific account over a defined period."
    properties: {}
```

The `properties` of each class are the extraction schema for sections of that
class; [Few Shot Example Configuration](#few-shot-example-configuration) below
shows a fully populated entry.

## Using CachePoint for Classification

The `<<CACHEPOINT>>` delimiter marks the end of the prompt prefix that Amazon Bedrock prompt caching may cache. Only that prefix is cached; model responses are never reused. A cache entry expires five minutes after the start of the request that wrote it, and each read restarts that timer ([prompt caching study §3](./benchmarking/studies/prompt-caching.md#3-the-cache-write-premium-on-a-document-processed-once)). No benchmark in this repository has measured caching's effect on latency.

Few-shot examples make the cacheable prefix larger. The `<<CACHEPOINT>>` delimiter in prompt templates separates:

- **Static portion** (before CACHEPOINT): Class definitions, few-shot examples, instructions
- **Dynamic portion** (after CACHEPOINT): The specific document being processed

This approach allows the static portion to be cached and reused across multiple document processing requests, while only the dynamic portion varies per document. On Claude models a cached prefix read again within five minutes is billed at a tenth of the input price (a twentieth on Claude Sonnet 5.5, Opus 5.5, Sonnet 5.6 and Opus 5.6), but a prefix below the model's minimum is never cached, and a prefix written and not read again costs about 25% more than an uncached one ([prompt caching study](./benchmarking/studies/prompt-caching.md)).

Example task prompt with CachePoint for few-shot examples:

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

## Document Classes

### Standard Document Classes

The solution includes standard document classes based on the RVL-CDIP dataset:

- `letter`: Formal written correspondence
- `form`: Structured documents with fields
- `email`: Digital messages with headers
- `handwritten`: Documents with handwritten content
- `advertisement`: Marketing materials
- `scientific_report`: Research documents
- `scientific_publication`: Academic papers
- `specification`: Technical specifications
- `file_folder`: Organizational documents
- `news_article`: Journalistic content
- `budget`: Financial planning documents
- `invoice`: Commercial billing documents
- `presentation`: Slide-based documents
- `questionnaire`: Survey forms
- `resume`: Employment documents
- `memo`: Internal communications

### Custom Document Classes

You can define custom document classes through the Web UI configuration:

1. Navigate to the Configuration section
2. Select the Document Classes tab
3. Click "Add New Class"
4. Provide:
   - Class name (machine-readable identifier)
   - Display name (human-readable name)
   - Detailed description (to guide the classification model)
5. Save changes

## Image Placement with {DOCUMENT_IMAGE} Placeholder

Pipeline mode supports precise control over where document images are positioned within your classification prompts using the `{DOCUMENT_IMAGE}` placeholder. The placeholder also decides whether images are sent at all: the shipped `modality.images` is empty, and an empty value is inferred from the call's task prompt, so a prompt without `{DOCUMENT_IMAGE}` sends no image.

### How {DOCUMENT_IMAGE} Works

**Without Placeholder (Text Only):**
```yaml
classification:
  combined:
    page:
      task_prompt: |
        Analyze this document:
    
        {DOCUMENT_TEXT}
    
        Classify it as one of: {CLASS_NAMES_AND_DESCRIPTIONS}
```
No image is sent: with `modality.images` unset, the missing placeholder makes this
call text-only. Setting `modality.images: true` on the call sends images anyway, by
appending a `<document-image>{DOCUMENT_IMAGE}</document-image>` element to the end of
the prompt (logged at INFO, since it is a prompt you did not write).

**With Placeholder (Controlled Placement):**
```yaml
classification:
  combined:
    page:
      task_prompt: |
        Analyze this document:
    
        {DOCUMENT_IMAGE}
    
        Text content: {DOCUMENT_TEXT}
    
        Classify it as one of: {CLASS_NAMES_AND_DESCRIPTIONS}
```
Images are inserted exactly where `{DOCUMENT_IMAGE}` appears in the prompt.

Use the placeholder once. A classification prompt that contains it more than once
(counting both sides of `{FEW_SHOT_EXAMPLES}`) is refused: every page or packet
call fails with `found N occurrences, but exactly 1 is required`, and
`idp-cli config-validate` reports the prompt before it is used. This applies to the
page, context-pages and packet prompts and to both calls of split-then-classify; a
repeat in the section-classification prompt fails the document before any section
is labelled, except under `method: decision_model` with an `on_low_confidence` other
than `llm`, where that prompt is never sent (`method: embeddings` always sends it,
because it requires `on_low_confidence: llm`). `modality.images: false` removes every `{DOCUMENT_IMAGE}` from the prompt (a
`<document-image>` element that held only the placeholder goes with it), so nothing
is refused and no image is sent. A placeholder written inside the class-confidence
block (`confidence.task_prompt_topk`, `task_prompt_verbalized` and their packet
variants) counts too, because the block is added to the prompt before the count, and
after the modality removal, so the removal does not reach it.

### Usage Examples

**Image Before Text Analysis:**
```yaml
task_prompt: |
  Look at this document image first:
  
  {DOCUMENT_IMAGE}
  
  Now read the extracted text:
  {DOCUMENT_TEXT}
  
  Based on both the visual layout and text content, classify this document as one of:
  {CLASS_NAMES_AND_DESCRIPTIONS}
```

**Image in the Middle for Context:**
```yaml
task_prompt: |
  You are classifying business documents. Here are the possible types:
  {CLASS_NAMES_AND_DESCRIPTIONS}
  
  Examine this document image:
  {DOCUMENT_IMAGE}
  
  Additional text content extracted from the document:
  {DOCUMENT_TEXT}
  
  Classification:
```

### Integration with Few-Shot Examples

The `{DOCUMENT_IMAGE}` placeholder works seamlessly with few-shot examples:

```yaml
classification:
  combined:
    page:
      task_prompt: |
        Here are examples of each document type:
        {FEW_SHOT_EXAMPLES}
    
        Now classify this new document:
        {DOCUMENT_IMAGE}
    
        Text: {DOCUMENT_TEXT}
    
        Classification: {CLASS_NAMES_AND_DESCRIPTIONS}
```

### Benefits

- **🎯 Contextual Placement**: Position images where they provide maximum context
- **📱 Better Multimodal Understanding**: Help models correlate visual and textual information
- **🔄 Flexible Prompt Design**: Create prompts that flow naturally between different content types
- **⚡ Improved Performance**: Strategic image placement can improve classification accuracy
- **🔒 Modality follows the prompt**: A prompt without the placeholder is text-only unless `modality.images` is set to `true`

### Multi-Page Documents

For documents with multiple pages, the system provides comprehensive image support:

- **No cap on page count**: a document may have any number of pages. What *is*
  bounded is how many images one request carries: above 20 image blocks in a
  single Bedrock request every image in it is downscaled to 2,000 px, which is
  why `packet.window_pages` ships at 20. A single image also fails outright
  above 3.75 MiB stored or 8,000 px on a side
- **Info Logging**: System logs image counts for monitoring and debugging purposes
- **Automatic Pagination**: Images are processed in page order for all pages

## Optional `{CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS}` Placeholder

Pipeline-mode classification prompts support an **optional** placeholder that
expands to each class's name, description, **and the names of the schema
attributes (extraction fields)** declared for that class. This gives the
classifier richer disambiguation signal — particularly useful when two
document types have similar names or descriptions but very different
extraction schemas (e.g. `appraisal_report` vs `inspection_report`).

The placeholder is fully **opt-in**:

- The default classification prompts in `config_library/` continue to use
  only `{CLASS_NAMES_AND_DESCRIPTIONS}`. **Token usage and cost are
  unchanged** for users who don't reference the new placeholder.
- Power users with schema-rich domains (lending, healthcare, insurance)
  can drop `{CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS}` into a custom
  `task_prompt` to give the model the extra signal.

> ⚠️ **In a split-then-classify *splitting* prompt this placeholder renders empty**,
> as `{CLASS_NAMES_AND_DESCRIPTIONS}` and `{FEW_SHOT_EXAMPLES}` do: it carries
> the class names, their descriptions *and* their attributes, which is more
> vocabulary than the plain listing rather than less, and a splitting call that
> carries none of it is the saving split-then-classify exists for. A splitting
> template referencing it gets nothing rather than an error;
> `boundary_hints: class_names` is the supported way to put class **names**
> into that call. See
> [which placeholders a stage is allowed to render](../lib/idp_common_pkg/idp_common/classification/README.md#which-placeholders-a-stage-is-allowed-to-render).

### Rendered output (page-level classification)

At page granularity the placeholder renders as one XML block per class:

```xml
<class name="appraisal_report">
  <description>Real estate valuation report</description>
  <attributes>property_address, appraised_value, effective_date, appraiser_name, comparable_sales.address, comparable_sales.sale_price</attributes>
</class>
<class name="inspection_report">
  <description>Property condition inspection report</description>
  <attributes>property_address, inspection_date, inspector_name, findings</attributes>
</class>
```

### Rendered output (packet granularity)

At packet granularity the same placeholder renders as a markdown table — matching the format of the
existing `{CLASS_NAMES_AND_DESCRIPTIONS}` table:

```markdown
| type | description | attributes |
| --- | --- | --- |
| appraisal_report | Real estate valuation report | property_address, appraised_value, effective_date, ... |
| inspection_report | Property condition inspection report | property_address, inspection_date, inspector_name, findings |
```

### Example: Custom prompt using the new placeholder

```yaml
classification:
  combined:
    page:
      task_prompt: |
        Classify the following document page into one of these document types.

        Use the schema attribute names listed for each class as a strong
        disambiguation signal — if the page text mentions field names that
        match a class's attributes, prefer that class.

        {CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS}

        Document text:
        <document-text>
        {DOCUMENT_TEXT}
        </document-text>

        Respond with JSON: {"class": "...", "document_boundary": "start|continue"}
```

### Schema-walking rules

- Flat scalar properties surface by their property name
  (e.g. `appraised_value`).
- Nested `object` properties are flattened to dotted paths
  (e.g. `borrower.address.zip`).
- Arrays of objects are unwrapped — each item-property is rendered as
  `parent.child` (no `[]` indexing).
- Arrays of scalars (or arrays without item properties) surface by their
  parent name only.
- Subschemas declared as a local `$ref` into the class's `$defs` — which
  is what the Web UI's schema editor emits for every group and list-item
  shape — are dereferenced first, so a `$ref` group renders exactly like
  an equivalent inline group (`Signatures.Signature-of-taxpayer1`, not a
  bare `Signatures`). `$ref` chains are followed; a `$ref` that cannot be
  resolved (dangling or remote) surfaces by its property name only rather
  than failing the classification. A **recursive** definition is walked
  normally and only stops where it re-enters itself — a `Node` with a
  `child: {"$ref": "#/$defs/Node"}` member yields `root.label`, `root.child`
  and `root.kids`, with `child`/`kids` as leaves.
- Very deeply nested schemas are truncated. Because a `$defs` definition may
  be referenced from many sibling branches, dereferencing can expand a small
  schema into a very large attribute list, so the walk stops at 500 names and
  logs a warning. Prefer flatter schemas if you hit it.
- Classes that have no JSON Schema render
  `<attributes>(no schema)</attributes>` so the absence is obvious for
  debugging.

### Soft cap and token-cost guardrails

To prevent pathologically large schemas from bloating the classification
prompt, the rendered attribute list per class is **soft-capped at 50
field names** (`ClassificationService.MAX_ATTRIBUTES_PER_CLASS`). When a
class exceeds the cap, the rendered list is truncated and a
`...(+N more)` suffix is appended; a `WARNING` log line is emitted for
visibility.

If you have a class with hundreds of attributes, prefer:

1. Writing a richer class `description` that captures distinguishing
   characteristics, **or**
2. Adding [few-shot classification examples](#setting-up-few-shot-examples)
   for that class.

### Mixing with the legacy placeholder

You can use both placeholders in the same prompt — they're independent.
For example you could keep the compact `{CLASS_NAMES_AND_DESCRIPTIONS}`
list for an overview block and add `{CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS}`
in a "for ambiguous cases, consult the schema fields" sub-section.

## Setting Up Few Shot Examples

Classification supports few-shot example prompting at either granularity and under either strategy, which can significantly improve classification accuracy by providing concrete document examples. The `rvl-cdip-with-few-shot-examples` preset in `config_library/unified/` is a worked example; examples are defined on a class, so no preset is required to use them.

### Benefits of Few-Shot Examples

- **🎯 Improved Accuracy**: Models understand document patterns better through concrete examples
- **📏 Consistent Output**: Examples establish exact structure and formatting standards
- **🚫 Reduced Hallucination**: Examples reduce likelihood of made-up classifications
- **🔧 Domain Adaptation**: Examples help models understand domain-specific terminology
- **💰 Cost with Caching**: Prompt caching can lower the cost of the examples when its prefix is read again within five minutes, as it can be when documents with the same configuration are processed close together, and on Claude models raises it when the prefix is written and not read again ([Using CachePoint for Classification](#using-cachepoint-for-classification))

### Few Shot Example Configuration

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
    x-aws-idp-examples:
      - x-aws-idp-class-prompt: "This is an example of the class 'Letter'"
        name: "Letter1"
        x-aws-idp-image-path: "config_library/unified/your_config/example-images/letter1.jpg"
      - x-aws-idp-class-prompt: "This is an example of the class 'Letter'"
        name: "Letter2"
        x-aws-idp-image-path: "config_library/unified/your_config/example-images/letter2.png"
```

### Example Image Path Support

The `x-aws-idp-image-path` field supports multiple formats:

- **Single Image File**: `"config_library/unified/examples/letter1.jpg"`
- **Local Directory with Multiple Images**: `"config_library/unified/examples/letters/"`
- **S3 Prefix with Multiple Images**: `"s3://my-config-bucket/examples/letter/"`
- **Direct S3 Image URI**: `"s3://my-config-bucket/examples/letter1.jpg"`

For comprehensive details on configuring few-shot examples, including multimodal vs. text-only approaches, example management, and advanced features, refer to the [few-shot-examples.md](./few-shot-examples.md) documentation.

## Image Processing Configuration

The classification service supports configurable image dimensions for optimal performance and quality:

### Image dimensions default to the original resolution

An empty string, or an absent dimension, sends the image OCR produced at its own
resolution, which is what gives the best classification accuracy. That is the
shipped setting on all three calls:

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

A classification call's `image` block honours **only** `target_width` and
`target_height`. `dpi` and `preprocessing` are accepted by the same model, so
writing them produces no error and no warning, and they do nothing here —
rasterization DPI and binarization are OCR-stage decisions and belong under
`ocr.image`. Under `strategy: split_then_classify` the same block exists on each call at
`classification.split_then_classify.splitting.llm.image` and
`classification.split_then_classify.section_classification.llm.image`, and the splitting
one is the one worth shrinking first: a boundary decision needs layout, not
legible body text.

### Custom Image Dimensions

Configure specific dimensions when performance optimization is needed:

```yaml
# For high-accuracy classification with controlled dimensions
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

### Image Resizing Features

- **Original Resolution Preservation**: Empty strings preserve full document resolution for maximum accuracy
- **Aspect Ratio Preservation**: Images are resized proportionally without distortion when dimensions are specified
- **Smart Scaling**: Only downsizes images when necessary (scale factor < 1.0)
- **High-Quality Resampling**: Better visual quality after resizing
- **Performance Optimization**: Configurable dimensions allow balancing accuracy vs. speed

### Configuration Benefits

- **Maximum Classification Accuracy**: Empty strings preserve full document resolution for best results
- **Service-Specific Tuning**: Each service can use optimal image dimensions
- **Runtime Configuration**: No code changes needed to adjust image processing
- **Backward Compatibility**: Existing numeric values continue to work as before
- **Memory Optimization**: Configurable dimensions allow resource optimization
- **Better Resource Utilization**: Choose between accuracy (original resolution) and performance (smaller dimensions)

### Fixed dimensions

Empty strings preserve the original image resolution. To resize every page image
a call sends to a fixed size, set both dimensions on that call:

```yaml
classification:
  combined:
    llm:
      image:
        target_width: "951"
        target_height: "1268"
```

## JSON and YAML Output Support

The classification service supports both JSON and YAML output formats from LLM responses, with automatic format detection and parsing:

### Automatic Format Detection

The system automatically detects whether the LLM response is in JSON or YAML format:

```yaml
# JSON response (traditional)
classification:
  combined:
    page:
      task_prompt: |
        Classify this document and respond with JSON:
        {"class": "invoice", "confidence": 0.95}

# YAML response (more token-efficient)
classification:
  combined:
    page:
      task_prompt: |
        Classify this document and respond with YAML:
        class: invoice
        confidence: 0.95
```

### Token Efficiency Benefits

YAML usually needs fewer tokens than the equivalent JSON, though the saving has
not been measured here and depends on the shape of your data:

- No quotes required around keys
- More compact syntax for nested structures
- Natural support for multiline content

### Example Prompt Configurations

**JSON-focused prompt:**
```yaml
classification:
  combined:
    page:
      system_prompt: |
        You are a document classifier. Respond only with JSON format.
      task_prompt: |
        Classify this document and return a JSON object with the class name and confidence score.
```

**YAML-focused prompt:**
```yaml
classification:
  combined:
    page:
      system_prompt: |
        You are a document classifier. Respond only with YAML format.
      task_prompt: |
        Classify this document and return YAML with the class name and confidence score.
```

### Backward Compatibility

- All existing JSON-based prompts continue to work unchanged
- The system automatically detects and parses both formats
- No configuration changes required for existing deployments
- Intelligent fallback between formats if parsing fails

### Implementation Details

The classification service uses the new `extract_structured_data_from_text()` function which:

- Automatically detects JSON vs YAML format
- Provides robust parsing with multiple extraction strategies
- Handles malformed content gracefully
- Returns both parsed data and detected format for logging

## Classification Confidence

Classification can report **how confident it is in the class it chose**, per page
and per section. This is separate from the per-field confidence that extraction
produces (see [extraction-and-confidence.md](./extraction-and-confidence.md));
this one is about the *class*, not the extracted values.

> **Both `confidence` and `classification_reason` are read and persisted.** A
> prompt that asks for either — including a hand-written one — has the value
> stored on the page or section and surfaced in the Web UI, the document JSON and
> the reporting database. Releases before
> [#673](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/673)
> discarded them, so a prompt carrying them starts producing scores on upgrade.

### Where a score comes from

There is no separate confidence inference for classification: the value comes out
of the same response as the class. Each class-assigning call's `confidence.mode`
(`classification.combined.llm.confidence.mode`, and the same under
`split_then_classify.section_classification.llm`) composes the
instruction into the prompt for you — it is **on by default** — and a custom
prompt that asks for `confidence` or `candidates` itself is honoured either way,
because the response parser is not gated on the setting.

Editable in the Web UI under **Configuration → Classification → Class
confidence**, or in YAML:

```yaml
classification:
  combined:
    llm:
      confidence:
        mode: topk           # topk (default) | verbalized | off
        top_k_candidates: 3  # topk only
```

| Mode | What the model is asked for | Notes |
|------|-----------------------------|-------|
| `topk` (default) | ranked candidate classes with probabilities | Chosen over `verbalized` on published evidence (below); not compared with it in this repository. It answers "what else could this have been?" |
| `verbalized` | one self-reported 0-1 number | Asks for less output than `topk`. Published work finds a single self-reported number overconfident; not measured here. |
| `off` | nothing extra | Costs nothing at all. |

`topk` is the default for a published reason. Asking for a single number gets
~0.95 on everything; making the model enumerate and rank alternatives forces it
to distribute probability mass instead (Tian et al., *Just Ask for Calibration*,
EMNLP 2023 — the same reasoning behind extraction's `G1/P1` confidence path). It
produces exactly the "80 % W-2, 15 % 1099" shape, and the runner-ups are stored
and shown in the UI. This repository's
[classification confidence study](./benchmarking/studies/classification-confidence.md) compared `topk` with `off`
only; it did not run `verbalized`, so the two scoring modes have not been compared here.

**What it costs:** measured over 298 pages of a 13-class corpus, `topk` added
**+17 % to the classification step** — which is only ~3 % of total document cost
on the default model, so **~0.5 % of the bill**, inside normal run-to-run
variance. It changed classification accuracy by nothing consistent (+0.013 on
Nova 2 Lite, −0.007 on Haiku 4.5, opposite signs, single runs). Page-level
classification is one inference *per page*, so if you process very large packets
and want none of this, `off` costs exactly nothing. See the
[classification-confidence benchmark](./benchmarking/studies/classification-confidence.md).

A page is scored on the probability of the class **actually stored**, not simply
the highest probability in the list — those differ when the model's `class`
disagrees with its own ranking, and the top probability would then describe a
class the page was not given. Candidate classes outside your configured
vocabulary are dropped (they cannot be stored, so they cannot be reported), and
probabilities are rescaled only if they sum to **more** than 1.0; mass left
unassigned below 1.0 legitimately means "possibly some other class".

The instruction block is spliced in before the document content so it stays
inside the prompt-cache prefix, and it is skipped for a prompt that already
carries a `<class-confidence>` block. Both blocks are editable config
(`confidence.task_prompt_topk` / `task_prompt_verbalized`), like every other
prompt here. At combined packet granularity the per-segment variants,
`task_prompt_topk_packet` / `task_prompt_verbalized_packet`, are spliced instead,
because that call returns a segment list rather than one object per page.

### The output-format example names the key

When confidence is on, the JSON example in a shipped prompt's `<output-format>`
also shows the key the mode asks for. In `topk` mode that is `candidates`, and in
`verbalized` mode it is `confidence`. At packet granularity the key goes inside each
`segments` item, and otherwise in the top-level object. With `off` the example is
unchanged. The instruction block alone was not enough: the shipped prompts end by
asking for "the exact JSON format specified in <output-format>", and some models
follow the example literally. On a six-document packet at packet granularity in
`topk` mode, Claude Sonnet 5.5 returned no `candidates` on any segment in three runs
without the key in the example, and returned them on all six segments in three runs
with it.

An `<output-format>` block gets the key only when it is the system-default block
for that call, unchanged apart from whitespace. That holds wherever the prompt
comes from: the system default, a configuration preset, or your own custom prompt.
A block that differs from the default in any other way is left as written, and so
is the example in a prompt that carries its own `<class-confidence>` block. If you
want confidence from such a prompt, put the key in its example, as in the prompt
below.

When the call asked for a confidence and the reply gave none for some sections,
the document records one `classification_confidence_missing` warning that lists
them (see the issue table under [Pages Classification Could Not Classify](#pages-classification-could-not-classify)).

Writing it into your own prompt works too:

```yaml
classification:
  combined:
    page:
      task_prompt: |
        ...
        <output-format>
        {
          "classification_reason": "Evidence that led to this classification",
          "class": "exact_document_type_from_list",
          "confidence": <probability between 0.0 and 1.0>,
          "document_boundary": "start or continue"
        }
        </output-format>
```

The parse is tolerant: `0.95`, `"0.95"`, `95`, and `"95%"` all read as 0.95. A
string with a percent sign is always divided by 100, so `"0.9%"` reads as 0.009.
A value that is unparseable or out of range is ignored (the page is simply
unscored) rather than failing the classification.

BDA's matched-blueprint confidence is read the same way, except that a
percentage string is unscored rather than rescaled. An unscored blueprint is held
for review in both legacy HITL and review-queue mode.

⚠️ **Confidence multiplies output tokens per PAGE.** Page-level classification
runs one inference per page, so anything added to its output format is paid for
on every page of every document — unlike extraction's confidence, which is per
section. Reasoning text in particular is not free.

### Not scored vs. scored 1.0

An **absent** confidence means NOT SCORED, and it is stored as null, not as a
number. Nothing invents a value:

| Situation | Confidence |
|-----------|-----------|
| Model asked for a confidence and returned one | the model's value |
| Prompt asks for no confidence (`mode: off`, or a custom prompt that asks for none) | *not scored* |
| **Blueprint mode**, blueprint matched | BDA's **matched-blueprint confidence** — the blueprint is what determines the class, so this needs no prompt change and costs nothing extra |
| **Blueprint mode**, no blueprint match | *not scored* |
| Class came from a document-name regex, a single-class configuration, or a page-content regex | `1.0` — deterministic assertion, no model involved |
| Class was corrected by a human in the Web UI | `1.0` — the operator's assertion |
| Model returned an invalid class and the fallback was applied | *not scored* (the class is no longer the model's) |
| Pages beyond `maxPagesForClassification` | *not scored* (the class is extrapolated) |
| Under `sectionSplitting: disabled`, a page whose own verdict was not the winning class | *not scored* (the class it carries is the vote's, not its own) |
| SageMaker/UDOP backend | *not scored* (the endpoint returns no score) |
| Page classification errored | `0.0` |

⚠️ **The `disabled` row is the one that catches people out, because it makes a
whole section unscored from a single disagreeing page.** Under
`sectionSplitting: disabled` every page takes the voted class, and a page that
predicted something else keeps no confidence — combined with the minimum rule
below, one disagreement leaves the entire document's section unscored. A page that
produced no verdict of its own is different: it inherits its segment's class
*and* its confidence, so silence does not count as disagreement.

This distinction matters because the aggregated value reaches the reporting lake
as `section_confidence`: a fabricated `1.0` there would be indistinguishable
from a genuinely confident classification and would silently corrupt any
analysis of it.

### Section confidence is the lowest page confidence

A section's confidence is the **minimum** across its pages, and *not scored* if
any of its pages is unscored. A mean would hide the one page the classifier was
unsure about — which is the page a reviewer needs — and a section's class cannot
be more certain than its least certain page.

### Where it shows up

- **Web UI** — a **Class Confidence** column in the **Document Pages** table on the
  document detail page, beside `Class/Type` rather than inside it. It **sorts**,
  so you can put the least-confident pages first — which is how you find the ones
  worth a second look. The percentage is a link: click it for **"Why this
  class?"**, the model's own reasoning plus the ranked alternatives it considered
  with their probabilities. A page the model scored but did not explain shows the
  number as plain text; an unscored page shows `—`, never `0%`.

  The **Document Sections** table deliberately does not show a section's class
  confidence. It is an aggregate (the minimum across the section's pages) of
  numbers already listed per page in the table directly below, and two extra
  columns squeezed that table until its own headers wrapped. `Section.Confidence`
  is still on the API and still lands in the reporting lake as
  `section_confidence`. The **Low Confidence Fields** column there is a different
  measurement entirely — per-extracted-field confidence, not the class.

  The number is deliberately shown the same way at every value. There is no
  configured classification confidence threshold (unlike extraction fields), so a
  green/amber/red band would assert a pass/fail the system has not defined — and
  on a classifier that answers ~0.95 for most pages it would paint a coarse flag
  as a calibrated traffic light.
- **API** — `Page.ClassConfidence`, `Page.ClassReason`, `Page.ClassCandidates`
  and `Section.Confidence` on `getDocument` and `getDocumentVersion`. The UI
  keeps these fresh by polling those queries; there is no document
  subscription. Named `ClassConfidence` on a page because
  `TextConfidenceUri` there is *OCR* confidence — a different measurement.

  On a very long document the reasons on the API can be shortened. The page list
  is stored on the document's tracking record, which DynamoDB limits to 400 KB, so
  a list too large for it is stored compressed; when even that does not fit in
  what the rest of the record leaves, each page's `ClassReason` is cut from the
  middle to fit and carries a `… [N bytes elided] …` marker in its text. Every
  page's class, confidence, boundary and locations are kept in full. Extraction
  adds to each section on the record after the page list was stored, so the
  reasons can also be shortened later in processing, when a write would
  otherwise not fit; the record is then written with the list stored smaller.
  See the
  [developer reference](../lib/idp_common_pkg/idp_common/dynamodb/README.md)
  for how room is made.

  How many pages that takes depends on how much the model writes per page, how
  well that text compresses and how many sections the document has, since the
  section list shares the record. In offline measurements on documents with one
  section, shortening began between about 550 and 950 pages with 700-byte reasons,
  and between about 1,100 and 1,850 pages with 300-byte reasons; the lower figure
  of each pair is for varied English prose and the higher for repetitive text.
  Real model reasons were not measured.

  The document JSON the workflow writes keeps the full reasons
  (`pages.<id>.classification_reason`). Reprocessing and sending a document back
  for reprocessing rebuild the document from its tracking record, so a run that
  starts that way without classifying again can write the shortened reasons into
  the document JSON as well.
- **Reporting / analytics** — the existing `section_confidence` column, which
  now carries a real value when one exists and null when it does not.
- **Document JSON** — `pages.<id>.confidence`, `pages.<id>.classification_reason`
  and `sections[].confidence`, each omitted when absent.

### Calibration: measure it before you act on it

A single self-reported confidence is usually poorly calibrated — models asked
"how sure are you?" answer ~0.95 almost everywhere, which is worse than no score
because it invites automated escalation on noise. Smaller models are the most
overconfident, and the default classification model is a small one. That is why
the shipped mode is `topk` rather than `verbalized`: ranking alternatives against
each other is meant to make the number carry information where a single
self-reported figure mostly does not. That is the published reasoning above; the
comparison with `verbalized` has not been run in this repository. `off` is for a deployment that will not act
on the score — it is the only setting that saves the output tokens.

**What has been measured is how informative the `topk` score is.** On 298 pages of a deliberately confusable
13-class corpus, in `topk` mode ([full study](./benchmarking/studies/classification-confidence.md)):

| | Nova 2 Lite (default) | Claude Haiku 4.5 |
|---|---|---|
| Page classification accuracy | 0.846 | 0.852 |
| Calibration separation | +0.044 | **+0.207** |
| Mean confidence when **wrong** | 0.903 | 0.741 |
| Distinct confidence values emitted | **6** (90 % of pages at exactly 0.95) | 11 |
| Errors caught / pages reviewed at the best threshold | 43 % / 8 % | **73 % / 11 %** |
| Classification cost per page | $0.00090 | $0.00573 |

Equally accurate; not equally *informative*. Nova 2 Lite answered 0.95 for 90 % of
pages including half its own errors, so its score is a coarse triage flag at best.
Haiku 4.5's is actionable — and costs 6.4× more per page. Decide that trade
deliberately; do not assume the number is useful because it exists.

**You can measure this directly, and you should before wiring it to anything
automatic.** With ground truth available, the evaluation report's per-page
classification details now record the classifier's own confidence next to whether
the class was correct:

```json
{"page_index": 5, "ground_truth_class": "W2", "predicted_class": "Receipt",
 "correct": false, "predicted_confidence": 0.48}
```

The number that matters is the **separation**: mean confidence on correctly
classified pages minus mean confidence on incorrectly classified ones. A healthy
signal separates them clearly; near zero means the model is equally confident
when it is right and when it is wrong, and the score should not be used to route
work no matter how reasonable the individual values look. The benchmark harness
reports this as `class_calibration_separation` alongside `class_accuracy` and
`n_class_scored_pages`, and treats a drop of 0.03 as a regression.

Two cheap signals are already reliable and cost nothing extra:

- a page whose class came back **invalid** and needed a re-prompt (or fell back
  to `fallback_class`) — the classifier demonstrably struggled;
- a page classified as `unclassified` or a blank-page class.

## Regex-Based Classification for Performance Optimization

Pipeline mode supports optional regex-based classification that can provide significant performance improvements and cost savings by bypassing LLM calls when document patterns are recognized.

### Document Name Regex (All Pages Same Class)

When you want all pages of a document to be classified as the same class, you can use document name regex to instantly classify entire documents based on their filename or ID:

```yaml
classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: Payslip
    x-aws-idp-document-type: Payslip
    type: object
    description: "Employee wage statement showing earnings and deductions"
    x-aws-idp-document-name-regex: "(?i).*(payslip|paystub|salary|wage).*"
    properties:
      EmployeeName:
        type: string
        description: "Name of the employee"
```

**Benefits:**
- **Deterministic class**: every page of a matched document gets the matching class, and the model's own class output is never used for it
- **No inference when no boundary decision is needed**: a single-page document, or any document under `sectionSplitting: disabled` or `page`, is classified without any model call and uses no tokens

**When document ID matches the pattern:**
- All pages are classified as the matching class
- Sections follow `sectionSplitting`: `disabled` creates one section over all pages, `page` creates one section per page, and `llm_determined` (the default) on a single-page document creates one section — in all three cases no backend call is made
- Under `llm_determined`, a **multi-page** document still calls the model, because the name says what the document is but not where each section starts. With the `combined` strategy the model supplies the boundaries and its class output is replaced by the matched class; with `split_then_classify` only the splitting call runs and section classification is skipped. Set `sectionSplitting: disabled` to keep multi-page matches at zero inference when one file is always one document
- Info logging confirms the regex match

### Page Content Regex (Page Granularity)

For multi-class configurations using the `combined` strategy at page granularity (`classification.combined.granularity: page`), you can use page content regex to classify individual pages based on text patterns:

```yaml
classification:
  combined:
    granularity: page

classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: Invoice
    x-aws-idp-document-type: Invoice
    type: object
    description: "Business invoice document"
    x-aws-idp-document-page-content-regex: "(?i)(invoice\\s+number|bill\\s+to|amount\\s+due)"
    properties:
      InvoiceNumber:
        type: string
        description: "Invoice number"
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: Payslip
    x-aws-idp-document-type: Payslip
    type: object
    description: "Employee wage statement"
    x-aws-idp-document-page-content-regex: "(?i)(gross\\s+pay|net\\s+pay|employee\\s+id)"
    properties:
      EmployeeName:
        type: string
        description: "Employee name"
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: Other
    x-aws-idp-document-type: Other
    type: object
    description: "Documents that don't match specific patterns"
    # No regex - will always use LLM
    properties: {}
```

**Benefits:**
- **Selective Performance Gains**: Pages matching patterns are classified instantly
- **Mixed Processing**: Some pages use regex, others fall back to LLM
- **Cost Optimization**: Reduced token usage proportional to regex matches
- **Maintained Accuracy**: LLM fallback ensures all pages are properly classified

**How it works:**
- Each page's text content is checked against all class regex patterns
- First matching pattern wins and classifies the page instantly
- Pages with no matches use standard LLM classification
- A matched page is recorded with a `continue` boundary, so under `sectionSplitting: llm_determined` it joins the preceding section whenever that section has the same class: consecutive pages of one class form a single section, whether each was matched by the regex or classified by the model
- The pattern is matched against the page text the OCR step wrote, with the `(HANDWRITING)` markers and the handwriting legend that `ocr.mark_handwriting` adds removed, so it matches the same whether that setting is on or off. The signature-detection note the `SIGNATURES` feature appends is not removed, so a pattern can still match it. The same applies to the `x-aws-idp-document-page-content-regex` of a [policy class](rule-validation.md#policy-classes) in rule validation and of a page type under `x-aws-idp-page-types` in [missing-page handling](missing-page-handling.md)

### Regex Pattern Best Practices

1. **Case-Insensitive Matching**: Always use `(?i)` flag
   ```regex
   (?i).*(invoice|bill).*  # Matches any case variation
   ```

2. **Flexible Whitespace**: Use `\\s+` for varying spaces/tabs
   ```regex
   (?i)(gross\\s+pay|net\\s+pay)  # Handles "gross pay", "gross  pay"
   ```

3. **Multiple Alternatives**: Use `|` for different terms
   ```regex
   (?i).*(payslip|paystub|salary|wage).*  # Any of these terms
   ```

4. **Balanced Specificity**: Specific enough to avoid false matches
   ```regex
   # Good: Specific to W2 forms
   (?i)(form\\s+w-?2|wage\\s+and\\s+tax|employer\\s+identification)
   
   # Too broad: Could match many documents
   (?i)(form|wage|tax)
   ```

### Performance Analysis

Use `notebooks/examples/step2_classification_with_regex.ipynb` to:
- Test regex patterns against your documents
- Compare processing speeds (regex vs LLM)
- Analyze cost savings through token usage reduction
- Validate classification accuracy
- Debug pattern matching behavior

### Error Handling

The regex system includes robust error handling:
- **Checked when saved**: saving a profile refuses a document name or page-content pattern that is longer than 1,000 characters or that Python's `re` module cannot compile (an unbalanced group, a repetition count above the engine's limit, groups nested too deeply), and the message names the class, policy class or page type that holds it. `idp-cli config-upload` checks a file the same way before it stores it, reading the target profile and the default profile from the stack so a pattern either already stores on the same entry is not reported. `idp-cli config-validate` has no stack, so it reports every pattern in the file that is too long or does not compile, including one a stored profile already holds. This applies to classes, [policy classes](rule-validation.md#policy-classes) and page types under `x-aws-idp-page-types`, and to the legacy spellings of these keys. A pattern is not refused when the profile being saved, the default profile, or the profile a Create profile copies already stores it on the same class, policy class or page type (matched by name) under the same key, because the web UI resends every entry on each save; so a profile saved before this check can still be edited. The same value on another entry is refused, and Save as default copies the source profile's patterns into the default profile as they are. The length limit bounds a pattern's size, not how long it takes to match. A configuration loaded at stack deployment (`CustomConfigPath`) or applied by an extension's preset is not checked this way. The length limit applies to an edit through the Configuration page, the API or `idp-cli`; the writers that store discovered or generated classes refuse only a pattern that does not compile, and classes discovery drops such a pattern from the class it writes, and logs it, rather than failing the run
- **Invalid stored patterns**: a pattern already stored that does not compile is ignored and logged as an error in the function's log, so only that class, policy class or page type is treated as having no pattern; the profile still loads and documents still process. A class without a usable pattern falls back to LLM classification
- **Comprehensive Logging**: Detailed logs for debugging pattern issues

### Configuration Examples

**Common Document Types:**
```yaml
classes:
  # W2 Tax Forms
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: W2
    x-aws-idp-document-type: W2
    type: object
    description: "W2 Tax Form"
    x-aws-idp-document-page-content-regex: "(?i)(form\\s+w-?2|wage\\s+and\\s+tax|social\\s+security)"
    properties: {}
    
  # Bank Statements  
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: Bank-Statement
    x-aws-idp-document-type: Bank-Statement
    type: object
    description: "Bank Statement"
    x-aws-idp-document-page-content-regex: "(?i)(account\\s+number|statement\\s+period|beginning\\s+balance)"
    properties: {}
    
  # Driver Licenses
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: US-drivers-licenses
    x-aws-idp-document-type: US-drivers-licenses
    type: object
    description: "US Driver's License"
    x-aws-idp-document-page-content-regex: "(?i)(driver\\s+license|state\\s+id|date\\s+of\\s+birth)"
    properties: {}
    
  # Invoices
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: Invoice
    x-aws-idp-document-type: Invoice
    type: object
    description: "Invoice"
    x-aws-idp-document-page-content-regex: "(?i)(invoice\\s+number|bill\\s+to|remit\\s+payment)"
    properties: {}
```

## Best Practices for Classification

1. **Provide Clear Class Descriptions**: Include distinctive features and common elements
2. **Use Few Shot Examples**: Include 2-3 diverse examples per class
3. **Choose the Right Granularity**: Use page granularity with sequence segmentation for packets, packet granularity for context-dependent documents; see [Choosing granularity, modality and strategy](#choosing-granularity-modality-and-strategy)
4. **Balance Class Coverage**: Ensure all expected document types have classes
5. **Monitor and Refine**: Use the evaluation framework to track classification accuracy
6. **Consider Visual Elements**: Describe visual layout and design patterns in class descriptions
7. **Test with Real Documents**: Validate classification against actual document samples
8. **Optimize Image Dimensions**: Configure appropriate image sizes based on document complexity and processing requirements
9. **Balance Quality vs Performance**: Higher resolution images provide better accuracy but consume more resources
10. **Consider Output Format**: Use YAML prompts for token efficiency, especially with complex nested responses
11. **Leverage Format Flexibility**: Take advantage of automatic format detection to optimize prompts for different use cases
12. **Understand Boundary Indicators**: Review the `document_boundary` metadata to understand how the document is being split into sections
13. **Handle Packets**: Use sequence segmentation when processing documents containing several sections of the same class
14. **Test Segmentation Logic**: Verify that sections are correctly separated by reviewing section boundaries in the results
15. **Consider Document Flow**: Ensure your document classes account for typical document structures (headers, body, footers)
16. **Leverage BIO-like Tagging**: Take advantage of the automatic boundary detection to eliminate manual packet splitting
17. **Use Regex for Known Patterns**: Add regex patterns for document types with predictable content or naming conventions
18. **Test Regex Thoroughly**: Validate regex patterns against diverse document samples before production use
19. **Balance Regex Specificity**: Make patterns specific enough to avoid false matches but flexible enough to catch variations
20. **Monitor Regex Performance**: Track how often regex patterns match vs fall back to LLM classification
