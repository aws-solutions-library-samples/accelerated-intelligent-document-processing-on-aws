Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# `idp_common.section_vectors`

Stores one embedding per classified section in the stack's Amazon S3 Vectors index,
and searches, deletes and expires them (#2176). The user-facing guide is
[docs/section-search.md](../../../../docs/section-search.md).

## When it does anything

Everything here keys on `SECTION_VECTOR_INDEX_ARN`, which the templates set only on
a stack deployed with `SectionVectorSearch=ENABLED`. With it unset, `index_arn()` is
`None`, writing logs a warning if a profile asked for it, deletion is a no-op, and
the Analytics agent is not given the search tool. Writing additionally needs the
profile's `classification.section_vectors.enabled` (`SectionVectorsConfig` in
`idp_common.config.models`).

## Entry points

| Function | Caller | What it does |
|---|---|---|
| `store_after_classification(document, config)` | the classification function, after the sections are final, and on its skip path | embeds and writes the sections, never raises, returns the embedding calls' metering |
| `write_document_sections(document, cfg, ...)` | the above | embeds every section first, then `PutVectors` in batches of 500, then deletes the document's keys not written this time |
| `delete_document_vectors(object_key, ...)` | `idp_common.delete_documents.delete_single_document` | filtered query on the document hash (paginated to 10,000), `DeleteVectors`, repeated until none is left; raises after 20 rounds |
| `query_sections(vector, filter=..., top_k=...)` | `agents/analytics/tools/section_search_tool.py` | one `QueryVectors` with metadata and distance |
| `build_filter(identity=..., document_class=..., profiles=...)` | the search tool | this model's vectors, unexpired, and the options |
| `sweep_expired(...)` | `src/lambda/section_vector_sweep` | lists the index (or one segment) and deletes vectors past `expires_at` |

Sections are embedded `EMBED_WORKERS` (8) at a time within `EMBED_BUDGET_SECONDS`
(240) per document, from the first `max_pages` pages that have an image. A document
whose sections produce no vector at all, or that runs out of budget, keeps its
previous vectors rather than having them deleted.

`SectionEmbedder` makes the embedding calls through `BedrockClient.generate_embedding`
with the pinned model (`model_id()`: `SECTION_VECTOR_MODEL_ID`, or the Region's
Cohere Embed v4 profile), refuses a vector that is not `DIMENSION` (1,024) long, and
meters each call under `SectionVectors/bedrock/<model>`. Sections are embedded as
`search_document` and search text as `search_query`.

## The record

Key: `<document hash>#<section id>`, where the document hash is the first 32 hex
digits of the SHA-256 of the object key. The object key itself can be 1,024 bytes,
too long for filterable metadata on a CLASSIC index (2 KB per vector).

| Metadata | Filterable | Value |
|---|---|---|
| `doc` | yes | the document hash |
| `section_id`, `class` | yes | the section's id and class |
| `config_version` | yes | the document's profile, the scope key; empty when it has none, which every scoped caller is refused |
| `page_start`, `page_end` | yes | first and last numeric page id |
| `embedding` | yes | `embedding_identity(model)`: the model without its `us.`/`eu.`/`global.` prefix, `@1024` |
| `expires_at` | yes | the tracking row's `ExpiresAfter`, or `NEVER_EXPIRES` |
| `document_id`, `page_ids` | no | the object key and the section's page ids (`NON_FILTERABLE_KEYS`, fixed when the index is created) |

## Behaviour that was measured, not assumed

The spike recorded on #2176 measured each of these against the service:

- `PutVectors` overwrites a key, and `DeleteVectors` of a missing key succeeds. Both
  make rewriting and re-deleting safe.
- Every data-plane call on a KMS-encrypted index needs `kms:Decrypt` on the key,
  `DeleteVectors` included; `kms:GenerateDataKey` is not needed. A query with
  `filter` or `returnMetadata` also needs `s3vectors:GetVectors`.
- Creating a KMS-encrypted index fails unless the key policy grants
  `indexing.s3vectors.amazonaws.com`.
- A filtered query returns only matching vectors, and it pages at 100 with a
  `nextToken` up to `topK` (at most 10,000).
- A vector of the wrong length, filterable metadata over 2 KB, or more than 50
  metadata keys is refused.

## Tests

`tests/unit/section_vectors/` (the store, with an in-memory S3 Vectors stand-in in
`fake_s3vectors.py`, since moto has no S3 Vectors), `tests/unit/agents/analytics/test_section_search_tool.py`
(caller limits, with moto tables) and `tests/unit/test_delete_documents_section_vectors.py`.
