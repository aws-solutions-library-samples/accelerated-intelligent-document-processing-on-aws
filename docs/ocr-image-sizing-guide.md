---
title: "OCR Image Sizing Best Practices Guide"
description: "Optimizing image sizes for OCR processing"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# OCR Image Sizing Best Practices Guide

## Overview

The OCR service renders each page to an image, sends that image to the OCR
backend (Textract, Bedrock or BDA), and stores it for the LLM stages
(classification, extraction, assessment) and the UI to reuse.

Resolution is therefore an **accuracy** setting first and a resource setting
second. This guide explains the defaults and when to change them.

## Defaults

| Setting | Default | Role |
|---------|---------|------|
| `ocr.image.dpi` | `300` | Render resolution. The setting that actually controls fidelity. |
| `ocr.image.target_width` | `2600` | Out-of-memory ceiling. Does not bind for A4/Letter at 300 DPI. |
| `ocr.image.target_height` | `3600` | Out-of-memory ceiling. Does not bind for A4/Letter at 300 DPI. |

At these defaults an A4 page renders to 2482×3510 and a US Letter page to
2550×3300 — both at full 300 DPI, with the ceiling never applied. The ceiling
exists to bound memory on unusually large pages (e.g. Legal, plans), not to
reduce cost.

```yaml
ocr:
  image:
    # Nothing specified → 300 DPI, capped at 2600x3600
```

## The two knobs interact — read this before lowering either

`target_width`/`target_height` **cannot raise** resolution. The page is rendered
at `dpi` first, and images are never upscaled. Raising the ceiling without also
raising `dpi` is a no-op.

```yaml
ocr:
  image:
    dpi: 150            # A4 renders to 1240x1754 ...
    target_width: 2600  # ... so this ceiling never applies. Still 1240x1754.
```

This is the single most common misconfiguration. If you want more resolution,
raise `dpi`.

## Do not lower resolution to save tokens

Lowering resolution saves less than it appears to, because Bedrock downscales
images to the model's own long-edge ceiling before tokenizing, so token spend
stops growing once a page exceeds that ceiling. The ceiling depends on the model:
about 1,568px for Sonnet 4.6, Sonnet 4.5, Haiku 4.5 and the 3.x family, and about 2,576px for
Claude 4.7 and later, Opus 5 and Sonnet 5, which therefore keep spending tokens
on pixels up to that size
([configuration](./configuration.md#a-request-with-more-than-20-page-images-caps-every-image-at-2000-px)).

The saturation was measured on one model only — end to end on a 4-page scanned
document (Sonnet 4.5, all three LLM stages):

| Stored page image | Total input tokens |
|---|---|
| 897×1269 | 22,598 |
| 2000×2829 | 22,914 (**+1.4%**) |

Meanwhile OCR accuracy improves consistently with resolution. Same document,
Textract per-page word confidence:

| Page | 897×1269 | 2482×3510 |
|---|---|---|
| 1 | 98.36% (11 words <90%) | 98.92% (5 words <90%) |
| 2 | 93.46% (41 words <90%) | 95.11% (39 words <90%) |
| 3 | 95.86% (39 words <90%) | 96.83% (31 words <90%) |

Below roughly 200 DPI, Textract stops returning small, faint or skewed
characters **at all** — no low-confidence block, no signal to the caller, the
text is simply missing from the response. Page numbers, box numbers and
hand-filled values are the usual casualties. This is what caused
[issue #729](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/729),
where a `Page 2` indicator on a photographed form was silently dropped at 150
DPI and read correctly at 98% confidence at 300 DPI.

If you need to cut LLM cost, reduce the image sent to the *LLM* stages via
each classification call's `image` block (for example
`classification.combined.llm.image`, and under `strategy: split_then_classify`
`classification.split_then_classify.splitting.llm.image` and
`classification.split_then_classify.section_classification.llm.image`) / `extraction.image`
/ `extraction.confidence.image` — those downscale the stored page image for the
prompt only, leaving OCR at full fidelity.

⚠️ **A classification call's `image` block honours only `target_width` and
`target_height`.** The same four fields validate there as under `ocr.image`, so
writing `dpi` or `preprocessing` on a classification call raises no error and
does nothing: rasterization DPI and binarization are decisions OCR makes once,
and only `ocr.image` reads them.

## When to change the defaults

| Situation | Change |
|---|---|
| Clean, high-contrast digital PDFs, very high volume | Lower `dpi` to 200. Do not go below. |
| Photographed / scanned / folded documents, faint form fills | Keep 300 DPI. This is what the default is for. |
| Very large pages (Legal, plans) hitting memory limits | Lower `target_width`/`target_height`; leave `dpi` alone. |
| OOM errors under high concurrency | Lower `ocr.max_workers` before lowering `dpi`. |

### Non-standard page sizes

The ceiling binds on pages larger than Letter/A4. Legal (612×1008pt) renders to
2550×4200 at 300 DPI, which the 3600px height ceiling scales down to 2185×3600 —
about 257 effective DPI. Still well above the ~200 DPI floor.

## Resource impact

Raising the default render resolution costs memory and render time, not tokens.
At 300 DPI an A4 page is ~26 MB in memory while being processed. With the
default `ocr.max_workers: 20` that is ~520 MB of concurrent image data against
the OCR function's 4096 MB, so there is headroom — but if you raise
`max_workers` substantially, watch the function's memory metric.

Textract's synchronous `Bytes` limits are 5 MB and 10,000×10,000 pixels. A
300 DPI A4 page encodes to roughly 1.0–1.3 MB as JPEG, well inside both.

## How the settings are resolved

- Defaults apply when both `target_width` and `target_height` are unspecified,
  empty strings, or `None`.
- ⚠️ **An unreadable value is rejected, not ignored.** A `target_width` or
  `target_height` that is not a number and not empty — `abc`, say — fails
  configuration validation, and the error names the offending value. Correct it to
  a pixel count or clear it. (`dpi` in the same block behaves the same way, so the
  three settings are consistent.) An **empty** value is not an error: it means "not
  configured", which is how the web UI and the YAML presets express it, so the
  defaults above apply.
- A partial configuration (only width **or** only height) behaves differently by
  input type. For **PDF pages** it disables the ceiling entirely: the page is
  rendered at the configured DPI with no size limit. For **image files** (JPEG, PNG,
  TIFF and so on) the one given dimension is the ceiling: an image larger than it
  is scaled down to that width or height, with the other dimension following the
  aspect ratio.
- Resizing always preserves aspect ratio and never upscales.

## Logging

```
INFO OCR Service initialized - DPI: 300, Image sizing: 2600x3600
INFO No image sizing configured, applying default ceiling: 2600x3600 (out-of-memory guard; does not bind for A4/Letter at 300 dpi)
INFO Page 1 already fits target size, extracted at: 2482x3510
INFO Using configured image sizing: 1200x1600
```

The `Extracted page N at target size` / `already fits target size` lines report
the dimensions actually sent to OCR — the quickest way to confirm what
resolution a document was really processed at.

An unreadable dimension produces no log line here, because it never reaches the
service: it is refused when the configuration is validated, so look for it where
the configuration was saved or uploaded rather than in the OCR function's logs.

## Troubleshooting

| Symptom | Check |
|---|---|
| A value visible in the document is missing from OCR text entirely | Resolution. Confirm the `extracted at:` log line, then raise `dpi`. |
| Raised the ceiling but nothing changed | You also need to raise `dpi` — the ceiling cannot upscale. |
| Tables misaligned, handwriting errors | Keep 300 DPI; consider enabling `ocr.image.preprocessing` for uneven lighting. |
| Memory errors | Lower `max_workers`, or lower the ceiling for oversized pages. |
| High LLM cost | Downscale at a classification call's `image` / `extraction.image`, not at `ocr.image`. |
