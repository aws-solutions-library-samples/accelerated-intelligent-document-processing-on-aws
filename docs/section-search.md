---
title: "Section Search"
description: "Find sections by what their pages look like, from an embedding of every classified section kept in an Amazon S3 Vectors index"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Section Search

Section search keeps an embedding of every section the pipeline classifies, so the
Analytics agent can find sections by what their pages look like: "W-2 forms with a
handwritten correction", "a bank statement from this kind of layout", "packets
holding a driver's license". The embeddings are stored in an Amazon S3 Vectors index
the stack owns, encrypted with the stack's key, limited per user to the documents
that user may read, and deleted with their document.

It is off by default, and it is switched on in two places:

1. **The stack.** Deploy or update the stack with `SectionVectorSearch` set to
   `ENABLED`. This creates one S3 Vectors bucket and one index, a daily expiry sweep,
   and the permissions the functions below need. An empty index costs nothing.
2. **Each configuration profile that should be searchable.** Set
   `classification.section_vectors.enabled: true` (in the web UI, under
   Classification, "Section search"). Only documents processed under such a profile
   after the change are stored. Reprocess earlier documents to add them.

Section search works in Pipeline mode. Blueprint mode classifies in the managed
service rather than in the stack's classification step, so it stores nothing. The
`--govcloud` and `--headless` templates leave it out: GovCloud offers no multimodal
embedding model, and headless removes the agents that search the index.

## What is stored

For each section of a classified document, the classification step embeds the
section's first `max_pages` page images (default 1), each scaled to fit
`max_image_dimension` pixels (default 512) on its long side. It averages them into
one vector and stores it with:

- the document's object key and a fixed-length hash of it;
- the section id, its class, and its first and last page;
- the document's configuration profile;
- the embedding model it came from;
- the document's expiry time from its tracking record.

The page images are the ones the pipeline already uses. When the [PII
Anonymizer](extensions/pii-anonymizer.md) redacts a document before processing,
the redacted copy is what is classified, so its vectors are of redacted pages. In
the `redactcopy_and_continue` mode the original is processed too, under its own
profile, and its vectors are of the original pages, with the same exposure as that
document's own results.

Reprocessing a document replaces its vectors, and sections the document no longer
has are deleted. If a document's vectors cannot be written (a throttle that the
retries could not absorb, or a missing permission), the document is processed
normally without them. The failure is logged in the classification function's log
and counted in the `SectionVectorWriteFailures` metric, and any vectors from an
earlier run are left in place.

### Settings

```yaml
classification:
  section_vectors:
    enabled: true            # store this profile's sections (needs the stack setting)
    max_pages: 1             # first pages embedded per section, 1 to 20
    max_image_dimension: 512 # long side of each page image in pixels, 128 to 2048
```

The embedding model is not a profile setting. Vectors from different models, or from
one model at different dimensions, cannot be compared, so the stack uses one model:
Cohere Embed v4 at 1,024 dimensions, through the profile its Region can call
(`us.`, `eu.` or `global.`). Each vector records the model it came from, and a
search is matched only against vectors from the model it was embedded with.
Request model access to Cohere Embed v4 in Amazon Bedrock before you enable the
feature.

## Searching

The Analytics agent gains a `search_document_sections` tool on a stack with the
setting enabled. It is available in Agent Companion Chat, on the Agent Analysis
page, and through the MCP `search` tool, which runs the Analytics agent. Ask it in
words, for example "Find payslips that look hand-filled" or "Which documents contain
a check, and what are their totals?". The tool embeds the question with the same
model and returns the closest sections, each with its document, section, class,
pages, profile and a similarity score. The agent can then use those document ids in
an Athena query for exact values.

Matching is by what the pages show, not by extracted values. Text-to-image matching
worked for four of five plain descriptions in a small trial (one ranked a check above
a payslip), so treat the results as a ranked starting point, and narrow them with a
class where you can.

### Who sees what

A search returns only sections of documents the signed-in user may read, by the same
rules as opening the document:

- A user with a configuration-profile scope (`allowedConfigVersions`) sees only
  documents of the profiles in that scope. The scope is applied in the query itself,
  and then each result is checked against the document's own tracking record before
  it is returned.
- A user without Test Studio does not see documents submitted by Test Studio runs.
- A result whose document no longer exists is not returned to a scoped user, or to
  a user without Test Studio.

When matches were left out for these reasons and fewer results remain than were
asked for, the tool marks the answer `incomplete`, so the agent can say there may be
more and suggest narrowing the search by class.

See [Role-based access control](rbac.md) for the scope rules themselves.

## Deletion and expiry

Deleting a document in the web UI, with `idp-cli delete-documents`, or with the SDK
deletes its vectors. (A Terraform deployment with no CloudFormation label stack
does not publish the index to `idp-cli`, so a delete from the CLI or SDK there
leaves the vectors until they expire; the web UI's delete removes them.) The deletion result reports how many were removed
(`section_vectors`), and a failure there is reported with the other steps' failures.

A document that expires under `DataRetentionInDays` is removed by the S3 lifecycle
rules and DynamoDB TTL, which do not pass through the delete path. Its vectors carry
the same expiry: a search never returns them after it, and a daily sweep
(`SectionVectorSweepFunction`) deletes them.

Disabling `SectionVectorSearch` on a CloudFormation stack deletes the bucket, the
index and every vector in it. Deleting the stack does the same. A Terraform
deployment treats both as stateful, so `idp-cli deploy --terraform` refuses a plan
that would destroy or replace them until you allow it explicitly.

## Encryption and permissions

The bucket and index are encrypted with the stack's KMS key. The S3 Vectors indexing
service must be allowed to use that key: the stack's own key policy grants it when
the feature is enabled, and a [customer-managed key](customer-managed-kms-key.md)
you supply needs the same grant in its policy, or creating the index fails.

Each function that uses the index is granted only what it calls, on that index
only, plus `kms:Decrypt` on the key, which every S3 Vectors call on an encrypted
index needs:

| Function | Actions |
|---|---|
| Classification (pattern stack) | `PutVectors`, `QueryVectors`, `GetVectors`, `DeleteVectors` |
| Document delete resolver, workflow tracker | `QueryVectors`, `GetVectors`, `DeleteVectors` |
| Agent chat processors, agent processor, MCP handler | `QueryVectors`, `GetVectors` |
| Expiry sweep | `ListVectors`, `GetVectors`, `DeleteVectors` |

A query that filters or returns metadata needs `GetVectors` as well as
`QueryVectors`.

## Cost

The embedding calls are almost all of the cost, and they are metered per document
under `SectionVectors/bedrock/<model>`. Each page embedded is one call. A 512-pixel
page is about 1,000 input tokens and a 1,024-pixel page about 4,000, so 1,000
one-page sections cost about $0.12 at the rate shipped in the pricing configuration.
That rate is the higher of the two Embed v4 usage types in the AWS price list, so
the bill may be lower. A search embeds its question as a few tokens, which is not
metered.

S3 Vectors charges for data written, stored and queried. At the us-east-1 rates,
writing 1,000 sections costs at most about $0.01 (each write is billed at least
128 KB), storing them about $0.0003 a month, and a query $2.50 per million plus a
small charge for data processed. See [Amazon S3 pricing](https://aws.amazon.com/s3/pricing/).

## Terraform

The bucket and index translate to `aws_s3vectors_vector_bucket` and
`aws_s3vectors_index` in the generated module, under the same `SectionVectorSearch`
variable. See [Terraform Deployment](terraform.md).

## Time added to classification

The embedding runs in the classification step, after the sections are decided,
eight sections at a time. A page took about one second to embed when measured, so a
document adds roughly one second per eight embedded pages: a few seconds for a
typical packet. Embedding is given at most 240 seconds per document, and stops
90 seconds before the classification invocation's own 900-second limit when the
step has already used most of it. A document that would take longer (on the order of 2,000
embedded pages) stores no new vectors, keeps any it had, and is processed normally,
with the failure logged and counted as above.

## Limits

- An index holds up to 2 billion vectors, and S3 Vectors accepts up to 2,500 vectors
  per second written and deleted per index.
- Deleting a document finds its vectors with up to 10,000 results per round, so a
  document with more sections than that takes more than one round.
- The expiry sweep lists the index in 8 parallel segments within one 15-minute run
  and reports when it stopped before the end. An unfinished run is repeated in full
  the next day.
