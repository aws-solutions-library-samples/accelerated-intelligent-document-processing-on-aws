Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Image Module

The Image module provides utilities for image processing, resizing, and format conversion used across the IDP pipeline.

## Overview

This module handles image preparation for multimodal LLM prompts and OCR processing. It supports loading images from S3 URIs or raw bytes, resizing while preserving aspect ratios, and formatting images for the Amazon Bedrock API.

## Public Functions

| Function | Description |
|----------|-------------|
| `resize_image(image_data, target_width, target_height, allow_upscale)` | Resize image bytes while preserving aspect ratio |
| `prepare_image(image_source, target_width, target_height, allow_upscale)` | Load image from S3 URI or bytes, then resize |
| `apply_adaptive_binarization(image_data)` | Apply adaptive binarization for OCR preprocessing |
| `prepare_bedrock_image_attachment(image_data)` | Format image bytes as a Bedrock API content block — fits the image to Bedrock's per-image limits first |
| `fit_image_to_bedrock_limit(image_data, max_encoded_bytes, max_dimension, log_fit, max_aspect_ratio, image_label)` | Pad an image to inside the aspect ratio limit, then downscale it until its **base64-encoded** size and dimensions fit Bedrock's limits; returns `(bytes, ImageFit | None)` |
| `aspect_ratio(width, height)` | Long side over short side, the figure `BEDROCK_IMAGE_MAX_ASPECT_RATIO` is compared with |
| `fit_images_in_request(messages)` | Apply Bedrock's **many-image** dimension cap across a whole Converse request, in place; returns the number of images downscaled |
| `fit_request_image_payload(messages, max_encoded_bytes)` | Hold a whole Converse request's images under Bedrock's **total request size**, in place, re-encoding them in bounded steps; raises `RequestImagePayloadTooLarge` naming the byte budget when it cannot; returns a `PayloadFit` or None |
| `reduce_image_payload(images, max_encoded_bytes, images_per_request, fixed_encoded_bytes)` | The same bounded re-encode over a list of image bytes, measured on the `images_per_request` largest; never raises; returns `(new list, PayloadFit | None)` |
| `request_image_encoded_bytes(messages)` | Base64-encoded bytes of the image and document payloads in one Converse request |
| `count_request_image_blocks(messages)` | How many blocks in a Converse request count against the many-image threshold (`image` **and** `document`, at any `toolResult` depth) |
| `max_dimension_for_image_count(image_count)` | The per-image dimension cap that applies to a request carrying `image_count` image blocks (8,000 px, or 2,000 px above 20) |
| `bedrock_image_format(image_data)` | The Bedrock `format` string for these bytes (`jpeg`/`png`/`gif`/`webp`); raises `ValueError` otherwise |
| `base64_encoded_size(raw_size)` | Bytes a payload occupies once base64-encoded — the number Bedrock compares against its limit |
| `pdf_pages.load_page_for_render(pdf_document, page_index)` | Load a PDF page so its filled-in form values appear when rendered: flattens form fields and annotations, then reloads the page |

## Usage

### Resize an Image

```python
from idp_common.image import resize_image

# Resize image bytes to target dimensions (preserves aspect ratio)
resized_bytes = resize_image(
    image_data=original_bytes,
    target_width=1200,
    target_height=1600,
    allow_upscale=False  # Only downscale
)
```

### Load and Prepare from S3

```python
from idp_common.image import prepare_image

# Load from S3 URI and resize
image_bytes = prepare_image(
    image_source="s3://bucket/pages/1/image.jpg",
    target_width=1200,
    target_height=1600
)
```

### Prepare for Bedrock API

```python
from idp_common.image import prepare_bedrock_image_attachment

# Format image for Bedrock multimodal prompt
attachment = prepare_bedrock_image_attachment(image_bytes)
# Returns: {"image": {"format": "jpeg", "source": {"bytes": ...}}}
```

### Bedrock's per-image limit is enforced post-base64 (#778)

Bedrock rejects a single image over **5 MiB** and measures the **base64-encoded**
payload, so the raw budget is **3.75 MiB** (`BEDROCK_IMAGE_MAX_RAW_BYTES` =
3,932,160). A 4 MB PNG is 5.3 MB encoded and fails the whole request with
`ValidationException: image exceeds 5 MB maximum`. Converse also rejects images over
**8,000 px** on a side (`BEDROCK_IMAGE_MAX_DIMENSION`), for every model it routes.

`prepare_bedrock_image_attachment` — the one function every Bedrock image
attachment in the pipeline passes through — fits the image first, so no caller can
emit an oversize image. Callers that want the reduction recorded call the fit
themselves and persist the returned `ImageFit`; extraction does this per page in
`_load_document_images` and writes `metadata.image_downscale` on the section.

```python
from idp_common.image import fit_image_to_bedrock_limit

fitted, fit = fit_image_to_bedrock_limit(page_bytes)
if fit is not None:          # None = already within budget, bytes returned unchanged
    audit.append(fit.to_dict())   # original/final bytes, encoded bytes, size, format, passes, reason
```

The fit shrinks proportionally (LANCZOS, always from the original pixels at the
running scale so passes do not compound loss; bilevel and palette images are converted
first because Pillow would otherwise fall back to NEAREST) by the square root of the
byte ratio, aiming a little under the limit; lossless formats get two passes at their
own format before falling back to JPEG (quality 90, alpha flattened onto white). It raises `ValueError`
naming the sizes if the image still does not fit after nine passes, so the failure is
attributable rather than Bedrock's generic error. Bytes PIL cannot read pass through
unchanged; `prepare_bedrock_image_attachment` still raises its existing
"Unsupported image format" for those.


### A page beyond the aspect ratio limit is padded (#2435)

Amazon Nova rejects an image whose long side is more than 20 times its short side
(`The aspect ratio of the provided image must be a maximum of 20:1`), and every
resize here preserves the ratio, so no downscale can fix it.
`fit_image_to_bedrock_limit` therefore pads first (`_pad_to_aspect_ratio`): an image
beyond `BEDROCK_IMAGE_MAX_ASPECT_RATIO` gets white added to the far end of its short
side (the right of a tall page, the bottom of a wide one) until it is at 95% of the
limit (`_ASPECT_PAD_MARGIN`), and only then do the byte and pixel fits run.

- **Why the margin, and the top-up.** A proportional downscale rounds the short side
  down with `int()`, which raises the ratio slightly: unpadded, a 161x3220 page,
  exactly 20:1, capped at 2,000 px would come out 99x1999, which is 20.19:1. So the
  fit loop checks every image it resizes and, if the ratio is past 95% of the limit,
  pads it back to 95% before measuring its bytes. Whatever the function returns is
  therefore either unchanged (within the limit, nothing to fit) or within 95% of the
  limit, which also makes fitting it again a no-op — extraction and assessment fit a
  page on load and again at attachment, and the second fit must not change what
  `metadata.image_downscale` recorded.
- **Padded at the size that will be sent.** An image longer than `max_dimension` is
  downscaled to it first and padded at that size. Padding at full resolution would
  build an image about L²/19 pixels in area: past Pillow's decompression-bomb limit
  for a strip longer than about 58,000 px, which raises, and several times the
  memory below it.
- **Uniform, like the many-image cap.** It is applied for every model, because the
  only images it touches are more than 19 times as long as they are wide, which no
  ordinary page is, and a page within 20:1 that needs no downscale is not touched. Pass `max_aspect_ratio=None` to turn it off.
- **No content is lost, and no resolution.** The long side is the side the 8,000 px
  and 2,000 px caps and a model's own resize are measured on, so padding does not
  change it.
- **Formats and modes.** A JPEG page stays JPEG (quality 90); anything else is padded
  as PNG, so a GIF or WEBP page comes back as PNG and the declared `format` must be
  read from the bytes, which every caller here already does.
  `_normalise_mode_for_resize` converts bilevel and palette pages (so LANCZOS is
  used), rescales high-bit-depth greyscale into 8 bits (a direct conversion clips
  every value above 255 to white and blanks the page): `I;16` always, `I` and `F`
  when their values exceed 255, and `F` whose values all lie in 0..1 is scaled up
  from a fraction of white. Any other mode goes to RGB (in CMYK, Pillow's "white" is
  full ink). A transparent margin
  is never produced.
- **Always logged.** The padding is a `WARNING` even with `log_fit=False`, naming
  `image_label` when the caller passes one. Extraction (`_load_document_images`)
  and assessment (`process_document_section`) pass `"page <id>"`; the other callers
  log the sizes and the ratio only. A top-up after a downscale is logged the same
  way. The returned `ImageFit`'s `reason` names the padding (and a top-up), and
  `passes` counts the downscale to `max_dimension` when one ran.
- ⚠️ **Model-reported coordinates refer to the padded image.** A model asked for
  bounding boxes on a padded page (`geometry.mode: llm` or `llm_grounded`) reports
  them against the padded size; nothing maps them back.
- **The figure is unverified.** 20:1 is what the Nova rejection states. The Converse
  reference in botocore does not list an aspect ratio limit, and none has been
  measured here.
- **Not covered:** the discovery agent's own image compression
  (`discovery_agent.py`), the embedding-based classifier's image preparation, and
  the branch of `agentic_idp._prepare_prompt_content` that encodes a PIL image
  prompt directly. None of them calls this function.

### A request with MORE THAN 20 images caps every image at 2,000 px (#994)

The 8,000 px cap above is the single-image cap. A **second, stricter** cap applies
to the whole request once it carries more than 20 image blocks
(`BEDROCK_MANY_IMAGE_COUNT_THRESHOLD`): every image in it must then be within
**2,000 px** per side (`BEDROCK_MANY_IMAGE_MAX_DIMENSION`), or Bedrock rejects the
request with `image exceed max allowed size for many-image requests: 2000 pixels`.
On Bedrock, `document` blocks count toward the 20 alongside `image` blocks, and so
do images returned inside a `toolResult` (the agentic `view_image` tool).

Measured on 29 stored pages against `us.anthropic.claude-sonnet-5` in `us-west-2`:
2,001 px rejected, 2,000 px accepted at 117,035 input tokens — and the same pages
at 2,150 px accepted in a 5-image request. So the limit binds on the request's
image **count**, which a per-image guard structurally cannot see: every page is
individually legal and the request still fails. That is why
`fit_image_to_bedrock_limit` alone was not enough.

`fit_images_in_request(messages)` is where the cap is enforced, called from
`BedrockClient.invoke_model` immediately before the `converse` call — the only
point in the library that sees a complete request. It counts the blocks, decides
the cap with `max_dimension_for_image_count`, downscales what is over it, and
refreshes each block's declared `format` (a lossless image can come back as JPEG).
It is deliberately best-effort: an image it cannot fit is sent unchanged with a
warning rather than failing a request Bedrock might accept, and it logs one
aggregate line per request rather than one per image (`log_fit=False`).

The sweep **mutates a copy**. `invoke_model` is frequently handed the caller's own
`content` list (when no `<<CACHEPOINT>>` tag is present, `processed_content is
content`), so fitting in place would permanently downscale whatever the caller
holds — a cached few-shot example image, or a page-image list a later pass reuses
where the tighter cap does not apply. `_fit_request_images` therefore counts first
(`count_request_image_blocks`) and copies the request spine only when the cap
actually binds; `deepcopy` treats `bytes` as atomic, so the image payloads are
shared rather than duplicated. `fit_images_in_request` itself is documented as
in-place — the copy is the caller's responsibility.

Extraction additionally applies the cap at load time in `_load_document_images`,
where the reduction lands in `metadata.image_downscale`, and where it also covers
the agentic (Strands) path that builds its own requests and never passes through
`BedrockClient.invoke_model`.

**The thresholds differ by mode, because what counts is the number of images ONE
REQUEST carries, not the section's page count.**

| Configuration | Images per request | Clamps at |
|---|---|---|
| Simple (`mode: simple`) | the whole section | **21+ pages** |
| Advanced, **shipped defaults** (`max_concurrent_batches: 10`, `max_pages_per_shard: 5`) | the worse of the planner's two regimes, capped by `max_images_per_agent`, doubled | **~101+ pages** |
| Advanced, `max_concurrent_batches: 5` / `2` | same | ~51+ / ~21+ pages |
| Advanced, sharding off (`max_concurrent_batches: 1`) | `min(pages, max_images_per_agent)` — 20 by default — doubled | **11+ pages** |
| Advanced, a section that goes to one agent (within `single_agent_token_limit` and the page rules) | as sharding off: that section is not sharded | **11+ pages** |
| Advanced, `max_images_per_agent` ≤ 10 | at most 10, doubled | never |

The Advanced figure comes from `ExtractionService._agentic_images_per_request`, which
takes the worse of the shard planner's **two regimes** over the section's real per-page
OCR text: `max_pages_per_shard` while the page ceiling holds, and the largest range
`_rebalance_to_cap` returns once the repack fires (that function takes no token budget,
so it is exact). Three earlier attempts were all wrong. `min(pages, max_pages_per_shard)`
— the page cap is not a ceiling. `ceil(pages / max_concurrent_batches)` — the repack is
token-balanced, not page-balanced. And calling `plan_shards` under a deliberately huge
budget — the budget decides *whether* the repack fires at all, so a huge one can report
five where the real budget yields forty-one. When honouring the page cap would
need more shards than `max_concurrent_batches` allows, `_rebalance_to_cap` discards
those ranges and repacks into exactly that many **token-balanced** groups, so one
dense page can take a shard to itself and crowd the sparse pages into another. Note
`max_concurrent_batches` caps the shard *count*, so raising it lowers the images per
request and raises the threshold. `max_images_per_agent` is the only hard ceiling on
the attached count.

The doubling is pessimistic on purpose: clamping costs some resolution, a rejected
request costs the whole section.

Two limits of this uniform clamp, stated plainly:

- **It is applied to every model family, not just Claude.** The 2,000 px figure is
  measured on Claude; whether Nova, Grok or Astra enforce a many-image cap is not
  established either way. 2,000 px is legal everywhere, so clamping cannot cause a
  rejection that would not otherwise happen, whereas not clamping risks a hard
  failure on a family that does enforce it. The cost is some resolution on a
  >20-image non-Claude request.
- **On high-resolution-tier models it is a real reduction, not a free one.** The
  tier target for Claude 4.7+/Opus 5/Opus 5.5/Sonnet 5 is a ~2,576 px long edge (a
  4,784-patch cap), so 2,000 px sits about 20% below the resolution the model would
  otherwise have received, and costs roughly 15% of the image tokens — 15% fewer
  28 px patches is 15% less visual information. On standard-tier models (Sonnet 4.6,
  Haiku 4.5, the 3.x family) the tier target is ~1,568 px, so there the clamp
  genuinely costs nothing. **No extraction-accuracy A/B has been run either way**;
  if you process dense small print on a high-res-tier model and care more about
  accuracy than about the request succeeding unattended, set
  `image.target_width`/`target_height` so pages arrive under 2,000 px and keep
  requests at 20 images or fewer.

Two residual gaps this does not close:

- **Tool-result growth mid-loop is covered at the call, not here.** A small agentic
  request starts at 5 attached images; an agent that calls `view_image` 16 times in
  one conversation reaches 21 blocks, at which point the attached images are
  retroactively over the cap. The doubling covers one extra copy per page, not an
  arbitrary number, so `idp_common.utils.agent_request_size` applies
  `fit_images_in_request` to every request the agent sends (#2601).
- **Resumed agentic runs.** Sharding is skipped entirely when the run carries an
  `existing_data_model` or a `checkpoint_buffer`, so the whole section goes to one
  agent even with `max_concurrent_batches > 1`. The load-time estimate cannot see
  that, so a resumed run can carry more images than it predicted.
  `max_images_per_agent` still caps the attached count (at its default of 20; `0`
  means unlimited and removes that backstop), and the failure is a named
  `ExtractionImageRejected` rather than a wrong result.

### Total request size (#2567)

The caps above bound each image; Bedrock also bounds the total size of one
request, independently of its token count, and refuses a request over it with
`Input is too long for requested model` — the wording it uses for a context-window
overflow. So a long enough section crosses a limit at any per-image resolution,
and a model with a larger window does not help.

The figure comes from **one measurement, on one model in one Region**: 49 page
images of one scanned document sent to `us.anthropic.claude-sonnet-5-5` in
`us-east-1` at a fixed 1,544 x 2,000 px, varying only the JPEG quality. 31.1 MB of
base64 image data and below was accepted, at the same input token count every
time; 32.0 MB and above was rejected. #994's 29 pages of about 0.95 MB raw each
(27.7 MB raw, about 36.9 MB base64) were rejected with the same wording, which is
consistent with it. Amazon Nova documents a 25 MB total payload, which has not been
measured here, and no other family or Region has been measured.

`BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES` is therefore 25,000,000 base64 bytes,
applied to every family: at or under Nova's documented figure, and about 20% under
the measured Claude rejection, which leaves room for the request's text (prompt,
OCR text, schema), which the budget does not count. Re-measure before raising it.

`fit_request_image_payload` runs in `BedrockClient.invoke_model` immediately after
the many-image clamp, so it covers every stage that sends through the client:
classification, assessment, summarization, discovery, few-shot examples and Simple
extraction. A request within budget is measured without being copied. Over it, the
request spine is copied and the copy's images go down a bounded ladder, one rung
at a time, until they fit:

1. JPEG quality 80, 70, 60, then 50 at full pixel size, which keeps every page's
   token cost. On the measured document, quality 75 took 47.1 MB to 29.5 MB.
2. At quality 50, downscales to 85%, 70%, then 55% of each image's size.

Every rung re-encodes from the bytes the image arrived with, so losses do not
compound; an image whose re-encoding is not smaller is kept as it was; and an image
only ever shrinks, so the per-image and many-image caps still hold. A downscale that
would take a page past the aspect-ratio padding margin is skipped for that page.
`document` blocks count against the budget but are not re-encoded, and images
Bedrock fetches from S3 are not counted, because their bytes are not in the request.

A request still over budget after the last rung is **refused before it is sent**
with `RequestImagePayloadTooLarge` (defined in `idp_common.utils.bedrock_utils`, so
the matchers can recognise it without Pillow). Its message names the bytes, the
budget and the last rung tried. It is matched by type, never by wording:
`is_image_request_rejection` claims it, so no retry ladder spends its backoff on it,
`is_image_count_rejection` claims it, so classification splits the window as it does
for too many images, and `is_input_token_overflow` does not.

Extraction also applies the budget at load time, in
`ExtractionService._fit_page_image_payload`, so that each re-encoded page is
recorded in `metadata.image_downscale` and so that the agentic (Strands) path, which
does not go through the client, is covered. There it is measured on the pages **one
request** attaches: the whole section in Simple mode, and in Advanced mode the shard
planner's bound from `_agentic_images_per_request`, **not** doubled the way the
many-image cap doubles it. The many-image cap doubles because clamping to 2,000 px
costs little; re-encoding every page of every long section costs quality on requests
that never reach the limit, and no accuracy A/B has been run for it. An agent whose
`view_image` calls add pages to a long conversation can take a request over the
budget after it was sized, so `idp_common.utils.agent_request_size` applies
`fit_request_image_payload` to every request the agent sends, just before it is
sent, and refuses one it cannot fit with the same `RequestImagePayloadTooLarge`
(#2601). Within one call `reduce_image_payload` re-encodes each distinct image
object once per rung, however many times the request carries it, because a
conversation carries one page's bytes once per view of it. A load-time pool that
cannot be brought under budget is logged, not refused, because the images may not
be attached at all.

### Rendering filled-in PDF forms (#240, #1780)

A filled-in PDF can hold its values in two different places, and each needs
something different to render:

- **AcroForm fields** (Widget annotations) often store the value only in `/V`, with
  an appearance stream that is empty or stale. PDFium draws the value only when the
  document's form engine is initialised with `init_forms()` (#240).
- **Markup annotations** such as FreeText, written by "fill & sign" tools, carry a
  complete appearance stream and render without the form engine.

The two renderers that produce the pipeline's page images, the OCR service and the
BDA results processor, call `init_forms()` and then `load_page_for_render`, which flattens any page with a
form environment and **reloads it**. The reload is the important step. Flattening
moves the annotations into the page content, but the already-loaded page handle is
not refreshed, so rendering that handle shows neither the annotations nor the
merged content. Every FreeText value disappeared that way in a document that also
had an AcroForm dictionary (#1780), while widget values survived only because the
form engine still drew them.

```python
import pypdfium2 as pdfium
from idp_common.image.pdf_pages import load_page_for_render

pdf = pdfium.PdfDocument(pdf_bytes)
pdf.init_forms()               # must precede loading any page
for i in range(len(pdf)):
    page = load_page_for_render(pdf, i)
    image = page.render(scale=150 / 72).to_pil()
```

The discovery embedding service and the fine-tuning data utilities also render PDF
pages, and call neither, so AcroForm values held only in `/V` are absent from the
images they produce.

`tests/unit/ocr/test_pdf_form_rendering.py` renders one synthetic PDF per shape
through both production paths and checks the pixels, rather than asserting that
`flatten()` was called.

### Adaptive Binarization for OCR

```python
from idp_common.image import apply_adaptive_binarization

# Improve OCR accuracy with binarization
enhanced_bytes = apply_adaptive_binarization(image_bytes)
```

## Configuration

Image dimensions are configurable per service (OCR, classification, extraction, assessment). Empty strings preserve original resolution:

```yaml
classification:
  combined:
    llm:
      image:
        target_width: ""     # Preserve original (recommended for accuracy)
        target_height: ""

extraction:
  image:
    target_width: "1200"  # Resize for performance
    target_height: "1600"
```

## Related Documentation

- [OCR Image Sizing Guide](../../../../docs/ocr-image-sizing-guide.md) — Detailed image sizing guidance
