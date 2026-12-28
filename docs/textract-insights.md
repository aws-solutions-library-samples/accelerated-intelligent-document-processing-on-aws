---
title: "Amazon Textract Insights"
description: "the other Blueprint mode service, chosen with `blueprint_service: textract-insights`"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Amazon Textract Insights

Amazon Textract Insights is one of the two AWS managed services Blueprint mode
(`use_aws_blueprints: true`) can run on; the other, and the default, is Amazon
Bedrock Data Automation. The configuration setting `blueprint_service` chooses
between them per configuration profile. Both services take a project that holds a
list of blueprints, split a packet into documents, match each document to a
blueprint, extract its fields with per-field confidence and bounding boxes, and
write the results to S3. The rest of Blueprint mode is the same for both:
classes, review routing, rule validation, summarization, evaluation and the Web
UI work as they do with Bedrock Data Automation, and the document's details show
which service processed it.

The demo below turns it on in a profile, shows a document it processed, and uses
Test Studio to compare it with Bedrock Data Automation and Pipeline mode on cost
and accuracy.

https://github.com/user-attachments/assets/2e118262-aea6-40e3-81a3-3be6988700a1

## When to use it

Choose Textract Insights when your account has access to it in a Region where
you deploy and you want its extraction results or pricing. Choose Bedrock Data
Automation when you need its audio, video or image modalities, or blueprint
optimization during discovery, which uses a Bedrock Data Automation API.

## Turning it on

1. On the **Configuration** page of the profile, turn on **Use AWS managed
   blueprints (Blueprint mode)** and set **Blueprint service** to **Amazon
   Textract Insights**. In a configuration file, set:

   ```yaml
   use_aws_blueprints: true
   blueprint_service: textract-insights
   ```

2. Choose **Sync blueprints**, or run `idp-cli config-sync-blueprints
   --config-profile <profile>`. The sync creates a Textract Insights project for the profile,
   creates one blueprint per document class, and links the project to the
   profile.
3. Upload documents as usual. Each document runs on the service its linked
   project belongs to. A document of a profile with no linked project fails before
   OCR with a message naming the profile and this step, unless the profile also
   carries Pipeline-mode classification prompts; see
   [Configuration profiles](configuration-profiles.md).

If a profile was linked to a Bedrock Data Automation project before you changed
the setting, the next sync to the service creates a Textract Insights project and
links it instead. The old project is left in place, and switching back links a
new BDA project the same way. Until that sync runs, documents keep running on the
project that is linked.

## How the classes become blueprints

The sync uses the same conversion as for Bedrock Data Automation, then rewrites the result in the
schema dialect Textract Insights accepts:

| BDA blueprint | Textract Insights blueprint |
|---|---|
| `definitions`, `#/definitions/...` | `$defs`, `#/$defs/...` |
| `instruction` on a field | `description` on a field |
| `integer` | `number` |
| `["string", "null"]` (a nullable type) | `string` (also for BDA) |
| `format` | removed |

A field description is limited to 600 characters, and a longer one is shortened.
Textract Insights has no `integer` type, so an `integer` field becomes `number`,
and reading the project's blueprints back into the profile's classes (a sync
from the service to IDP) brings it back as `number`.
Characters that a blueprint cannot hold, such as an em dash, are replaced as they
are for BDA. Textract Insights prices fields beyond 30 per blueprint
separately, so a class with many fields costs more per page than one with
fewer.

## What the project produces

The project the sync creates has the same settings as the BDA projects IDP
creates: the splitter is on, and the standard output holds page and element text
in Markdown, without bounding boxes. Field-level confidence and bounding boxes
in the extracted results do not depend on that setting. Summarization, figure
captions and sensitive-data detection are off. A project keeps the settings it
was created with, so a change to these defaults reaches only projects created
afterwards.

Textract Insights writes `custom/` and `extraction/` folders where BDA writes
`custom_output/` and `standard_output/`, and names the segment keys in
`job_metadata.json` differently. The Blueprint-mode results step reads both layouts,
so the document, its sections, pages, confidence and review routing come out the
same.

## Cost

The document's cost records the pages under
`TextractInsights/textract-insights/documents-custom` (pages that matched a
blueprint) and `TextractInsights/textract-insights/documents-extraction` (pages
that did not). `config_library/pricing.yaml` prices them at the published
Custom and Extraction rates. The surcharge for blueprints with more than 30
fields is not included in that figure.

## As an OCR backend in Pipeline mode

Pipeline mode can also use Textract Insights for its OCR step alone, beside
Amazon Textract, Bedrock Data Automation and Bedrock LLM OCR. Set:

```yaml
use_aws_blueprints: false
ocr:
  backend: textract-insights
```

Each page is sent to a stack-scoped Textract Insights project that holds no
blueprints, which returns its standard output: Markdown with tables and layout,
and every line and word with its confidence and bounding box. Classification,
extraction and assessment then read it as they read any other OCR backend, and
the page viewer shows its text and boxes. Each page is a separate Textract
Insights job, because the service has no synchronous operation; a single page
took about 10 seconds when measured, and pages run in parallel. Pages are metered
as `OCR/textract-insights/documents-extraction`, priced at the Extraction rate.

Textract Insights limits how many jobs an account can have open at once, and a
page that would go over it is refused with `LimitExceededException`. The service's
message names the limit; in December 2026 it was 20 jobs with the standard output
configuration this backend uses. Because every page is a job, up to
`ocr.max_workers` pages of each document run at once, and many documents run in
parallel, a batch reaches that limit routinely. A refused page waits and tries
again, with backoff growing from about 2 seconds to at most 30 seconds and up to 4
minutes of waiting in all, since the limit clears as other jobs finish. Each attempt
can also be retried inside the AWS SDK first, so the elapsed time can be longer; it
is always bounded by the OCR function's timeout. If it has not cleared
by then, or the OCR function has too little time left to wait, the page fails as a
transient error: the workflow retries the OCR step with its own backoff, and pages
that had already finished are not processed again. A page whose job is still running
when the function is about to time out is handled the same way; that job keeps
running and is not reused, so the retried page starts, and is charged for, a new
job. To make the limit
less likely to be reached, lower `ocr.max_workers` for profiles that use this
backend, or ask for a higher limit for the account.

The stack creates the project when it deploys. Where Textract Insights is not
available to the account in the stack's Region, the stack still deploys, and a
profile that selects this backend fails its pages with a message saying so. Once the
account has access, a stack update does not create the project by itself, because
the resource runs again only when its properties change: set
`ocr.textract_insights_project_arn` to a project you create, or deploy a release
that changes the resource. The
module README, [`idp_common/ocr`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/ocr/README.md),
describes how a page is processed.

## Regions and access

Textract Insights is available only in some Regions, and an account can need
access to be granted before the API answers. Without access, the sync fails with
`AccessDeniedException: This account is not allow listed`. The Textract
Insights operations need botocore 1.44.8 or later. The container-image functions
install a current SDK, and the two API functions that call Textract Insights
(the BDA sync and the configuration resolver) bundle one, because the Lambda
runtime's own SDK is older. `idp-cli config-sync-blueprints` uses the SDK installed on
your machine, and reports the version it needs if that one is older.

## Limitations

- Blueprint optimization during discovery uses a BDA API and is not available
  for a Textract Insights profile.
- The `bda` OCR backend in Pipeline mode is unchanged and still uses Bedrock
  Data Automation.
- Deleting a profile, in the Web UI or with `idp-cli config-delete`, deletes its
  linked Textract Insights project, as it does a BDA project, when this deployment
  created it and no other profile links it, and then the blueprints this stack
  created for it that no other project uses (see
  [Configuration Profiles](configuration-profiles.md)).
- A long document has failed in Blueprint mode on Textract Insights while the same
  document succeeded on Bedrock Data Automation and in Pipeline mode. On a 33-page
  invoice from the RealKIE-FCC-Verified test set, measured on 2026-12-18 with the
  splitter on, as IDP creates its projects, each job ran for about 2 hours and then
  failed with `InternalServerError`; on a project with the splitter off, Textract
  Insights refused it at once with `DocumentTooLargeException`. The same document
  and project shape, measured twice more on 2026-12-23 in us-west-2, completed both
  times, its Textract Insights job taking about 1.5 and 4 minutes (#2670), so this
  was a service-side condition. A document whose job fails shows the job and the service's
  error as the failed step in **Reports › Processing Flow**; one whose job is
  still running when `BDACallbackTimeoutSeconds` ends the wait shows that instead.
  Process such a document in Pipeline mode, where Textract Insights can still be
  the OCR backend, or on Bedrock Data Automation.
