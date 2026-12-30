---
title: "Test Set Generator"
description: "Generates labeled synthetic document test sets"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Test Set Generator

The **Test Set Generator** is an installable [Feature Platform](../feature-platform.md)
extension that generates labeled synthetic document test sets — a PDF plus a
paired ground-truth JSON label per document — using the open-source
[SEED](https://awslabs.github.io/synthetically_engineered_evaluation_data)
generator (`seed-data`) on an Amazon Bedrock AgentCore Runtime.

Generate test sets from a plain-language description of a document type, or from
an existing configuration profile's class schema. The output lands in the host's
Test Set bucket in the layout [Test Studio](../test-studio.md) auto-discovers, so
generated documents are immediately usable for evaluation runs.

> The extension keeps the stable feature id `idp-data-generator` (used by the
> host UI, IAM tags, and registration); only the display name is "Test Set
> Generator".

## What it does

Produces realistic, schema-conformant synthetic documents with ground-truth
labels for evaluating OCR, classification, and extraction:

- **Two generation modes** — from a document-type description (a schema is
  authored on the fly), or from an existing configuration profile + document
  class (the class schema seeds generation).
- **Scenario theming** — an optional high-level theme (e.g. "small-business
  owners in retail") that the generator diversifies into distinct documents. A
  **Suggest** button proposes themes with Bedrock.
- **Quality control** — a quality setting (faster vs. higher quality) tunes how
  many generation/critique passes SEED runs per document.
- **Labeled output** — each document is emitted as `input/<doc>.pdf` plus
  `baseline/<doc>.pdf/sections/<n>/result.json` (document class + inference
  result), the standard IDP test-set layout Test Studio reads.
- **Optional image augmentation** — scan/fax-style aging effects for
  robustness testing (the image installs `seed-data` with its `augment` extra).
- **Cost estimate** — the modal shows an estimated cost/time band before you
  start a run.

## Where to use it

Once installed, the generator is reachable from these places, for users in the
`Admin` or `Author` group:

- **Test Studio → Test Sets → Create test set → Generate synthetic documents** —
  a wizard option (shown only when this extension is installed) to generate from a
  description or a configuration profile/class, with scenario, quality, and
  document-count controls. Choose a **destination**: create a new test set (a
  unique name is required — a name that already exists is rejected) or add the
  generated documents to an existing test set. A new set is created, as
  **Generating**, when the job is submitted, and its status shows the job's
  progress while it runs. A second request for the same name, or a Test Studio
  create under it, is refused while the job runs. If the job finishes without
  starting generation (for example, the class is not in the chosen configuration
  profile), the set is marked **Failed** with the reason, and can be deleted to
  reuse the name. A job that errors is retried, so its set stays **Generating**
  meanwhile; a retry only ever writes to the set created for it, never to a set
  created later under the same name. The documents appear when the background job
  completes; click a test set's name to preview its documents without running a
  test execution.
- **A test set's page → Add documents → Generate synthetic documents** — the same
  form, already pointed at that set, to generate more documents into it.
- **View/Edit Configuration → Document Schema** — a **Generate test set** button
  deep-links into Test Studio with the generation form pre-filled for the current
  configuration profile.
- **Quick Start** — the onboarding agent discovers the extension and can
  generate synthetic documents directly (including passing a scenario).

## Installation

Install like any Feature Platform extension: open **Extensions (Preview)** in the
web UI, select **Test Set Generator**, and launch the CloudFormation stack (it
attaches to the host by `MainStackName`). The generator's AgentCore Runtime
container is built when you publish the solution from source, from
`feature-platform/idp-data-generator/agent-source/Dockerfile`, and the installed
stack starts the runtime from it, pinned by digest, from the extension's ECR
repository. The project's release publish builds this image and uploads it with the
release's other images; a publish run with `IDP_SKIP_DOCKERFILE_IMAGES=1` leaves the
image out, and this extension out of its catalog with it. The extension's stack copies its own images into its own ECR repository: its
`ImageBootstrap` resource, the same code as the main stack's, copies the images
of this extension's template from the release's published layout before any of
its functions, or the runtime, is created, and keeps the previous generation for a rollback. Its build runs arm64
commands: on an arm64 host or under QEMU the publish builds it locally, and
otherwise in an AWS CodeBuild build in the publishing account (see
[Deployment](../deployment.md#images-whose-build-runs-arm64-code-the-remote-arm64-builder)).
The image is built in two stages, so the published image holds the generator's
Python packages and the operating-system libraries they load, and no compiler
toolchain. The stack you install builds nothing; allow a few minutes on first
install for the runtime to start.

The generator requires Amazon Bedrock model access for the models SEED uses
(Claude, Nova, GPT-OSS, etc.); requests run in your account.

## How it works

A self-contained extension stack that plugs into the host contract:

- **FeatureApi** (HTTP API + Cognito JWT) — `POST /generate` and
  `/generate-from-config` enqueue a job (each takes a destination: `testSetName`
  to create a new set, or `testSetId` to append to an existing one);
  `POST /estimate-cost` returns a cost/time band; `POST /suggest-scenario`
  proposes scenario themes via Bedrock; `GET /jobs` lists in-flight jobs and
  `GET /jobs/{id}` returns one job's status. The four `POST` routes require the
  `Admin` or `Author` group, the groups that can create a test set. The `GET`
  routes, including `GET /config`, require one of the groups Test Studio
  serves: `Admin`, `Author` or `Annotator`.
- **BootstrapProcessor** (SQS-driven Lambda) — authors/resolves the document
  class schema, writes it into the target configuration profile, and invokes the
  AgentCore Runtime asynchronously. A job generating from a class already in a
  profile writes nothing to that profile. A target of `default` or a stack-managed
  profile is refused, and the job fails with the reason. For a caller who is not an
  Admin, the profile is also held to the host's profile-write rule
  ([Who can write which profile](#who-can-write-which-profile)).
- **AgentCore Runtime** (arm64 container) — runs the SEED pipeline
  (`seed-data` + the accelerator's `idp_common.synthesis` adapter), writes the
  test set to the host Test Set bucket, and records terminal job status in the
  extension's tracking table.
- **Job status** is feature-owned (a DynamoDB tracking table), surfaced through
  the FeatureApi.

### Who can write which profile

A generation job writes its document class into a configuration profile, or reads a
class from one, and the generator applies the same rule to that profile as the
configuration editor does. An Admin may use any profile. For an Author:

- the class may be written into an existing profile only when the Author's
  configuration scope covers it, and never into `default` or a stack-managed
  profile;
- a profile that does not exist yet is created only when the Author may create it:
  an Author with no scope under any new name, an Author scoped by a pattern
  (`claims-*`) only under a name that pattern matches, and an Author scoped to exact
  names under none (see
  [Who can create a profile](../configuration-profiles.md#who-can-create-a-profile));
- generating from a class in an existing profile needs the profile to be in the
  Author's scope.

When the request names the profile (`POST /generate` with a `schema` and
`configVersion`, or `POST /generate-from-config`), the feature API refuses it with
**403** before anything is queued or any test set is reserved. When it does not (a
`prompt` only, whose profile is `bootstrap-<class>` and is named only once the schema
is written), the bootstrap processor applies the rule to that profile and the job
fails with the reason. The feature API resolves the Author's scope from the host's
users table the way the host does, and a scope it cannot read refuses the request.
Quick Start's generation tools apply the same rule for the signed-in user.

Each job carries that decision as `writer` (whether the caller is an Admin, and their
configuration scope). A job queued without one, by a host or an extension from before
this rule reached the generator and still waiting in the queue during an update, is
held only to the `default` and stack-managed refusal, as before.

### What the generator's model can do

The runtime installs one pinned release of `seed-data`, and the extension names
SEED's `xhtml2pdf` PDF backend rather than taking SEED's default. With that
backend, no tool SEED gives its models takes a URL, runs a command or calls an
AWS API; the document generator writes HTML and reads and writes local files,
then renders the HTML to a PDF. The extension renders that HTML with remote
resources turned off, so an `http(s)` image, stylesheet or font the HTML
references is left out of the PDF rather than fetched; inline `data:` resources
still load, and local files load only from the runtime's working directory. The
AgentCore runtime is created in `PUBLIC` network mode, and VPC network mode is not
offered. The per-agent tool inventory,
and the AWS services the runtime reaches, are in the extension's
[README](../../feature-platform/idp-data-generator/README.md#what-the-generators-model-can-do).

## Tuning and troubleshooting

Generation is long and expensive — a high-quality batch with scan/fax effects can run for
an hour or more and cost tens of dollars — so the failure modes are worth knowing. All
three below were hit on a real stack while building a 100-document set.

### The stack parameters that matter

| Parameter | Default | When to change it |
|---|---|---|
| `SeedNodeTimeoutSeconds` | 10800 (3h) | A run fails with `Node 'doc_loop' execution timed out`. The cap is per *stage*, and one stage renders the whole batch, so its cost scales with document count x quality x augmentation — not per document. Because the stage is all-or-nothing, exceeding it discards every document generated so far. |
| `BedrockMaxAttempts` | 10 | Rarely. Retries transient Bedrock faults in botocore, beneath SEED and strands. |
| `GeneratorModelId` | Empty: Claude Sonnet 4.6, through the stack's Region's inference profile (`eu.` in an EU Region) | Cost or quality trade-offs. A value you set is used as given for generation and schema authoring, so name a model callable from the stack's Region. The generator's critic, augmentation and batch stages keep their own models, translated for the Region the same way. |

### "Node 'doc_loop' execution timed out"

The render stage exceeded `SeedNodeTimeoutSeconds` and the whole batch was lost. Raise the
parameter rather than shrinking the batch — but check the log first, because a run that
*thrashes* rather than works looks the same from outside. Count critic rejections:

```
aws logs tail /aws/bedrock-agentcore/runtimes/<runtime-id>-DEFAULT --since 3h   | grep -c "data_critic rejected"
```

A handful is normal. Over a hundred for a dozen documents means the generator is retrying,
not rendering — see below.

### Documents rejected in a loop

If the log repeats a rejection like *"fields … were set to `null` instead of being omitted
entirely"*, the config's field descriptions and its JSON Schema disagree. IDP config
classes are written for extraction, where the convention for an absent field is an
explicit null (many descriptions say "Output null if not shown"), but a JSON Schema
`string` cannot hold null — so the instruction is unsatisfiable and every document retries
until the stage budget is gone. The generator now widens optional scalar fields to accept
null in its own copy of the schema, so this resolves itself; if you see it, the extension
predates that fix and should be updated.

### A run that goes silent

Scan/fax augmentation is CPU-bound image work and, unlike generation, produces little log
output while it runs — so a slow augmentation and a dead runtime look identical. The job
record carries `heartbeatAt` and `elapsedMinutes`, updated once a minute while the run
lives, which distinguishes them: a heartbeat that keeps advancing means the runtime is
working, a frozen one means it is gone. A job whose heartbeat goes stale is failed
automatically rather than showing as generating forever.

### A transient Bedrock error ending a long run

`internalServerException` from `ConverseStream` is retryable — its own message says to try
again — but the generator reaches Bedrock through SEED and strands, so the accelerator's
own retry decorators are not on that path. `BedrockMaxAttempts` makes botocore retry
underneath every library in the container. One caveat: an error that arrives *mid-stream*
cannot be retried by the SDK, so a failure after a long run is still possible and simply
re-running is the remedy.

## Third-party sources and fonts

Each release of this extension publishes, in its own
`<release location>/extensions/idp-data-generator/<extension version>/sources/`,
the source of the runtime image's components that no Debian package installed
and that are a language runtime or under a copyleft or dual licence: its CPython,
certifi, svglib and pyphen, and the FFmpeg and Qt libraries the opencv-python wheel
bundles, with opencv-python's own source. `/usr/share/doc/idp/SOURCES.txt` in the
image lists each file and its SHA-256, and `SOURCES-MANIFEST.json` beside them lists
their versions and licences. See [Third-party sources](../deployment.md#third-party-sources).

The scan and fax effects never download a font. The image carries the Indie Flower
font (SIL Open Font License 1.1) in `/home/appuser/fonts/`, where augraphy's
Scribbles effect looks, and the generator draws handwriting with it whatever font
the model asks for.

## Command line

The [`idp-cli bootstrap`](../idp-cli.md) command runs the same synthesis pipeline
in-process (prompt → schema → configuration profile → labeled test set), with
`--count`, `--threshold`, and `--augment` options. It uses the
`idp_common[synthesis]` adapter directly rather than the deployed extension.

## Related

- [Test Studio](../test-studio.md) — where generated test sets are used.
- [Feature Platform](../feature-platform.md) — the extension framework.
- [Quick Start](../quick-start.md) — the onboarding agent that can delegate to
  this extension.
- [SEED documentation](https://awslabs.github.io/synthetically_engineered_evaluation_data) — the upstream generator.
