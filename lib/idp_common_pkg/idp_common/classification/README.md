Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Document Classification for IDP Accelerator

This module provides document classification capabilities for the IDP Accelerator project, allowing classification of documents based on their text and image content. It supports multiple classification backends including Bedrock LLMs and SageMaker UDOP models.

## Features

- Classification of documents using multiple backend options:
  - Amazon Bedrock LLMs
  - SageMaker UDOP models
- **Optional regex-based classification for enhanced performance**
  - Document name regex matching when all pages should be classified as the same class
  - Page content regex matching for the `combined` strategy at page granularity
- **Valid-class enforcement with re-prompt/retry** on every call that assigns a
  class — the combined call at page *and* packet granularity, and
  split-then-classify's section classification — rejects out-of-vocabulary predictions and re-prompts the model
  with the allowed classes
- Direct integration with the Document data model
- Support for both text and image content
- Concurrent processing of multiple pages
- Structured data models for results
- Grouping of pages into sections by classification
- Comprehensive error handling and retry mechanisms
- **DynamoDB caching for resilient page-level classification**
- **Sequence segmentation using BIO-like approach for section boundary detection**

## Configuration layout and how the service reads it

`ClassificationConfig` (config format 0.9) nests every setting inside the model
call that uses it:

| Block | Used when | Holds |
|---|---|---|
| `strategy` | always | `combined` \| `split_then_classify` |
| `fallback_class` | always | the one class assigned when no class can be decided; extraction reads it too |
| `combined` | `combined` | `granularity`, `page`, `packet`, `llm` (class-assigning model settings) |
| `split_then_classify.splitting` | `split_then_classify` | `method`, `llm` (`granularity`, `page`, `packet`, `boundary_hints`, model settings), `boundary_model` (declared, not implemented) |
| `split_then_classify.section_classification` | `split_then_classify` | `method`, `pages`, `k`, `llm` (prompts + class-assigning model settings), `embeddings`, `decision_model`, `low_confidence` |
| `section_vectors` | always (Pipeline mode) | `enabled`, `max_pages`, `max_image_dimension`: store an embedding of each final section for agent search, after classification and outside this service (the classification function calls `idp_common.section_vectors.store_after_classification`; see `idp_common/section_vectors/README.md`) |
| `document_shape` | always | `sectionSplitting`, `maxPagesForClassification` |

A model-settings block (`ClassificationModelSettings`) is the model, its
parameters, `modality` and `image`. The class-assigning variant
(`ClassificationClassAssigningSettings`) adds `validation` and `confidence`;
the splitting call uses the plain one because it returns no class.
`ClassificationConfig.page_input_call()` and `class_assigning_llm()` return the
blocks in force under the configured strategy.

The service resolves every read through a handful of methods, so the
strategy-dependent choice of block is made in one place:

- `_reader_stage()` — the stage whose call reads pages: the splitting call under
  `split_then_classify`, the combined call otherwise.
- `_call(stage)` — that stage's model-settings block. Model, parameters, modality,
  image size, validation and confidence are all read from it, so each call uses
  its own.
- `_page_input()` — the block holding `granularity`, `page` and `packet` for the
  page-reading call. `self.granularity` is resolved from it.
- `_document_shape()` — `sectionSplitting` and the page limit.

`_stage_prompt(stage, field)` resolves prompts. The combined call and the splitting
call read `page` or `packet` by their own granularity; section classification is not
granularity-dependent, because it is always one call about one segment's pages.
An empty prompt falls back to the shipped default for that block (read from
`system_defaults` by `_shipped_classification_defaults`), except the combined
page prompt, whose absence is refused with `No task_prompt found` as it always
was.

`modality` flags are tri-state. `None` — the default — means *infer from this
call's own task prompt placeholders*. Setting one explicitly rewrites that
prompt to match: `_apply_modality_to_prompt` removes every occurrence of the
placeholder, taking a wrapping element with it when that element held nothing else
(`strip_placeholder`), or appends a wrapped placeholder when the prompt has none.
Both directions are logged with the call's path.

Every call's task prompt is assembled by the module-level
`classification_task_prompt_as_sent`: the modality rewrite
(`apply_modality_to_prompt`), then the class-confidence splice
(`compose_class_confidence_prompt`). `validate_config` calls the same function, so
it counts `{DOCUMENT_IMAGE}` in the prompt the service sends, including one written
inside the confidence block.

`{DOCUMENT_IMAGE}` may appear at most once in a prompt. The three content builders
(`_build_content`, `_build_context_content`, `_build_packet_content`) refuse a
repeat with `DocumentImagePlaceholderError` before splitting on
`{FEW_SHOT_EXAMPLES}`, so one placeholder either side of the examples counts as
two. Section classification checks its prompt once, in `_classify_segments`,
before the per-segment calls, because a refusal inside one of them would be
recorded as that segment's failure and the document would carry on unclassified.
The rule is `check_document_image_placeholder` in
`idp_common/document_image_placeholder.py`, shared with extraction, the confidence
pass and `validate_config`.

A model that does not accept images refuses the request without naming the
setting that sent them, so `_invoke_bedrock_model` appends a sentence naming the
call's `modality.images` path, the image count and the model
(`_annotate_image_refusal`). It does so only for a request that carried images and
an error that reads as a capability refusal: an input overflow
(`is_input_token_overflow`) or an image rejection for size or count
(`is_image_request_rejection`) is a model that accepts images, so either one gets
no hint even when its message mentions images, vision or multimodal input.

The page limit (`document_shape.maxPagesForClassification`) is applied only when
`sectionSplitting` is `disabled`; with boundary detection on it is set to `ALL`
at construction, with a warning.

### Reading older configurations

`migrations/v08_to_v09.py` converts the flat keys of formats 0.8 and earlier on
every read, so the service reads the nested shape only. `ClassificationConfig`
runs the same conversion in a `before` validator, so a caller building it
directly from flat keys is converted too. Four rows of the conversion are what
keep behaviour exactly as it was:

- **Model parameters, modality and image settings are copied into every call.**
  The split-then-classify calls had no parameters of their own in 0.8 and always
  inherited the flat ones.
- **An empty stage model means inherit**, so it becomes the flat model; a stage
  model that was set is kept.
- **The packet window is copied into the splitting call too**, which read the shared
  window.
- **For a split-then-classify configuration the inferred modality is written onto
  the stage blocks** whenever the flat prompt it was inferred from is present,
  because each call now infers from its own prompt.

A page limit together with boundary detection is converted to
`sectionSplitting: disabled`, with a warning. In a hybrid of flat and nested keys
the flat key wins, because a hybrid only arises when a flat key is applied on top
of a nested configuration. The trigger is the presence of a flat key
(`FLAT_KEYS`), not the version stamp. The `v07_to_v08` hop before it converts
`classificationMethod` to `granularity` and copies a packet-shaped holistic
prompt into `packet`; it does not write `modality`, because an unset flag is
inferred from the prompt.

### Windowing and merging

`_packet_windows` splits a packet above the call's `packet.window_pages` with
`packet.overlap_pages` repeated between neighbours; `window_pages: 0` never
windows. `_merge_window_segments` projects each window's segments onto per-page
`(class, boundary)` verdicts and re-runs `_fold_page_verdicts_to_segments` — the
same fold page-level classification uses, so the two granularities cannot
disagree about how verdicts become segments. **The earlier window wins for an
overlapping page**: it is the one that saw the pages before them, which is what a
boundary decision mostly rests on. A single window is used directly rather than
folded, so the common case keeps the model's own segments (their scores and
candidates) — unless its segments overlap. They are put in page order, by first
page, because a reply may list documents in any order and sections are numbered
in segment order; the fold produces page order by construction, so without the
sort a packet that fits one window was numbered differently from the same packet
windowed, and evaluation pairs a section with the baseline's by `section_id`. The
tie-break under `sectionSplitting: disabled` (earliest segment) reads that order
too. **Within one call the segment reported first wins**, which is the
order the per-page claim already walks for a windowed packet, so a single call whose
segments share pages goes through the same claim and fold and every page lands in
exactly one segment (#1654). **A segment nested inside another of the same call
keeps the pages they share** (`_page_owners`, decided per page): of the segments
covering a page, any that strictly encloses another of them is set aside, and the
first reported of the rest keeps it. So a reply listing a whole-packet segment with
the documents inside it (1-6 then 2-6, 3-6, …, or 1-4 then 2-2, 3-3, 4-4) keeps
those documents rather than folding them into one section, wherever it listed them
(#2389), and segments that only share some pages, or cover the same pages, still
give a shared page to the one reported first unless that one also encloses another
segment covering the page. It is per page because no order of
whole segments gives both rules (1-5, 5-7, 4-5: the third must beat the first, the
first was reported before the second, the second before the third). Nesting is judged within one
call, never across windows. A segment that lost pages to another segment of the
**same call** opens a new document at the next page it keeps, so two same-class
documents that share a page stay two sections; a page lost to an **earlier window**
is the leading overlap, and the pages after it continue that window's document. The
fold carries no `candidates`, so a merged segment built entirely from one reported
segment gets that segment's list back, and one assembled from several gets none.

**No page the model was shown is dropped (#2037).** Nothing obliges a packet
call's ranges to cover every page it was shown, and the commonest omission is the
last page. After the merge, `_place_pages_no_segment_holds` joins each such page to
the segment of the page before it **in a call that was shown both**, or, when no
page precedes it in that call, to the segment of the page after it. The neighbour is
bounded to one call so that a page never joins a document across a window that
failed, or across a window junction with no overlap, where "the page before it" was
answered by a different call that never saw it. The earliest answering window
holding the page decides, as in the merge. A run of several missing pages goes the
same way as a whole. This covers the single-window return as well as the fold, and
the splitting call at packet granularity as well as the combined call, since both
go through `_packet_segments`. The joined pages are listed in the segment's
`filled_page_ids`, and once sections exist `_record_filled_page_issues` records a
`classification_page_assigned_to_neighbour` warning on each section that received
one, naming the pages. A page carries its segment's class and confidence like any
other page of it, which is the reading `_single_section_from_segments` gives a page
with no verdict of its own. Two cases are not placed, and one stage treats a
placed page differently:

- a page whose every window **failed**: no call decided anything about it, and the
  failure is already in `document.errors`;
- any page under **`sectionSplitting: disabled`**: the one section already holds
  every page, so nothing is lost, and placing them would only add them to the
  page-weighted vote for the document's class;
- section classification under split-then-classify: `labeling.pages: first` and
  `first_k` skip a segment's filled pages when choosing which pages to send, so a
  cover or separator sheet the splitting call left out does not decide the class
  (`all` still sends every page).

Re-asking the model about the missing pages is the alternative. It was not chosen
because it costs another call per occurrence and can return the same omission.

A window the model refuses as too long (`is_input_token_overflow`), or as carrying
too many images (`is_image_count_rejection`: the per-request image cap, and the
tighter dimension cap Bedrock applies only to many-image requests; the Claude
models word the cap two ways, "too many images and documents: 101 + 0 > 100" and,
on Haiku 4.5, "Too much media: 0 document pages + 101 images > 100", and both are
matched), is split in two
by `_split_overflowing_window` and both halves are retried, recursively, with up to
`overlap_pages` repeated at the junction; the halves are queued in page order so
the merge's "earlier window wins" still holds. A one-page window that does not fit
is reported like any other window failure, and `window_pages: 0` is never split,
because one call over the whole packet is what that setting asks for (#1676). The
repeated overlap is capped at about half the first half (and at least one page), so
each split shrinks the window by a fraction rather than by a page; a sub-window
already requested is not requested again; and the calls made for split windows stop
at twice the packet's page count, after which the remaining sub-windows are reported
as not classified. Any other image rejection — one image too large on its own —
is not split, because no smaller window fixes it. The count markers are matched as
`is_image_request_rejection` already records them: the many-image dimension wording
is Bedrock's recorded message, while the exact wording of a per-request image-count
refusal has not been measured against a live model, so a refusal worded otherwise
fails the window as before. A class-validation re-prompt that overflows keeps the answer
already received, with its metering, and assigns the fallback rather than splitting.

A combined packet call validates every segment's class like the page path does:
a reply naming an invalid class re-prompts the window up to
`validation.maxValidationRetries` times, and a segment still invalid afterwards is
given `fallback_class`.

A packet call's reply that is not JSON — combined, or the splitting call at packet
granularity — is re-prompted once on the same loop: the request is re-sent with a
line asking for the JSON only, whatever the validation settings. A reply that is JSON
but not an object holding a `segments` array (a bare array, a string, a number, an
object carrying other keys), or
whose every segment `_parse_model_segments` rejected (not an object, a required key
missing, unreadable, reversed or infinite ordinals, a `type` that is not a string, or no page of
the document covered), raises `UnusableSegments` and is re-prompted on the same budget, with a line naming
the required keys (no `type` for the splitting call) and the number of pages shown
(#2695). The budget is one re-prompt per window for either slip, so a second reply
that is not JSON, or whose segments are all unusable, fails the window with an error
naming the document, and a one-window document fails with it. The warning for a
segment missing a key names the missing keys and the key names the segment carried,
cut to 40 characters and at most 20 of them; values are never logged, because a
reply can quote document text. The same bound (`utils.LOGGED_REPLY_TEXT_CHARS` and
`utils.LOGGED_REPLY_VALUES`, applied by `utils.logged_reply_value` and
`utils.logged_reply_values`) applies to every value a classification log line takes
from a reply: a class name in the packet path's parse and validation warnings and in
the page path's parse, unknown-class, invalid-class, fallback and result lines, and in
the split-then-classify labeling call's re-prompt and fallback lines; a
segment's page ordinals; and a confidence, a candidate class name and a candidate
list in `parse_confidence`, `parse_blueprint_confidence`, `parse_candidates` and
`confidence_from_candidates`. A list or object there is logged by its type only. The
page path's parse line names the reply's keys and its class, never the other values,
so a `classification_reason` is not logged; the class itself, and a stored
`validation_error`, are kept whole. A segment with unreadable ordinals is logged with
their types rather than their values.
`_parse_model_segments` walks a segment's range only over the ordinals that can
resolve (1 to the number of pages the window showed), so its cost follows the
document's size rather than the numbers in the reply; a range reaching past the
window still covers the pages inside it. A reply holding JSON the decoder refuses
although it is well formed (an integer longer than `sys.get_int_max_str_digits()`,
4,300 digits by default, or nesting deeper than the recursion limit) raises
`UnusableSegments` and gets the same re-prompt, metered, unless the reply was cut off
at `max_tokens`, which fails the window as any cut-off reply does.
The splitting call drops a `type` that is not a string and keeps the range. An unfenced
bare array reaches this check as an object without `segments` (the JSON extractor
returns its first element), and is re-prompted the same way. A reply whose `segments`
value is empty or falsy (`[]`, `{}`, `null`, `0`, `""`), and an empty object, are not
re-prompted. A reply cut off at
`max_tokens` is not re-prompted, because the re-prompt would be cut off too: the
window fails with an error saying so. A reply to a class re-prompt that cannot be
used (not JSON, no segments, or no usable segment) keeps the answer already
received, as an overflowing re-prompt does. Every reply a window received is
metered, including those of a window that then failed (#2035). The page and section classification paths are unchanged: an
unparseable reply there is read as text, or handled as an invalid class.

### The segments contract

Every path produces `list[Segment]` and one builder reads it:

```python
@dataclass
class Segment:
    page_ids: List[str]
    doc_class: Optional[str] = None   # None until section classification fills it
    confidence: Optional[float] = None
    candidates: List[Dict[str, Any]] = field(default_factory=list)
    filled_page_ids: List[str] = field(default_factory=list)  # placed by the service, not the model
```

`_sections_from_segments(document, segments, page_results=None)` is the only
place `document.sections` is built, for every strategy and granularity.

`page_results` is passed explicitly rather than read back off `document.pages`
because only **one** granularity has a per-page signal at all. A segment's score
is the minimum across its pages, so building per-page sections from segments
alone would report every page of a run as being as uncertain as its worst page —
in the one strategy whose entire purpose is per-page granularity.

### Schema enforcement on packet calls (`packet.schema_enforcement`)

`schema_enforcement` on `combined.packet` and on
`split_then_classify.splitting.llm.packet` (`none`, the default; `tool`;
`native`) decides whether a packet call's request carries the shape of its reply.
`idp_common.classification.schema_enforcement` owns it, and reuses the
structured-outputs layer extraction uses rather than a second one:

| Helper | Purpose |
|---|---|
| `build_segments_schema(class_names, require_class, confidence_mode)` | The `{"segments": [...]}` JSON Schema. Classes as an `enum` on `type` (combined call only), `ordinal_start_page` and `ordinal_end_page` as integers, `reason` (`boundary_reason` for the splitting call), and `candidates` (`topk`) or `confidence` (`verbalized`). Every key required. Property order follows the shipped prompts, because constrained decoding writes properties in schema order. |
| `prepare_segments_schema(schema)` | `bedrock.structured_output.prepare_schema` with `max_union=0`, so every object gets `additionalProperties: false` and no required page number is made nullable. |
| `plan_request(mode, model_id, class_names, ...)` | The extra `invoke_model` arguments: `tool_config` plus a forced `tool_choice` (tool `report_segments`), or `output_config` (`jsonSchema.name` `packet_segments`). `({}, None)` under `none`, so the default request is unchanged; `({}, reason)` when the mode cannot apply. |
| `unsupported_reason(mode, model_id)` | The per-model gate, from `bedrock.client`: `tool_config_unsupported_reason` and `forced_tool_choice_unsupported_reason` for `tool`, `structured_output_unsupported_reason` for `native`. |
| `structured_reply(response, request)` | The forced tool's `input`, or for `native` the reply text parsed as JSON when `stopReason` is `end_turn`; None otherwise, and the service then parses the text as under `none`. |
| `record_rejection` / `rejected_reason` | Per-container memory of a request Bedrock rejected, keyed on the model and the request. |

The service plans the request in `_packet_schema_enforcement_request` and sends it
in `_invoke_packet_request`, both called from `_run_packet_window_call`, so the
format re-prompt and the class re-prompt carry it too. A `ValidationException`
on an enforced request that is not a content-filter block
(`bedrock_utils.is_content_filter_block`), an input overflow
(`is_input_token_overflow`) or an image rejection (`is_image_request_rejection`)
is sent again once without enforcement and then remembered, as extraction does
for structured outputs. A structured answer replaces only the text parse: the
`segments` shape check, `_parse_model_segments`, class validation and
`_place_pages_no_segment_holds` run on it unchanged.

Release 0.7.0's config model ignores the key (unknown keys are dropped with a
log line), so a stored configuration that carries it still loads after a
rollback. Tests: `tests/unit/classification/test_packet_schema_enforcement.py`.

### Split-then-classify

`strategy: split_then_classify` runs `_detect_boundaries` (the splitting call, metered
as `Splitting`) then `_classify_segments` (section classification, metered as
`SectionClassification`). The combined call is metered as `Classification`. Each stage
reads its own model settings through `_call(stage)`. A forced class
(document-name regex match) skips section classification entirely. Under
`sectionSplitting: disabled` or `page`, `_segments_from_document_shape` builds the
segments directly and the splitting call is not made. A segment whose section
classification call fails (or returns no class with `enforceValidClasses` off) is
labelled `unclassified` by `split_then_classify_document`, so its section and pages
read `unclassified`, and its pages are passed to `_record_unclassified_page_issues`,
which records `classification_failed` on the section. A failed call is never given a
real class: its boundaries are still good, and an invented class would propagate
into extraction as though it had been decided. An out-of-vocabulary answer that
exhausts its retries gets `fallback_class` (which may be a real class), and
`_invoke_with_class_validation` returns the validation error so the section records
`classification_invalid_class_fallback`, as the page-level path does.

A call that fails with a throttle or another transient error (`is_transient_error`)
is not recorded on its section. This holds for a section classification call, for a
splitting call at page granularity, and for a packet window at either stage. For the
decision-model method the client decides instead: only a failure it reports as
`retry_later` (a request that never ran) is transient, so a read timeout, a dropped
connection or a bare-status Lambda reply (`"500"`, `"429"`) still fails the section.
`is_transient_error` reads the same verdict, so the assessment step agrees (#2112). In a pool of calls, the first transient failure cancels the calls not
yet started, and once the running ones finish it is raised as `TransientError`. A
packet window raises at once, so the windows after it are never sent. The
classification Lambda reports it under that name, which `ClassificationStep` retries
(#2034). Recorded on the section, it would instead fail the whole document in
ProcessResults with an error no retrier matches.

The raised `TransientError` carries the usage of the calls the attempt completed (the
pool's finished calls, the earlier packet windows, and under split-then-classify the
splitting calls) as its failure metering (`utils.failure_metering`). The
classification Lambda records that usage in the tracking record's
`FailedAttemptMetering`, under the execution and the attempt (see the DynamoDB
service's `record_failed_attempt_usage`), and leaves the document as the attempt
started it, with status `CLASSIFYING`, so a retried document is never shown
half-classified or failed. Every failed attempt is kept there, and the workflow
tracker adds them to the execution's usage on failure and on eventual success. The
page-level path is the exception: the pages that succeeded are cached and every retry
reads their usage back from the cache, so the Lambda writes the attempt's usage to
`Metering` with the document as the attempt started it, and those pages are counted
once.

#### Section classification by a decision model

With `section_classification.method: decision_model`,
`DecisionModelSectionLabeler` (`decision_model_labeler.py`) asks each section one
`choice` question whose options are the classes and their descriptions. A class's
criterion is its `x-aws-idp-decision-model-description`
(`DocumentType.decision_model_description`) when that is set and not blank, and its
`description` otherwise; no other reader uses the decision-model description, so the
LLM prompt and the reporting table descriptions keep the class description (#2040).
With
`decision_model.input` `text` or `both` it joins the section's first `max_pages`
pages into one state (`Page 1:` and its text, then `Page 2:`, and so on).

**That text is cut from the end to fit `decision_model.max_input_tokens`** (#2032),
which counts the text, the page images and the question with every class
description together (default 3584: the 4,096-token window less 512 for the
model's own prompt). Cutting from the end keeps the first page whole whenever it
fits, the cut falls at a line break when one is in the last tenth of the text that
fits and mid-line otherwise (#2111), and each cut is logged at info
with the pages and the characters dropped. **Text beyond the limit is cut and never
read by the decision model**, so a class cue that appears only in the cut part is
not seen. The counts are estimates from characters
(`idp_common.decision_model.estimate_tokens`); see the
[decision_model README](../decision_model/README.md#fitting-the-window-max_input_tokens).
With `input: images` there is no text and nothing is cut. A section whose text would
be cut to nothing, or to its `Page N:` lines and under half of the budget besides them,
because the question and images already fill most of the limit, is not sent:
`fit_text` raises `DecisionModelRefused`, and the section fails like any refused
call, so it is labelled `unclassified` rather than classified from no evidence. A
question and images that are over the limit on their own are refused the same way
by `decision_model.require_room` before the request is built, in every `input`
mode, so an `images` request is refused locally with the reason instead of being
sent and refused by the decider.

#### Section classification by embeddings

With `section_classification.method: embeddings`, `EmbeddingSectionLabeler`
(`embeddings_labeler.py`) embeds each section's selected page images (the pages
`pages`/`k` pick, downscaled to `embeddings.max_image_dimension` on the longer side)
with a Bedrock multimodal embeddings model, averages them into one unit vector, and
compares it by cosine similarity with each class's reference vectors:
`references: examples` uses the class's `x-aws-idp-examples` images (read through
the few-shot builder's path rules, so an S3 prefix or a `CONFIGURATION_BUCKET`
relative path works the same way), `references: descriptions` embeds
`"<class>: <description>"` as text. A class's similarity is its best reference.
`softmax_probabilities` turns the similarities into a probability per class at
`embeddings.temperature`; the top one is the section's confidence and the
distribution is its `classification_candidates`.

The embeddings label a section only when its best similarity is at least
`embeddings.min_similarity` and its probability at least
`low_confidence.min_confidence`. Anything else, and a section none of whose pages
has a loadable image, is labelled by the `llm` block through the same
`llm_label` callback the decision-model labeler uses. The validator requires
`low_confidence.on_low_confidence: llm` and one threshold above 0. The
`classification_reason` on the section's pages starts `Embeddings (<model>): ...`
either way, and ends `..., so labeled by the LLM: <the LLM's reason>` when the LLM
labelled it, which is how a run's fallback rate is read back.

Model calls go through `BedrockClient.generate_embedding`, whose `usage` argument
returns the `x-amzn-bedrock-input-token-count` header, and are metered under
`SectionClassification/bedrock/<model>`. With `embeddings.model: LambdaHook` each
call is an `embed` request to `embeddings.model_lambda_hook_arn`
(`idp_common.bedrock.lambda_hook_protocol`), metered under
`SectionClassification/lambda_hook/<function>` from the reply's `usage`, and the
reference cache keys the hook's vectors by its ARN. A failed call fails its section; one the
client still raises as transient after its own retries reaches the section pool's
transient handling, so the step is retried, and the LLM is not called instead. Reference vectors are cached
for the process (`REFERENCE_CACHE_SIZE`, least recently used out) keyed on the
model, the input type and a hash of the bytes or text. Their metering accumulates
on the labeler call by call and `_classify_segments` collects it once with
`take_unreported_metering()` after every section has finished or failed, before a
transient failure is raised, so a document is charged for exactly the reference
calls it made, including when the section that triggered them failed or the step
is retried. A section whose LLM fallback or later page embedding fails hands its
own completed embedding calls to the same collection.
A class with references of another dimension than the section's is refused rather
than compared. Fewer than two classes with references fails every section with a
message naming the cause. The figures behind the documented thresholds come from
`benchmarks/harness/embedding_labeling_bench.py`; see
[docs/classification.md](../../../../docs/classification.md#section-classification-by-embeddings).

#### Which placeholders a stage is allowed to render

The prefix saving is the whole justification for split-then-classify, so **the
splitting call renders `{CLASS_NAMES_AND_DESCRIPTIONS}`, `{CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS}`
and `{FEW_SHOT_EXAMPLES}` as empty**, whichever granularity it runs at and
whatever `contextPagesCount` is set to. That is decided by the stage, in
`_stage_withholds_class_vocabulary` and `_build_classification_substitutions`,
rather than by the content builder that happens to render the prompt — the page
builder, the context-page builder and the packet builder are each shared between
the combined call, the splitting call and section classification, so a per-builder
answer is three answers. `boundary_hints: class_names` stays the one supported way
to put class **names** into a splitting prompt.

Symmetrically, **`{BOUNDARY_HINTS}` renders as empty for every stage other than
the splitting call.** The setting lives under `split_then_classify.splitting.llm` and
so is inert under `strategy: combined`, but that subtree is readable either way;
the block it produces ends "do NOT report a type, only where each document
starts and ends", which is the one thing a combined or section-classification
call exists to do.

None of this is observable with the shipped prompts — the shipped splitting
prompts reference neither vocabulary placeholder, and the shipped combined
prompts do not reference `{BOUNDARY_HINTS}` — so it matters for an edited
prompt, which every one of these is.

`stage` is a **keyword-only parameter with no default** on every content
builder and on `_build_classification_substitutions`, which is the point worth
preserving through a refactor: a call site that omitted it would get the full
vocabulary back with no type error and no failing test, and the only symptom
would be the bill.

The UI's prompt preview applies the same rules about which placeholder is empty
for which step, so a step's preview does not promise content the call will not
carry. They are restated in `buildSubstitutions` in
`src/ui/src/components/configuration-layout/PromptPreview.tsx`, and asserted
against a real render in
`src/ui/src/components/configuration-layout/__tests__/PromptPreview.test.tsx`
(`PromptPreview placeholder scoping by step`) — so **if you change which
placeholders a stage renders, change that function too**, and those tests will
tell you if you forget.

The preview is nevertheless not byte-equal to the request, and is not meant to
be: it renders a shorter `<document-type-hints>` block than the service emits,
and substitutes a descriptive marker for `{DOCUMENT_TEXT}` and
`{DOCUMENT_IMAGE}`. Read it for what a step *includes*, not as the exact bytes.

## Sequence Segmentation Approach

Page granularity implements a sequence segmentation approach similar to BIO (Begin-Inside-Outside) tagging commonly used in NLP. This enables accurate splitting of packets into sections, where a single document may contain several distinct sections.

### How It Works

Each page receives two pieces of information:
1. **Class**: The classification label (e.g., "invoice", "letter", "financial_statement")
2. **Section Boundary** (`document_boundary`): A boundary indicator that signals section transitions:
   - `"start"`: Indicates the beginning of a new section (similar to "Begin" in BIO)
   - `"continue"`: Indicates continuation of the current section (similar to "Inside" in BIO)

### Benefits

- **Packet Support**: Accurately splits packets into their sections
- **Type-Aware Boundaries**: Detects when a new section of the same class begins
- **Automatic Section Creation**: Pages are grouped into sections based on both type and boundaries
- **Improved Accuracy**: Context-aware classification that considers document flow

### Example Segmentation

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

### The boundary rules (`<boundary-detection-rules>` in `task_prompt`)

Pagination first (`Page 2 of 2` ⇒ `continue`), then the opening header block ⇒
`start`, then **table continuation** ⇒ `continue` — a page of table rows whose column
headings are reprinted at the top is a continuation page, because repeated column
headings are not a document title (#726: page 2/3 of a 3-page single-class statement
was called `start` in ~half the runs; 8/15 → 15/15 correct section counts after the
rule, other fixtures unchanged) — then other continuation evidence, then the two
paired CRITICAL clauses (#653). The block is pinned by
`tests/unit/classification/test_boundary_prompt_contract.py`, and every committed
copy of the prompt (presets, sample configs, notebooks) is checked to carry the same
rules block by `scripts/tests/test_classification_prompt_copies_in_sync.py`. A
configuration profile a user saved on a running stack is an independent snapshot and
does not receive an updated default prompt on upgrade.

### Where the `document_boundary` signal lives

The boundary indicator is carried in `PageClassification.classification.metadata["document_boundary"]` and is consumed by `_fold_page_verdicts_to_segments` / `_group_consecutive_pages`. It is also copied onto the declared `Page.document_boundary` field, which **is** persisted — it appears in the `document.json` page dict, in the DynamoDB page record as `Boundary`, in the `create_document_run` snapshot, and on the GraphQL `Page` type. So a merge decision can be inspected after the fact rather than re-derived from Lambda logs.

(Note the older `setattr(page, "metadata", ...)` call next to it stashes the whole metadata dict on an attribute that is *not* a dataclass field, so that one does not survive serialization — `Page.document_boundary` is the durable one.)

To keep merges auditable, `_log_boundary_signals` logs the complete page → boundary map on one line before the fold builds segments:

```
Page document_boundary signals: {'1': 'start', '2': 'continue', '3': '(absent)'}
```

`(absent)` means the model omitted the field, in which case the code defaults it to `"continue"`. That is deliberately reported as distinct from an explicit `"continue"`: an omitted signal merges pages *by accident*, while an explicit `"continue"` is the model's judgement. Distinguishing the two is what makes an unexpected merge diagnosable.

### A class description can override the boundary rules (`PRECEDENCE`)

`<boundary-detection-rules>` in the default combined page prompt (`classification.combined.page.task_prompt`) ends with a `PRECEDENCE:` clause that promotes a document type's **own** boundary instructions above the generic rules. `_format_classes_list()` puts every class's `description` into `{CLASS_NAMES_AND_DESCRIPTIONS}`, so that clause makes the description the supported place to state a per-class rule — no code path or config key is involved.

This is the fix for the one shape the generic rules get wrong ([#750](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/750)): a long table that reprints its title and column headers on every page and paginates with a bare number. Rule 3 (opening header block ⇒ `start`) outranks rule 4 (continuation evidence ⇒ `continue`), the running header satisfies rule 3, and a lone `7` matches none of rule 1's pagination patterns — so continuation pages are read as new sections. Measured on `us.amazon.nova-2-lite-v1:0` at `temperature: 0`, a 16-page fund table split into 2–5 sections in 10 of 10 runs; with a `BOUNDARY:` sentence in the class description, 1 section in 10 of 10.

Working example: `scripts/sdlc/config/nuveen.yaml` (the CI Step 8 config), guarded by `scripts/tests/test_nuveen_boundary_precedence.py` — which also asserts the `PRECEDENCE:` clause still exists, since removing it would silently disable every class-level instruction that depends on it. Name `"start"` / `"continue"` explicitly in the description; those are the values `document_boundary` takes.

Two things this is **not** a workaround for, both measured: prompt-level wording changes that generalise the rule (they regress the no-pagination over-split case) and `contextPagesCount: 1` (it regresses back-to-back duplicates). See [docs/classification.md](../../../../docs/classification.md#known-failure-mode-repeating-running-headers) for the numbers.

### Classification confidence (`confidence`, `classification_reason`)

Two OPTIONAL keys in the model's response are parsed alongside `class` and
`document_boundary` ([#673](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/673)).
Both are read and persisted whenever the model returns them, whatever asked for
them — the shipped `confidence.mode` composes the instruction, the **default**
task prompt asks for `classification_reason`, and a hand-written prompt asking
for either is honoured because the parser is not gated on the setting. The table
below is where each one lands.

| Key | Lands on | Persisted as |
|-----|----------|--------------|
| `confidence` | `DocumentClassification.confidence` → `Page.confidence` | `ClassConfidence` (DynamoDB), `ClassConfidence` (GraphQL `Page`), `confidence` (document.json) |
| `classification_reason` | `metadata["classification_reason"]` → `Page.classification_reason` | `ClassReason` (DynamoDB + GraphQL), `classification_reason` (document.json) |

`parse_confidence` does the reading: it accepts `0.95`, `"0.95"`, `95` and
`"95%"`, and returns `None` for anything unparseable or out of range rather than
raising — a malformed confidence must not fail a classification that otherwise
worked.

**`None` means NOT SCORED, and is never serialized as a number.** This is the
whole point of the change: `Page.confidence` used to default to a fabricated
`1.0`/`0.0`, and that value flowed to the reporting lake's `section_confidence`
column where it was indistinguishable from a real one. `1.0` now appears only
where something genuinely asserts the class — a document-name regex match
(`_pin_page_class`), a single-class configuration, a page-content regex match, or
a human correction in the Web UI — and `0.0` only on an errored page.

Three paths deliberately produce no score: the SageMaker/UDOP backend (the
endpoint returns none), pages beyond `document_shape.maxPagesForClassification` (their class is
extrapolated from a sample, not predicted), and a page whose invalid class was
replaced by `fallback_class` (the stored class is no longer the model's, so
neither its score nor its reasoning describes it — both are dropped, including
across a validation retry).

Section confidence is `aggregate_page_confidence`: the **minimum** across the
section's pages, and `None` if any page is unscored. Min because a mean hides the
one page the classifier was unsure about, and because a section cannot be more
certain than its weakest page; `None`-absorbing because the min of a *scored
subset* would present a partial aggregate as a whole-section number.

⚠️ Page-level classification is one inference **per page**, so anything added to
its output format multiplies by page count — unlike extraction's confidence, which
is per section. That is why the default was measured before being turned on:
`topk` costs +17 % of the classification step, which is ~3 % of total document cost
on the default model (so ~0.5 % of the bill) and changes accuracy by nothing
consistent. `mode: off` restores the zero-cost path exactly. See
`docs/benchmarking/studies/classification-confidence.md`, and note the finding that a
*small* classifier's score is a coarse two-level flag while a mid-tier one's is
graded — the mode being on does not make the number equally useful everywhere.

`_apply_page_result` is the single place that copies a result onto the declared
`Page` fields (class, confidence, reason, candidates, boundary), shared by the
cache-hit and fresh-inference branches so a cache hit cannot yield a page with
fewer signals than a miss.

#### Asking for it: the call's `confidence.mode`

`topk` (**default**), `verbalized`, or `off`. `class_confidence.py` owns both halves:

- **Prompt assembly.** The block lives on each class-assigning call
  (`combined.llm.confidence`, `split_then_classify.section_classification.llm.confidence`).
  `append_class_confidence_block` splices its `task_prompt_topk` /
  `task_prompt_verbalized` into
  the task prompt **before** the first `<<CACHEPOINT>>` / `<document-ocr-data>` /
  `{DOCUMENT_TEXT}` marker, so the static instruction stays inside the
  prompt-cache prefix — the same rule, for the same reason, as
  `extraction/prompt_assembly.py::_append_bbox_block`, and it matters more here
  because classification runs per page. The splice is idempotent (a prompt that
  already carries a `<class-confidence>` block is left alone). A combined packet
  call takes the per-segment `task_prompt_topk_packet` /
  `task_prompt_verbalized_packet` instead, because its response is a segment list;
  section classification always takes the page-shaped block, being one call about
  one segment. The splitting call is never given a block: it decides no class.
  Consequently the section-classification call carries **no** `_packet` blocks:
  `base-classification.yaml` ships none there and `migrations.v08_to_v09` does not
  copy them into it
  (`SECTION_CLASSIFICATION_UNREAD_CONFIDENCE_KEYS`), so the keys an operator can
  see on that call are the ones it can actually read. The combined call keeps
  both, because it can run at packet granularity.
- **Resolution.** `resolve_class_and_confidence` prefers an explicit
  `confidence`, else `confidence_from_candidates`, which returns the probability
  of the class being **stored** — not the top of the list. Those differ when the
  model's `class` contradicts its own ranking, and reporting the top probability
  would then describe a class the page was never given; a stored class absent
  from its own candidate list leaves the page unscored rather than inferring a
  number from the leftover mass.

`parse_candidates` drops out-of-vocabulary classes (a class that cannot be stored
cannot be reported), deduplicates on the highest probability, and rescales **only
when the probabilities sum to more than 1.0** — a distribution cannot exceed 1,
whereas a sum below 1 legitimately means "possibly some other class" and
inflating the top candidate to absorb it would manufacture confidence.

`resolve_top_k` clamps the requested count —
the call's `confidence.top_k_candidates` (default **3**) — to
`[2, len(valid_doc_types)]`: asking for more candidates than there are classes
invites invented ones, and a single candidate is a verbalized confidence with
extra syntax — the calibration benefit comes precisely from having to rank
alternatives.

#### The output-format example names the key, and a reply without one is reported

The `<class-confidence>` block asks for the key in prose, but every shipped task
prompt also carries a JSON example in `<output-format>` and ends by asking for
"the exact JSON format specified in <output-format>". A model that follows the
example literally leaves out a key the example does not show. Claude Sonnet 5.5
did exactly that at packet granularity: its segments came back with
`ordinal_start_page`, `ordinal_end_page`, `type` and `reason` and nothing else,
so every section was stored unscored (GitHub #2039).

So `compose_class_confidence_prompt` also calls
`add_confidence_key_to_output_format`, which adds the mode's key
(`CONFIDENCE_KEY_EXAMPLES`: `candidates` for `topk`, `confidence` for
`verbalized`) to the example: inside the `segments` item for a packet call, and in
the top-level object otherwise. It rewrites a block only when it equals the
shipped one for that call, whitespace aside. That covers the shipped prompt, and any
preset or custom prompt that kept the shipped block (`ocr-benchmark` is one such
preset). A block that differs in any other way is left as written
(`rvl-cdip-with-few-shot-examples` has one). `off` and the splitting call get nothing. Because
`validate_config` judges `classification_task_prompt_as_sent`, it reads the same
text the service sends.

When a reply still gives no usable confidence although the call asked for one,
the parse site records it, with the class that reply gave:
`metadata["confidence_missing"]` on a page result, and
`Segment.unscored_reply_pages` (page id to class) on a packet or
section-classification segment. Across packet windows an overlapping page takes
the earliest window's answer, as the merge does. After sections exist,
`_record_missing_confidence_issue` records **one**
`classification_confidence_missing` warning per document. It lists a section only
when it holds a page a reply left unscored **with the section's own class**, and
none of its unscored pages was reported with a different class. Each call site
passes every page's reported class for that second test. So a section that a
`sectionSplitting: disabled` relabel would leave unscored anyway is not blamed
on the model. The issue is attached to the first listed section,
because a document-level issue has no text anywhere a user reads. Because it names
sections across the whole document, it bounds itself: the message and `root_cause` name at most
`_MAX_SECTIONS_NAMED` sections and pages, and `details` holds at most
`_MAX_IDS_IN_DETAILS` ids per list beside `section_count` and `page_count`.

Not reported, because the section is unscored by design: a document-name-regex class, a fallback class, a decision-model label that did not escalate to the LLM, a reply with no class, a page relabelled with its section's class under `sectionSplitting: disabled`, and the one section a `maxPagesForClassification` sample is extrapolated to.
The sample's issue is dropped when `_apply_limited_classification_to_all_pages`
carries the sample's issues over. A prompt that carries its own
`<class-confidence>` block keeps its `<output-format>` unchanged, because the
operator's block may ask for a different key.

Ranked candidates land on `Page.classification_candidates`, persist as
`ClassCandidates` (a list of `{Class, Probability}` maps), and are exposed as
`Page.ClassCandidates` on the API and in the UI popover.

#### Measuring whether the number means anything

A confidence nobody checks is worse than none. `attach_page_confidence`
(`evaluation/stickler_backend/doc_split.py`) annotates each row of the evaluation
report's `doc_split_metrics.page_details` with `predicted_confidence`, next to the
`correct` flag that is already there. The benchmark harness
(`benchmarks/harness/analyze.py::score_classification`) turns those rows into
`class_calibration_separation` = mean(conf | correct) − mean(conf | wrong), with
`class_accuracy` and `n_class_scored_pages` beside it, and `aggregate.py` treats a
−0.03 move as a regression on the same footing as the field-level separation.
Near-zero separation means the model is equally confident right and wrong — do not
route work on it.

### Section splitting values

`classification.document_shape.sectionSplitting` controls how classified pages become sections:

| Value | Behavior |
|-------|----------|
| `llm_determined` (default) | Group pages using the `document_boundary` signal described above |
| `page` | One section per page — no same-type joining is ever possible |
| `disabled` | One section spanning the whole document (class chosen by a page-weighted vote across the segments that were detected) |

The vote is cast by `_single_section_from_segments`, and it is **per page but
over segments**: each segment carrying a configured class contributes
`len(segment.page_ids)` votes, so a 5-page segment outweighs a 1-page one. That
distinction is invisible at page granularity, where segments are mostly single
pages, and decides the answer at packet granularity, where the call returns
multi-page segments. A tie goes to the earliest segment carrying a tied class,
and `segments[0].doc_class` is used only when no segment carries a configured
class at all. ⚠️ A page whose own verdict was not the winning class has its
confidence cleared, and a section's score is `None` if any of its pages is
unscored — so one disagreeing page leaves the whole section without a
confidence. A page that produced no verdict of its own inherits its segment's
class *and* confidence, so silence does not count as disagreement.

`document_shape.maxPagesForClassification` applies only under `disabled`. There,
`_limit_pages_for_classification` classifies the first N pages and the whole document
takes the class that vote returns; a document at or under the limit is classified in
full. Where `_blank_text_is_no_content` holds (Bedrock backend, a real OCR backend,
and no call sent page images, including section classification under
split-then-classify), a page whose OCR text is blank does not count toward N: the
sample runs from page 1 until it holds N pages with text (`_sample_page_ids`), or is
every page when fewer have text. Its first round of reads is exactly the first N
pages, so a document whose first N pages have text reads nothing else; later rounds
read up to `max_workers` pages at once. On the model path the sampled pages are read
again to classify them. On a mostly blank document the limit therefore does not cap
the pages read or, at packet granularity, the pages sent in the one call. A blank page is
`unclassified` and cannot vote, so a sample of only blank pages, such as a blank
cover sheet under a limit of 1, used to give every page of the document
`unclassified` with an issue naming only the sampled page. Blank pages inside the
sample are classified as they are with no limit. With images on, or a page whose
text could not be read, the sample is the first N pages as before.
`_apply_limited_classification_to_all_pages` then rebuilds the one section
over every page and carries the sample's `errors`, metering, metadata and the
processing issues on the sample's section onto it, so a warning recorded on the
sample (an out-of-vocabulary class coerced to the fallback, a page with nothing to
classify) is on the document's section rather than dropped with the sample. A
content-filter block on the sample still fails the document rather than being
soft-failed, because the sample's class is extrapolated to pages the model never
saw: soft-failed, a blocked first page under a limit of 1 completes the whole
document as `unclassified` with no error and an issue naming only that page.
Without a limit every page is sent, so a blocked page is outvoted by the pages that
were classified.

Under `llm_determined` or `page` the limit is ignored with a warning at
construction, because applying it would collapse only documents longer than N while
sectioning shorter ones normally.

Under split-then-classify, `disabled` and `page` also skip the splitting call: the
segments are known, so `_segments_from_document_shape` builds them and section classification runs
on each.

### Single-class configurations

When the configuration defines exactly **one** document class, the *class* decision is predetermined — there is nothing for the model to choose. But section **boundaries** are a separate question, and the backend is only skipped when the configured `sectionSplitting` value genuinely needs no model output (GitHub issue [#686](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/686) — previously the short-circuit hard-coded one all-pages section and `sectionSplitting` was silently ignored):

| `sectionSplitting` | Single-class behavior | Backend call? |
|--------------------|-----------------------|---------------|
| `disabled` | One section over all pages | No |
| `page` | One section per page | No |
| `llm_determined`, single-page document | One section | No — one page cannot be split |
| `llm_determined`, multi-page document | Real boundary detection | **Yes** |

`llm_determined` asks for LLM boundary detection, so it performs it. A knob that silently does nothing is a bug, not an optimization — and the old behaviour was actively harmful for the case it mattered most: a packet holding several separate statements of the single class became one section, and extraction then returned only the first record.

**Cost note.** `llm_determined` is the *default*, so a **multi-page** single-class deployment that never set `sectionSplitting` now performs classification inference where it previously performed none. Single-page documents are unaffected (nothing to split, so the call is skipped), which covers the common "one form per document" deployment at zero cost.

If one input document is always exactly one section and you want to keep the zero-cost path on multi-page documents, set it explicitly:

```yaml
classification:
  document_shape:
    sectionSplitting: disabled   # one document is always one section
```

`page` remains available when you want one section per page without inference.

### Printed page order (`document_shape.pageOrder`)

`pageOrder: printed_page_numbers` classifies a document's pages in the order of their
printed page numbers rather than their scan order (GitHub issue
[#623](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/623)).
The user-facing behaviour, the recognised formats and the fallback reasons are in
[docs/classification.md](../../../../docs/classification.md#page-order); this section
is how the service does it.

- **Reading the numbers** is `page_order.py`, which calls no model and has no AWS
  dependency: `read_printed_page_number(text)` reads one page's header and footer
  lines, and `plan_printed_page_order(page_ids, texts)` returns a `PageOrderPlan`
  whose `order` is the page IDs in printed order, or `None` with a `reason_code`.
  The text is each page's `parsed_text_uri`, read once per page in parallel; a
  transient read error is raised so the step retries, rather than being taken as a
  page with no text. Before the header and footer lines are taken, the text is cut
  at the first note the OCR step appended (the signature summary or the
  `ocr.mark_handwriting` legend, each recognised by its exact header line after a
  blank line), and the `(HANDWRITING)` marker is removed from each line.
- **Classifying in that order** happens in `classify_document`, after the zero-call
  short-circuits and before the strategy dispatch (`_dispatch_classification`). The
  dispatch runs unchanged over a **view** of the document whose page `str(i)` is the
  *i*-th printed page. Every path orders pages by integer page ID, and the
  unwindowed packet path reads the model's ordinals as page IDs, so a view keyed
  1..N in printed order is the one input they all handle without being told about
  the setting — a sort key threaded through each path would have to find every
  site, and the packet one is not a sort.
- **Mapping back** (`_merge_printed_order_view`) copies each view page's state onto
  the original page under its own ID, maps every section's `page_ids` to the original
  IDs (ascending), orders and numbers the sections by their first original page as a
  scan-order run does (evaluation pairs sections by `section_id`), rewrites page references in the issues and errors classification
  wrote during the run (`page N`, `pages N-M`, and the exact page list each issue
  recorder embeds beside `details["page_ids"]`), re-keys
  `metadata["failed_page_exceptions"]`, and recomputes `page_indices` on the original
  IDs. Issues that were already on the document's sections are left alone. It runs in
  a `finally`, so a raised failure is also reported against the original pages.
- **When the numbers cannot be trusted**, the document is dispatched as it is and
  `_record_page_order_not_applied` puts a `classification_page_order_not_applied`
  warning on the first section, with `details.reason_code` and
  `details.problem_page_ids`. The outcome is in `document.metadata["page_order"]`
  either way.

The DynamoDB classification cache stores page results under the view's IDs. That is
consistent across a retry because the order is a deterministic function of the OCR
text, which a retry reads unchanged.

## Regex-Based Classification for Enhanced Performance

The classification service now supports optional regex-based pattern matching to provide significant performance improvements and deterministic classification for known document patterns. This feature enables instant classification without LLM API calls when regex patterns match.

### Document Name Regex Classification

When you want all pages of a document to be classified the same way, document name regex patterns can instantly classify entire documents based on their filename or ID:

```yaml
classes:
  - $schema: https://json-schema.org/draft/2020-12/schema
    $id: Payslip
    type: object
    x-aws-idp-document-type: Payslip
    description: Employee wage statement showing earnings and deductions
    x-aws-idp-document-name-regex: "(?i).*(payslip|paystub|salary|wage).*"
    properties:
      EmployeeName:
        type: string
        description: Name of the employee
```

**How it works:**
- Works with any number of document classes defined in configuration
- When document ID matches the regex pattern, all pages are classified as that class
- Skips the LLM *class* decision entirely — the name is authoritative, and it stays authoritative even when the model does run (see below)
- Provides info-level logging when matches occur

#### …and `sectionSplitting` still applies

A filename tells you **what** the packet holds; it never tells you **where** one section ends and the next begins. So the name match short-circuits the class decision only — section boundaries follow `sectionSplitting`, exactly as for [single-class configurations](#single-class-configurations) (GitHub issue [#705](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/705) — previously this path hard-coded one all-pages section and `sectionSplitting` was silently ignored, the same defect as [#686](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/686) reached through a different trigger):

| `sectionSplitting` | Name-matched behavior | Backend call? |
|--------------------|-----------------------|---------------|
| `disabled` | One section over all pages | No |
| `page` | One section per page | No |
| `llm_determined`, single-page document | One section | No — one page cannot be split |
| `llm_determined`, multi-page document | Real boundary detection, class pinned to the matched class | **Yes** |

In the last row the model is invoked for the per-page `document_boundary` signal (or, at packet granularity, for the segment *ranges*) and its class output is discarded in favour of the regex match — so a packet of five payslips becomes five sections, all classified `Payslip`.

**Cost note.** `llm_determined` is the *default*, so a name-matched **multi-page** document now performs classification inference where it previously performed none: for those documents the regex is no longer a "skip the LLM" shortcut. Single-page matches are unaffected and keep the zero-inference path. To keep multi-page documents at zero cost when one document is always one section, set it explicitly:

```yaml
classification:
  document_shape:
    sectionSplitting: disabled   # one document is always one section
```

`page` also stays inference-free when you want one section per page.

### Page Content Regex Classification

Under the `combined` strategy at page granularity, page content regex patterns can classify individual pages based on text content:

```yaml
classes:
  - $schema: https://json-schema.org/draft/2020-12/schema
    $id: Invoice
    type: object
    x-aws-idp-document-type: Invoice
    description: Business invoice document
    x-aws-idp-document-page-content-regex: "(?i)(invoice\\s+number|bill\\s+to|amount\\s+due)"
    properties:
      InvoiceNumber:
        type: string
        description: Invoice number
  - $schema: https://json-schema.org/draft/2020-12/schema
    $id: Payslip
    type: object
    x-aws-idp-document-type: Payslip
    description: Employee wage statement
    x-aws-idp-document-page-content-regex: "(?i)(gross\\s+pay|net\\s+pay|employee\\s+id)"
    properties:
      EmployeeName:
        type: string
        description: Employee name
```

⚠️ **The class name and both regexes must be written as the `x-aws-idp-*` schema
extension keys.** `ClassificationService` builds its document-type list from
`x-aws-idp-document-type`, `x-aws-idp-document-name-regex` and
`x-aws-idp-document-page-content-regex` only. `classes` is free-form, so a class
written in the pre-JSON-Schema style — a bare `name:` plus
`document_page_content_regex:` and an `attributes:` list — is stored and merged
unchanged, with no validation error and no warning, and yields a document type
whose name is the empty string and whose regexes are `None`. Nothing matches, and
the only signal is that classification silently never takes the regex path.

**How it works:**
- Only applies to the `combined` strategy at page granularity (`classification.combined.granularity: page`)
- Each page's text content is checked against all class regex patterns
- First matching pattern wins and classifies the page instantly
- Falls back to LLM classification when no patterns match
- Provides info-level logging when matches occur

### Configuration Options

Both regex types are optional and can be used together:

```yaml
classes:
  - $schema: https://json-schema.org/draft/2020-12/schema
    $id: W2-Form
    type: object
    x-aws-idp-document-type: W2-Form
    description: W2 tax form with wage and tax information
    # Both regex types can be specified
    x-aws-idp-document-name-regex: "(?i).*w-?2.*"  # For single-class scenarios
    x-aws-idp-document-page-content-regex: "(?i)(form\\s+w-?2|wage\\s+and\\s+tax)"  # For page-level
    properties:
      EmployerEIN:
        type: string
        description: Employer identification number
```

### Performance Benefits

**Speed Improvements:**
- Regex matching is nearly instantaneous compared to LLM calls
- Document name regex: ~100-1000x faster (entire document classified instantly)
- Page content regex: ~10-50x faster per matched page

**Cost Savings:**
- Zero token usage for regex-matched classifications
- No Bedrock/SageMaker API calls for matched patterns
- Significant cost reduction for documents with recognizable patterns

**Deterministic Results:**
- Consistent classification results for pattern-matched documents
- Eliminates LLM variability for known document types
- Reliable classification for high-volume processing scenarios

### Best Practices for Regex Patterns

1. **Case-Insensitive Matching**: Use `(?i)` flag for robust matching
   ```regex
   (?i).*(invoice|bill).*  # Matches "Invoice", "INVOICE", "bill", "BILL"
   ```

2. **Flexible Whitespace**: Use `\\s+` for varying whitespace
   ```regex
   (?i)(gross\\s+pay|net\\s+pay)  # Matches "gross pay", "gross  pay", "GROSS PAY"
   ```

3. **Multiple Alternatives**: Use `|` for different possible terms
   ```regex
   (?i).*(payslip|paystub|salary|wage).*  # Matches any of these terms
   ```

4. **Specific Enough**: Balance specificity to avoid false matches
   ```regex
   # Good: Specific to payslips
   (?i)(gross\\s+pay|employee\\s+id|pay\\s+period)
   
   # Too broad: Could match many document types
   (?i)(pay|id|period)
   ```

### Error Handling

The regex system includes comprehensive error handling:

- **Compilation Errors**: a pattern that does not compile is ignored and logged as an error, and the class falls back to LLM classification. `DocumentType` compiles through `idp_common.config.stored_patterns.compile_stored_pattern`, which catches every error `re.compile` raises for a bad pattern (`re.error`, and also `OverflowError` for an oversized repetition count and `RecursionError` for groups nested too deeply), as `PolicyClass` and the page-type resolver do. A profile save refuses such a pattern, and one over `MAX_PATTERN_LENGTH` characters (`stored_patterns.pattern_refusals`, called by `ConfigurationManager` and `validate_config`)
- **Runtime Errors**: Regex matching failures fallback to standard classification
- **Graceful Degradation**: System continues to work normally even with invalid patterns
- **Detailed Logging**: Debug and error logs help with pattern troubleshooting

### Integration Example

```python
from idp_common import classification, get_config
from idp_common.models import Document

# Load configuration with regex patterns
config = get_config()

# Initialize service - regex patterns are automatically used
service = classification.ClassificationService(
    region="us-east-1",
    config=config,
    backend="bedrock"
)

# Classification automatically uses regex when patterns match
document = service.classify_document(document)

# Check if regex was used
for page_id, page in document.pages.items():
    metadata = getattr(page, 'metadata', {})
    if metadata.get('regex_matched', False):
        print(f"Page {page_id} was classified using regex patterns")
    else:
        print(f"Page {page_id} was classified using LLM")
```

### Demonstration Notebook

See `notebooks/examples/step2_classification_with_regex.ipynb` for interactive demonstrations of:
- Document name regex classification
- Page content regex classification  
- Performance comparisons between regex and LLM methods
- Configuration examples and best practices
- Error handling scenarios

## Classes a reviewer forced (Test Studio re-extract)

`apply_forced_document_class(document)` (in `forced_class.py`) runs at the start of
the classification Lambda and replaces classification when a reviewer asked for a
re-extract under a corrected class. Two shapes reach it, both as S3 object user
metadata the test-set file copier stamps on the run's copy of the document and
`Document.from_s3_event` reads:

- **`document-class`** → `Document.forced_document_class`: one class for the whole
  document. Every page gets it and one section covering every page is built. The
  test runner forwards a `documentClass` only on a draft-labeling run of exactly one
  named document, never beside a grouping, and only when
  `idp_common.forced_sections.is_valid_document_class` accepts it, which is the
  vocabulary a grouping's classes use.
- **`document-sections`** → `Document.forced_sections`: a whole section grouping, used
  to re-extract one section of a multi-section document. Encoded and decoded by
  `idp_common.forced_sections` (standard library only, so the API resolvers can
  build it): a list of `[section_id, class, pages]` with 0-based page indices in
  reading order, ascending runs written `a-b`, capped at `MAX_ENCODED_BYTES` to stay
  inside S3's 2 KB metadata limit. Exactly those sections are built, with their ids,
  and each carries `attributes["page_indices"]`, which extraction writes out as
  `split_document.page_indices`. It takes precedence over `document-class`.

Either way the Lambda skips the model because something was forced, not only because
every page has a class: a grouping may leave a page no section names unclassified.
A grouping that is malformed, or names a page the document does not have, raises and
fails the document, because classifying it instead would regroup every section. The
harvest in the test-set resolver then writes back only the targeted section, and only
when the run's result for it has the corrected class and the same page indices; the
BDA branch never runs this step, so under `use_aws_blueprints: true` the job fails instead. The
same holds for `document-class`: the harvest writes the run's result only when every
section it would write came back as the forced class, so a whole-document re-extract
under `use_aws_blueprints: true` that comes back classified otherwise fails with nothing written.

## Enforcing a Valid Class Vocabulary (Validation + Retry)

For every call that assigns a class, the service can guarantee the predicted
class is always one of the configured classes. After each LLM call, the
predicted class is validated against `self.valid_doc_types` (built from the
configured `classes`). On an out-of-vocabulary prediction the service
re-prompts the model — re-sending the original request content with an appended
correction message that lists the allowed classes — and retries up to a
configurable limit. Because classification runs at `temperature=0`, this
single-turn re-prompt (rather than an identical re-send) is what lets the model
change its answer.

Implemented in `ClassificationService.classify_page_bedrock` (page granularity),
`_classify_one_packet_window` (packet granularity) and
`_invoke_with_class_validation` (split-then-classify section classification), with the
helper `_build_validation_retry_content`. Metering is aggregated across all
attempts. The settings are read from the class-assigning call of the configured
strategy (`_class_validation_enforced`, `_class_validation_retries`).

```yaml
classification:
  fallback_class: unclassified        # default: unclassified
  combined:
    llm:
      validation:
        enforceValidClasses: true     # default: true
        maxValidationRetries: 2       # default: 2
```

- `validation.enforceValidClasses` — when `false`, an invalid class is logged and
  used as-is; the loop runs exactly once.
- `validation.maxValidationRetries` — number of re-prompts after the initial
  attempt (`0` = no retries).
- `fallback_class` — class assigned when all retries are exhausted; the
  resulting `PageClassification.classification.metadata` then carries a
  `validation_error` string, and a warning-severity
  `classification_invalid_class_fallback` issue is recorded on the section (see
  below). The document is **not** failed. `validate_config` warns when the
  fallback is neither `unclassified` nor a configured class
  (`_validate_fallback_class` in `config/merge_utils.py`), because such a page has
  no extraction schema.

> At **packet granularity** a reply naming an invalid class for any segment
> re-prompts the whole window, and a segment still invalid after the retries gets
> the fallback class. **Section classification under split-then-classify**
> re-prompts its one segment. A class outside the vocabulary is exactly as wrong
> whether a page or a segment produced it. The fallback carries no confidence
> score, because it is not a prediction.

See `notebooks/misc/classification-valid-class-enforcement.ipynb` for a
deterministic, mock-driven walkthrough of all three scenarios (retry-then-valid,
retries-exhausted-fallback, and enforcement-disabled).

## Reporting a Page That Could Not Be Classified

`_record_unclassified_page_issues` runs once per document on the combined
page-granularity path, immediately after section splitting, and
turns each page classification that carries an `error` or a `validation_error` into
a `ProcessingIssue` on the section holding that page.

⚠️ **It is called from `_classify_pages_multimodal` and from
`split_then_classify_document`** (for the segments whose section classification
failed). `packet_classify_document` does not call it and records none of these: it decides
per *segment* rather than per page and never builds the `List[PageClassification]`
this takes, so covering it is real work rather than an extra call. A page that
falls inside no segment's range is not lost: it joins a neighbouring segment and
its section records `classification_page_assigned_to_neighbour` (see
[Windowing and merging](#windowing-and-merging)).

**Why it exists.** Nothing in this service produced a `ProcessingIssue` before, and
neither of the two places the reason was written reaches a user:

- `DocumentClassification.metadata` is copied onto the `Page` object with
  `setattr`, and `Page` has no `metadata` field — so it is absent from
  `Document.to_dict()` and never survives the Step Functions hop or reaches
  DynamoDB;
- the matching `document.errors` line is read only inside
  `processresults_function`'s `Status.FAILED` branch, which a document that
  completes never enters.

So a page whose classification failed after retries became `unclassified`, its
section took extraction's empty-schema route, and the document finished green —
which is the same defect as `#1006` one stage upstream.

**Why the section and not the document.** `ProcessingIssues` is a field of
`Section` in the API schema; the document carries only `ProcessingIssueCount`. A
document-level issue would raise that count and then have no text to show for it.

| `metadata` key | `unclassified_reason` | Issue code | Severity | Reached from |
|---|---|---|---|---|
| `error` | `no_content`, `page_empty` true or absent | `classification_page_no_content` | warning | `classify_page_bedrock` |
| `error` | `no_content`, `page_empty` false | `classification_failed` | error | `classify_page_bedrock` (a read failed or an artifact is missing) |
| `error` | `failed` (the default) | `classification_failed` | error | `classify_page_sagemaker` |
| `error` | `no_content`, `page_empty` true | `classification_page_no_content` | warning | `_blank_packet_document`, for a text-only packet whose every page OCR read as blank |
| `error` (a content-filter block) | `failed` | `classification_failed` | error | `_classify_pages_multimodal`, for a page whose Bedrock reply a content filter withheld (`_content_filtered_page_result`) |
| `validation_error` | — | `classification_invalid_class_fallback` | warning | `classify_page_bedrock` |

The message is chosen per section after the sections are built. When the class the
page's own result carried (`unclassified`, or the fallback class) is not the class
its section ended up with, it says the page took the section's class and names it,
because that page is extracted against the section's schema; when the section's
class is not in `valid_doc_types` it says instead that there was no schema and
nothing was extracted, and when the section's class is excluded from processing it
says that and that nothing was extracted (this runs before `_mark_excluded_sections`,
so it reads the class's `excluded` flag itself; the ordinary fallback wording, which
says extraction ran against the fallback's schema, is replaced the same way). Relabelling happens under `sectionSplitting: disabled`, whose
one section gives every page the winning class, and on a document-name regex match,
where `_pin_page_class` overwrites every page's class before splitting and keeps the
class it had in `metadata["class_before_pin"]` (`CLASS_BEFORE_PIN_KEY`), which the
comparison reads. It is the comparison, not the setting, that picks the wording, so a
disabled document whose pages all failed, or whose fallback class won the vote, gets
the ordinary wording.

**The zero-inference short-circuits report an empty page too.** A document-name
regex match, or a single-class configuration, under a `sectionSplitting` that needs
no boundary signal goes to `_create_single_class_sections` and calls no model. There
`_short_circuit_empty_pages` reads each page's text, but only where
`classify_page_bedrock` would have reported the page (Bedrock backend, combined
strategy, page granularity, images resolved off; under `maxPagesForClassification`, only the sample `_limit_pages_for_classification` picks, reusing the reads it made to pick it), and gives a blank page the same
`no_content` metadata with `class_before_pin` set to `unclassified`, so the
recorder words it as a page given the asserted class. A failed read or a missing
text URI is logged and not reported, and does not fail the document. Everywhere
else the short-circuits still read nothing.

**A text-only packet that OCR read as entirely blank completes the same way.** A
packet call is never sent when no page has text and images are off, because every
page would be the placeholder `[No text content for page N]`. `_packet_text_verdict`
decides what happens instead, for the combined call and for the split-then-classify
splitting call alike. It reads every page's text to decide, and returns that text, so
the packet call, the splitting call and section classification send it rather than
reading each page again. A page whose read failed is therefore not retried by those
calls: they send its `[Error loading page N content]` placeholder. With `ocr.backend: none`, or when any page's text could not be
read (no `parsed_text_uri`, or the read failed), the document fails, with a message
naming the cause. Otherwise a real OCR backend read every page and found nothing,
which is what a blank fax looks like: `_blank_packet_document` gives each page the
result `classify_page_bedrock` gives a blank page (`_create_unclassified_result` with
`no_content` and `page_empty` true, pinned by `_pin_page_class` under a document-name
regex match), builds sections through `_apply_section_splitting_strategy`, and lets
this recorder put the warning on them, with no model call and nothing in
`document.errors`. The backend is the only signal: OCR with `ocr.backend: none` and
Textract on a blank page both write `{"text": ""}`. Under split-then-classify the
shortcut also skips section classification, so it is taken only when that call sends
no images either. When section classification does send images, labelling the pages
without it would discard evidence the configuration asks for, and the text-only
splitting call cannot give it segments, so the document fails with a message naming
the splitting call's `modality.images`.

`_create_unclassified_result` sets `unclassified_reason`, defaulting to `failed` so
a call site added later is loud rather than quiet by omission.

**On the Bedrock backend's page path `classification_failed` comes from two
cases: a page that could not be read, and a content-filter block.** A no-content
result whose `page_empty` is false gets the error code, because the page may have
content nobody looked at. The four default-reason call sites of
`_create_unclassified_result` are in `classify_page_sagemaker`. `classify_page_bedrock` re-raises from its `except`, and
for any error but one the thread-pool handler that catches it does not append the
page to `all_page_results`, so this function never sees it. No signal is lost — that
path marks the document `FAILED`, and `document.errors` *is* read on a failed
document. The one exception is a reply Amazon Bedrock's content filter withheld
(`bedrock_utils.is_content_filter_block`): the handler builds an unclassified result
for that page with the block as its `error`,
appends it to `all_page_results`, and keeps it out of `document.errors` and
`failed_page_exceptions`, so the page's section carries the error and the rest of the
document completes. Retrying the step would send the same page to the same filter.
Two cases keep failing the document instead: a document-name class pin
(`forced_class`), where `unclassified` would split the asserted document around
the page, and a page-limited sample (`content_filter_fails_document=True` from
`classify_document`), because `_apply_limited_classification_to_all_pages` rebuilds
the sections and carries only `document.errors` across, so an issue on the sample
would be lost and the block recorded nowhere.
Split-then-classify treats a blocked section classification call the same way in
`_classify_segments`: the segment is labelled `unclassified` and gets the issue, and
the block is not added to the errors that fail the document. A blocked packet window
or splitting call is not covered: its pages belong to no segment, so there is no unit
to mark, and the failure still fails the document.
Note that a test mocking `classify_page`'s **return value** cannot surface this,
since a returned unclassified result is SageMaker-shaped by construction.

Severity is what keeps the signal usable: an error indicator on most documents is
one nobody reads. The fallback case is the commonest of the three, because it is
where a page the model cannot place ends up, and a class *was* assigned — just not
the model's. `classification_page_no_content` needs **both** the page's OCR text and
its page image to be unusable (`classify_page_bedrock` checks both), so a blank page
that still has an image does not land there. With `modality.images` off the image is
never loaded, so every page without OCR text does, and the `error` text says images
are not sent rather than pointing at a missing image.

⚠️ **A genuinely empty page is kept out of `document.errors`.** `classify_page_bedrock`
sets `metadata["page_empty"]` only when the page's text was read, is empty, and
images are not sent. Text that is only whitespace counts as empty, since OCR of a
blank sheet often yields line breaks rather than `""`, and with images on a page
whose text is only whitespace is still classified from its image. An empty page
still carries `metadata["error"]`, which is what
this function keys on, but `_classify_pages_multimodal` does not copy it into
`document.errors`: `processresults` fails the whole document on any entry there, so
one blank separator sheet in a text-only configuration used to discard the
classification of every other page. The page stays `unclassified`, and extraction
takes the empty-schema route for its section. Every other `no_content` page — a text
or image read that raised, a missing text URI, or images on with no image — still
reaches `document.errors` and fails the document, because that page may have content
nobody looked at; its `error` text names the read that failed.

One issue per (section, cause) with the page IDs listed, so a 50-page run of
unclassifiable pages does not produce 50 identical rows. The write replaces only
this stage's issues **of the same code**, because the DynamoDB writer replaces the
whole section map: a failed page and an unclassifiable page in one section are two
different facts and neither may evict the other.

Two bounds on the `root_cause`, both because the text is model output or a service
error message and the issue rides to DynamoDB inside the section map — whose 400 KB
item ceiling the assessment path guards explicitly while
`serialize_processing_issues` truncates nothing. Each page's detail is capped at
`_MAX_ISSUE_DETAIL_CHARS`, and at most `_MAX_ISSUE_DETAILS` **distinct** details are
rendered, with a count for the remainder. The details are tracked **per page**, not
per code: two pages can fail the same way for different reasons, and keeping only
the first detail made every section's `root_cause` blame one of them for all of
them — which listing the affected page ids beside it turns from a vague message into
an actively wrong one.

No CloudWatch metric is published from here — see
[`docs/classification.md`](../../../../docs/classification.md#pages-classification-could-not-classify)
for the reasoning and the operator-facing table.

## Usage Example

### Using with Bedrock LLMs (Default)

```python
from idp_common import classification, get_config
from idp_common.models import Document

# Load configuration
config = get_config()

# Initialize classification service with Bedrock backend
service = classification.ClassificationService(
    region="us-east-1",
    config=config,
    backend="bedrock"  # This is the default
)

# Create or get a Document object
document = Document(
    id="doc-123",
    input_bucket="input-bucket",
    input_key="document.pdf",
    output_bucket="output-bucket",
    pages={
        "1": {
            "page_id": "1",
            "parsed_text_uri": "s3://bucket/document/pages/1/result.json",
            "image_uri": "s3://bucket/document/pages/1/image.jpg",
            "raw_text_uri": "s3://bucket/document/pages/1/rawText.json"
        }
    }
)

# Classify the document - updates the Document object directly
document = service.classify_document(document)

# Document now contains classification results
print(f"Document has {len(document.sections)} sections")
for section in document.sections:
    print(f"Section {section.section_id}: {section.classification}")
    print(f"Pages: {section.page_ids}")
```

### Using with SageMaker UDOP Models

```python
import os

from idp_common import classification, get_config
from idp_common.models import Document

# The SageMaker backend reads its endpoint name from the SAGEMAKER_ENDPOINT_NAME
# environment variable, not from the configuration, and raises ValueError at
# construction when it is unset.
os.environ["SAGEMAKER_ENDPOINT_NAME"] = "udop-classification-endpoint"
config = get_config()

# Initialize classification service with SageMaker backend
service = classification.ClassificationService(
    region="us-east-1",
    config=config,
    backend="sagemaker"
)

# Create or get a Document object
document = Document(
    id="doc-123",
    input_bucket="input-bucket",
    input_key="document.pdf",
    output_bucket="output-bucket",
    pages={
        "1": {
            "page_id": "1",
            "parsed_text_uri": "s3://bucket/document/pages/1/result.json",
            "image_uri": "s3://bucket/document/pages/1/image.jpg",
            "raw_text_uri": "s3://bucket/document/pages/1/rawText.json"
        }
    }
)

# Classify the document using SageMaker
document = service.classify_document(document)

# Access classification results from the Document
print(f"Document status: {document.status}")
for page_id, page in document.pages.items():
    print(f"Page {page_id} classified as: {page.classification}")
```

### Legacy Method (Still Supported)

```python
# Classify a single page
page_result = service.classify_page(
    page_id="1",
    text_uri="s3://bucket/document/pages/1/result.json",
    image_uri="s3://bucket/document/pages/1/image.jpg"
)

# Print the classification result
print(f"Page classified as: {page_result.classification.doc_type}")

# Classify multiple pages concurrently
pages = {
    "1": {"parsedTextUri": "s3://bucket/document/pages/1/result.json", "imageUri": "s3://bucket/document/pages/1/image.jpg"},
    "2": {"parsedTextUri": "s3://bucket/document/pages/2/result.json", "imageUri": "s3://bucket/document/pages/2/image.jpg"}
}

result = service.classify_pages(pages)

# Print the sections
for section in result.sections:
    print(f"Section {section.section_id}: {section.classification.doc_type}")
    for page in section.pages:
        print(f"  - Page {page.page_id}")

# Convert to dictionary for API response
api_response = result.to_dict()
```

## Configuration

The classification service uses the following configuration structure. Each class
is a JSON Schema whose `x-aws-idp-document-type` is the class name. The Bedrock
model is set per call (here `classification.combined.llm.model`); there is no
top-level model key. The SageMaker backend takes its endpoint name from the
`SAGEMAKER_ENDPOINT_NAME` environment variable rather than from the configuration.

```json
{
  "classes": [
    {
      "$schema": "https://json-schema.org/draft/2020-12/schema",
      "$id": "invoice",
      "x-aws-idp-document-type": "invoice",
      "type": "object",
      "description": "An invoice that specifies an amount of money to be paid.",
      "properties": {}
    },
    {
      "$schema": "https://json-schema.org/draft/2020-12/schema",
      "$id": "financial_statement",
      "x-aws-idp-document-type": "financial_statement",
      "type": "object",
      "description": "Documents that summarize financial performance, such as income statements, balance sheets, or cash flow statements.",
      "properties": {}
    }
  ],
  "classification": {
    "strategy": "combined",
    "combined": {
      "granularity": "page",
      "page": {
        "system_prompt": "You are a document classification expert...",
        "task_prompt": "Classify the following document into one of these types: {CLASS_NAMES_AND_DESCRIPTIONS}...\n\nDocument text:\n{DOCUMENT_TEXT}"
      },
      "llm": {
        "model": "us.amazon.nova-2-lite-v1:0",
        "temperature": 0,
        "top_k": 5
      }
    },
    "document_shape": {
      "sectionSplitting": "llm_determined" // "llm_determined" (default) | "page" | "disabled" - see "Section splitting values"
    }
  }
}
```

## Integration with Lambda Functions

### Using with Bedrock Backend

```python
from idp_common import classification, get_config
from idp_common.models import Document, Status

def handler(event, context):
    # Extract document from event
    document = Document.from_dict(event["OCRResult"]["document"])
       
    # Initialize classification service
    config = get_config()
    service = classification.ClassificationService(config=config) 
    
    # Classify document
    document = service.classify_document(document)
    
    # Return response
    return {
        "document": document.to_dict()
    }
```

### Using with SageMaker Backend

```python
from idp_common import classification, get_config
from idp_common.models import Document, Status

def handler(event, context):
    # Extract document from event
    document = Document.from_dict(event["OCRResult"]["document"])
    
    # The SageMaker backend reads the endpoint name from the
    # SAGEMAKER_ENDPOINT_NAME environment variable set on the function.
    config = get_config()
    
    # Initialize classification service with SageMaker backend
    service = classification.ClassificationService(
        config=config,
        backend="sagemaker"
    )
    
    # Classify document using SageMaker
    document = service.classify_document(document)
    
    # Return response
    return {
        "document": document.to_dict()
    }
```

## Data Models

- `DocumentType`: Definition of a document type with name and description
- `DocumentClassification`: Classification result with document type and an optional confidence (`None` = not scored)
- `PageClassification`: Classification result for a single page
- `DocumentSection`: A section of consecutive pages with the same classification
- `ClassificationResult`: Overall result of a classification operation
- `Document`: Core document data model used throughout the IDP pipeline

## DynamoDB Caching for Resilient Classification

The classification service now supports optional DynamoDB caching to improve efficiency and resilience when processing documents with multiple pages. This feature addresses throttling scenarios where some pages succeed while others fail, avoiding the need to reclassify already successful pages on retry.

### How It Works

1. **Cache Check**: Before processing, the service checks for cached classification results for the document
2. **Selective Processing**: Only pages without cached results are classified
3. **Exception-Safe Caching**: Successful page results are cached even when other pages fail
4. **Retry Efficiency**: Subsequent retries only process previously failed pages

### Configuration

#### Via Constructor Parameter
```python
from idp_common import classification, get_config

config = get_config()
service = classification.ClassificationService(
    region="us-east-1",
    config=config,
    backend="bedrock",
    cache_table="classification-cache-table"  # Enable caching
)
```

#### Via Environment Variable
```bash
export CLASSIFICATION_CACHE_TABLE=classification-cache-table
```

```python
# Cache table will be automatically detected from environment
service = classification.ClassificationService(
    region="us-east-1",
    config=config,
    backend="bedrock"
)
```

### DynamoDB Table Schema

The cache uses the following DynamoDB table structure:

- **Primary Key (PK)**: `classcache#{document_id}#{workflow_execution_arn}`
- **Sort Key (SK)**: `none`
- **Attributes**:
  - `page_classifications` (String): JSON-encoded successful page results
  - `cached_at` (String): Unix timestamp of cache creation
  - `document_id` (String): Document identifier
  - `workflow_execution_arn` (String): Workflow execution ARN
  - `ExpiresAfter` (Number): TTL attribute for automatic cleanup (24 hours)

#### Example DynamoDB Item
```json
{
  "PK": "classcache#doc-123#arn:aws:states:us-east-1:123456789012:execution:MyWorkflow:abc-123",
  "SK": "none",
  "page_classifications": "{\"1\":{\"doc_type\":\"invoice\",\"confidence\":null,\"metadata\":{\"metering\":{...}},\"image_uri\":\"s3://...\",\"text_uri\":\"s3://...\",\"raw_text_uri\":\"s3://...\"},\"2\":{...}}",
  "cached_at": "1672531200",
  "document_id": "doc-123",
  "workflow_execution_arn": "arn:aws:states:us-east-1:123456789012:execution:MyWorkflow:abc-123",
  "ExpiresAfter": 1672617600
}
```

### Benefits

- **Cost Reduction**: Avoids redundant API calls to Bedrock/SageMaker for already-classified pages
- **Improved Resilience**: Handles partial failures gracefully during concurrent processing
- **Faster Retries**: Subsequent attempts only process failed pages, not the entire document
- **Automatic Cleanup**: TTL ensures cache entries don't accumulate indefinitely
- **Thread Safety**: Safe for concurrent page processing within the same document

### Example: Resilient Processing Flow

```python
from idp_common import classification, get_config
from idp_common.models import Document

config = get_config()
service = classification.ClassificationService(
    region="us-east-1",
    config=config,
    backend="bedrock",
    cache_table="classification-cache-table"
)

# Create document with 5 pages
document = Document(
    id="doc-123",
    workflow_execution_arn="arn:aws:states:us-east-1:123456789012:execution:MyWorkflow:abc-123",
    pages={
        "1": {...},
        "2": {...},
        "3": {...},
        "4": {...},
        "5": {...}
    }
)

try:
    # First attempt: pages 1,2,4 succeed, pages 3,5 fail due to throttling
    document = service.classify_document(document)
except Exception as e:
    # Pages 1,2,4 are cached automatically before exception is raised
    print(f"Classification failed: {e}")

try:
    # Retry: only pages 3,5 are processed (1,2,4 loaded from cache)
    document = service.classify_document(document)
    print("Document classified successfully on retry")
except Exception as e:
    print(f"Retry failed: {e}")
```

### Cache Lifecycle

1. **Creation**: Cache entries are created when `classify_document()` completes successfully or encounters exceptions
2. **Retrieval**: Cache is checked at the start of each `classify_document()` call
3. **Update**: Cache entries are updated with new successful results from each processing attempt
4. **Expiration**: Entries automatically expire after 24 hours via DynamoDB TTL

### Important Notes

- Caching only applies to the `classify_document()` method, not individual `classify_page()` calls
- Cache entries are scoped to specific document and workflow execution combinations
- Only successful page classifications (without errors in metadata) are cached
- The cache is transparent - existing code continues to work without modifications

## Backend Options

### Bedrock Backend

The Bedrock backend uses Amazon Bedrock LLMs to classify documents:

- Supports multiple model options (Claude, Titan, etc.)
- Works with both text and image content 
- Uses natural language understanding for classification
- Configurable system prompts and parameters

### SageMaker Backend

The SageMaker backend uses custom UDOP (Unified Document Processing) models:

- Uses vision-language models specifically trained for document understanding
- Requires both image and raw text URIs to be available
- Better performance for document-specific classification tasks
- Requires a deployed SageMaker endpoint

## Few Shot Example Feature

The classification service supports few shot learning through example-based prompting. This feature allows you to provide concrete examples of documents with their expected classifications and attribute extractions, significantly improving model accuracy and consistency.

### Overview

Few shot examples work by including reference documents with known classifications and expected attribute values in the prompts sent to the AI model. This helps the model understand the expected format and accuracy requirements for your specific use case.

### Configuration

Few shot examples are configured in the document class definitions within your configuration file:

```yaml
classes:
  - name: letter
    description: "A formal written correspondence..."
    attributes:
      - name: sender_name
        description: "The name of the person who wrote the letter..."
      # ... other attributes
    examples:
      - x-aws-idp-class-prompt: "This is an example of the class 'letter'"
        name: "Letter1"
        x-aws-idp-attributes-prompt: |
          expected attributes are:
              "sender_name": "Will E. Clark",
              "sender_address": "206 Maple Street P.O. Box 1056 Murray Kentucky 42071-1056",
              "recipient_name": "The Honorable Wendell H. Ford",
              # ... other expected attributes
        x-aws-idp-image-path: "config_library/unified/few_shot_example/example-images/letter1.jpg"
      - x-aws-idp-class-prompt: "This is an example of the class 'letter'" 
        name: "Letter2"
        x-aws-idp-attributes-prompt: |
          expected attributes are:
              "sender_name": "William H. W. Anderson",
              # ... other expected attributes
        x-aws-idp-image-path: "config_library/unified/few_shot_example/example-images/letter2.png"
```

### Configuration Parameters

Each few shot example includes:

- **x-aws-idp-class-prompt**: A description identifying this as an example of the document class
- **name**: A unique identifier for the example (for reference and debugging)
- **x-aws-idp-attributes-prompt**: The expected attribute extraction results in a structured format
- **x-aws-idp-image-path**: Path to example document image(s) - supports single files, local directories, or S3 prefixes

#### Image Path Options

The `x-aws-idp-image-path` field now supports multiple formats for maximum flexibility:

**Single Image File (Original functionality)**:
```yaml
x-aws-idp-image-path: "config_library/unified/few_shot_example/example-images/letter1.jpg"
```

**Local Directory with Multiple Images (New)**:
```yaml
x-aws-idp-image-path: "config_library/unified/few_shot_example/example-images/"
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

Classification examples and the embeddings labeler resolve image paths through the
same check as extraction (`_get_image_files_from_path` in
`idp_common.utils.few_shot_example_builder`): with `CONFIGURATION_BUCKET` set, an
`s3://` path must be in that bucket and a key or folder must be a non-empty
canonical relative path; inside Lambda with no `CONFIGURATION_BUCKET` every `s3://`
path is refused; a `ROOT_DIR` path must resolve inside `ROOT_DIR`. A refused path
becomes a text-only example (the labeler skips it). See
[Where example images may be read from](../../../../docs/few-shot-examples.md#where-example-images-may-be-read-from).

### Benefits

Using few shot examples provides several advantages:

1. **Improved Accuracy**: Models perform better when given concrete examples
2. **Consistent Formatting**: Examples help ensure consistent output structure
3. **Domain Adaptation**: Examples help models understand domain-specific terminology
4. **Reduced Hallucination**: Examples reduce the likelihood of made-up data
5. **Better Edge Case Handling**: Examples can demonstrate how to handle unusual cases

### Best Practices

When creating few shot examples:

#### 1. Quality over Quantity
- Use 1-3 high-quality examples per document class
- Ensure examples are representative of real-world documents
- Include diverse examples that cover different variations

#### 2. Clear and Complete Examples
```yaml
# Good example - specific and complete
x-aws-idp-attributes-prompt: |
  expected attributes are:
      "invoice_number": "INV-2024-001",
      "invoice_date": "01/15/2024",
      "vendor_name": "ACME Corp",
      "total_amount": "$1,250.00"

# Avoid incomplete examples
x-aws-idp-attributes-prompt: |
  expected attributes are:
      "invoice_number": "INV-2024-001"
      # Missing other important attributes
```

#### 3. Handle Null Values Appropriately
```yaml
x-aws-idp-attributes-prompt: |
  expected attributes are:
      "sender_name": "John Smith",
      "cc": null,  # Explicitly show when fields are not present
      "reference_number": null
```

#### 4. Use Realistic Examples
- Choose examples that represent typical documents in your use case
- Include examples with both common and edge case scenarios
- Ensure image quality is good and text is clearly readable

### Usage with Classification Service

The few shot examples are automatically integrated when using the classification service:

```python
from idp_common import classification, get_config
from idp_common.models import Document

# Load configuration with few shot examples
config = get_config()

# Initialize service - few shot examples are automatically used
service = classification.ClassificationService(
    region="us-east-1", 
    config=config
)

# Examples are automatically included in prompts during classification
document = service.classify_document(document)
```

The service automatically:
1. Loads few shot examples from the configuration
2. Includes them in classification prompts using the `{FEW_SHOT_EXAMPLES}` placeholder
3. Formats examples appropriately for both classification and extraction tasks

The shipped default `classification.combined.page.task_prompt`
(`config/system_defaults/prompts/classification/combined.page.task_prompt.txt`,
referenced from `base-classification.yaml`) **already contains
`{FEW_SHOT_EXAMPLES}`**, positioned after `<document-types>` and before
`<<CACHEPOINT>>` (examples are static per config, so they belong in the cacheable
prefix — which matters here because classification runs per page). Defining
`x-aws-idp-examples` on a class is therefore enough; a config that supplies its own
`task_prompt` must include the placeholder itself, exactly once.

Classification uses each example's `x-aws-idp-class-prompt` (legacy alias:
`classPrompt`) plus `x-aws-idp-image-path`; examples whose class-prompt is empty are
skipped, and with no examples at all the placeholder contributes nothing. Unlike
extraction, classification includes examples from **all** classes, not just one.

### Example Configuration Structure

Here's a complete example showing how few shot examples integrate with document class definitions:

```yaml
classes:
  - name: email
    description: "A digital message with email headers..."
    attributes:
      - name: from_address
        description: "The email address of the sender..."
      - name: to_address  
        description: "The email address of the primary recipient..."
      - name: subject
        description: "The topic of the email..."
      - name: date_sent
        description: "The date and time when the email was sent..."
    examples:
      - x-aws-idp-class-prompt: "This is an example of the class 'email'"
        name: "Email1"
        x-aws-idp-attributes-prompt: |
          expected attributes are: 
             "from_address": "john.doe@company.com",
             "to_address": "jane.smith@client.com", 
             "subject": "FW: Meeting Notes 4/20",
             "date_sent": "04/18/2024"
        x-aws-idp-image-path: "config_library/unified/few_shot_example/example-images/email1.jpg"

classification:
  combined:
    page:
      task_prompt: |
        Classify this document into exactly one of these categories:
    
        {CLASS_NAMES_AND_DESCRIPTIONS}
    
        <few_shot_examples>
        {FEW_SHOT_EXAMPLES}
        </few_shot_examples>
    
        <document_ocr_data>
        {DOCUMENT_TEXT}
        </document_ocr_data>
```

### Optional `{CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS}` placeholder

In addition to the standard `{CLASS_NAMES_AND_DESCRIPTIONS}` placeholder,
classification prompts support an opt-in
`{CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS}` placeholder that expands
to each class's name, description, **and** the schema attribute names
(extraction fields) declared for that class. This gives the classifier
extra disambiguation signal in domains where multiple classes share
similar names but have very different extraction schemas (e.g.
`appraisal_report` vs `inspection_report`).

- **Page-granularity** prompts get an XML-tagged listing.
- **Packet-granularity** prompts get a three-column markdown table
  (`type | description | attributes`). Split-then-classify section classification uses
  the packet builders, so it gets the table too.
- The placeholder is fully **opt-in** — token usage and cost are
  unchanged for users who don't reference it. The library only
  substitutes placeholders that actually appear in the template.
- Per-class attribute counts are soft-capped at
  `ClassificationService.MAX_ATTRIBUTES_PER_CLASS` (default 50) to
  prevent pathologically large schemas from bloating prompts.
- Groups and list-item shapes declared as a local `$ref` into the class's
  `$defs` (what the UI's schema editor emits) are dereferenced via
  `idp_common.config.schema_utils.deref_schema` before their `type` is
  read, so they contribute their child names just like an inline group.
  Unresolvable refs degrade to the property name; a recursive definition is
  walked until it re-enters itself, and the re-entered member becomes a leaf.
- The walk itself stops at `_MAX_WALK_NAMES` (10 x the soft cap above).
  `MAX_ATTRIBUTES_PER_CLASS` truncates the walk's *result*, so it cannot bound
  the walk — and because a `$defs` definition can be re-entered on every
  sibling branch, dereferencing lets a ~2 KB schema expand to hundreds of
  thousands of names. Hitting the ceiling logs a warning.
- `PromptPreview.tsx` in the Web UI carries a deliberate port of this walk
  (`getAttributeNamesForClass` + `derefSchema`) so the prompt preview matches
  what the backend builds. Change both together; the TS tests mirror the
  Python expectations case for case.

Example:

```yaml
classification:
  combined:
    page:
      task_prompt: |
        Classify this page using the schema attribute names as a
        disambiguation signal:

        {CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS}

        Document text:
        {DOCUMENT_TEXT}

        Respond with JSON: {"class": "...", "document_boundary": "start|continue"}
```

See [`docs/classification.md`](../../../../docs/classification.md) for
schema-walking rules, rendered output examples, and recommended use
cases. Tracked in GitHub issue #262.

### Troubleshooting

Common issues and solutions:

1. **Images Not Found**: Ensure image paths are correct and files exist
2. **Inconsistent Results**: Review example quality and ensure they're representative
3. **Poor Performance**: Consider adding more diverse examples or improving example quality
4. **Format Errors**: Ensure x-aws-idp-attributes-prompt follows exact JSON-like format expected by your prompts

## Future Enhancements

- ✅ Support for SageMaker UDOP models
- ✅ Direct integration with Document data model
- ✅ Improved error handling and retry mechanisms
- ✅ Few shot example support for improved accuracy
- 🔲 Better confidence score estimation
- 🔲 More advanced document structure analysis
- 🔲 Support for additional classification backends (custom models)
- 🔲 Multi-model classification for improved accuracy
- 🔲 Dynamic few shot example selection based on document similarity
