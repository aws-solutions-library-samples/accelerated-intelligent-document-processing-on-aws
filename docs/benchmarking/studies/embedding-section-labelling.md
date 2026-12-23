---
title: "Section Classification by Embeddings - What the Benchmark Measured"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Section Classification by Embeddings - What the Benchmark Measured

This page holds the measurement behind the starting values of
`section_classification.method: embeddings`, which is described in
[Section classification by embeddings](../../classification.md#section-classification-by-embeddings).
It answers one question: does labelling a section by its embeddings, with the LLM
labelling every section the embeddings are not sure of, keep the LLM's accuracy while
sending fewer sections to it? Unlike most studies in this folder it ran the
product's section-classification code directly against Bedrock rather than on a
deployed stack.

## Findings

`benchmarks/harness/embedding_labeling_bench.py` runs this method and the `llm`
method through the product's own section-classification code against Bedrock in
`us-east-1`, on documents whose class is known, so only the label is scored (the
quantity evaluation reports as `label_accuracy`). One run, on 2026-11-20:

- **Corpus:** the RVL-CDIP-N multi-page source documents that the DocSplit test
  set is built from (13 classes), with the `docsplit` preset's classes,
  descriptions and LLM settings (Nova 2 Lite, page images and Textract OCR text,
  the first 2 pages of each section). One unreadable PDF was dropped.
- **Split:** by document and stratified by class, with a fixed seed: 61 documents
  became the classes' example images (5 per class; 1 for `language`, which has 7
  documents), 159 fitted the temperature and chose the threshold and the image
  size (512 px kept more sections there than 1024 px did), and 171 are the
  test split every figure below comes from. No document appears in two splits.

| Configuration (test split, 171 sections) | Label accuracy | Sections sent to the LLM |
|---|---|---|
| `method: llm` | 0.947 | all |
| Embeddings alone, example images at 512 px | 0.696 | none |
| Embeddings alone, example images at 1024 px | 0.743 | none |
| Embeddings alone, descriptions at 512 px | 0.661 | none |
| Embeddings with LLM fallback, `min_confidence: 0.97` (examples, 512 px) | 0.947 | 75% |
| Embeddings with LLM fallback, `min_confidence: 0.9` | 0.942 | 58% |
| Embeddings with LLM fallback, `min_confidence: 0.7` | 0.918 | 43% |

The threshold 0.97 is the lowest at which the hybrid matched the LLM's accuracy on
the calibration split, and it matched it on the test split too: the 42 sections
the embeddings kept were all correct, so a quarter of the LLM calls were saved at
no measured loss of accuracy. What that saving is worth depends on how Cohere
Embed v4 image calls are billed, which the price list does not settle. At its
$0.12 per million input tokens the run's cost was the same as the LLM's to within
1% ($0.1355 against $0.1362 for the 171 sections, with the embeddings $0.032 of
it and Nova 2 Lite at its `pricing.yaml` rates), because the saved LLM calls only
paid for the embeddings of every section and every reference. Under the price
list's other usage type for the model (a fraction of a cent per thousand
embeddings) the embeddings would cost almost nothing and the hybrid would be
about 24% cheaper than the LLM alone.
The probabilities were reasonably calibrated (expected calibration error 0.077 on
the test split at 512 px).

What this sample can and cannot support:

- 171 sections put about ±0.03 around the figures near 0.95 and about ±0.07
  around those near 0.7 (95% binomial intervals), so the hybrid's equality with
  the LLM, the step down to 0.942, and the order of the three embeddings-alone rows
  are all within noise. 42 correct out of 42 kept sections puts the kept sections'
  accuracy at 0.91 or more (exact 95% interval), not at 1.
- **Whether the method pays for itself on this corpus depends on the embedding
  price.** At the per-token reading it saves nothing: with five examples per class
  and Nova 2 Lite as the LLM, the threshold that keeps the LLM's accuracy still
  sends three sections in four to the LLM, and lower thresholds that send fewer
  cost accuracy (0.918 at 43%). Confirm how your account is billed for Cohere
  Embed v4 before relying on a saving. It may pay off more with a more expensive
  section-classification model, more examples per class, or visually uniform
  classes, but none of those was measured.
- Latency was not measured: the fallback calls in the end-to-end run replayed the
  LLM's cached answers, so its wall-clock time says nothing.
- The temperature and threshold were fitted for Cohere Embed v4 with example
  images at 512 px. Refit both with the harness when the model, the image size,
  the references or the classes change.

## Reproduce

To measure your own corpus, run the harness on a directory with one folder of PDFs
per class; it caches every response outside the repository so a second run is
free:

```bash
AWS_PROFILE=<profile> AWS_REGION=us-east-1 python3 benchmarks/harness/embedding_labeling_bench.py \
    --corpus <dir> --cache <dir outside the repository> --per-class 32 --out results.json
```
